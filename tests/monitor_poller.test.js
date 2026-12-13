// Run with:  node tests/monitor_poller.test.js     (Node 18+; no packages needed)
const test = require('node:test');
const assert = require('node:assert/strict');
const { createPoller, fmtPct } = require('../static/js/monitor.js');

const flush = () => new Promise(r => setImmediate(r));
function fakeClock() {
  let now = 0, id = 1; const q = new Map();
  return {
    now: () => now,
    setT: (fn, ms) => { const k = id++; q.set(k, { at: now + ms, fn }); return k; },
    clearT: k => { q.delete(k); },
    async advance(ms) {
      const end = now + ms;
      for (;;) {
        let nk = null, na = Infinity;
        for (const [k, t] of q) if (t.at <= end && t.at < na) { na = t.at; nk = k; }
        if (nk === null) break;
        const t = q.get(nk); q.delete(nk); now = t.at; t.fn(); await flush();
      }
      now = end; await flush();
    }
  };
}
function harness(script) {
  const clock = fakeClock(), calls = [], states = [], datas = []; let hidden = false;
  const p = createPoller({
    request: (ver, sig) => { calls.push({ ver, at: clock.now() }); return script(ver, sig, calls.length); },
    onData: d => datas.push(d), onState: s => states.push(s),
    setT: clock.setT, clearT: clock.clearT, isHidden: () => hidden
  });
  return { p, clock, calls, states, datas, setHidden: v => { hidden = v; } };
}
const ok = data => Promise.resolve({ ok: true, status: 200, data });
const hang = (ver, sig) => new Promise((_, rej) => sig.addEventListener('abort', () => rej(new Error('aborted'))));

test('polls every 3 s, sends the last version, and only updates when data changed', async () => {
  const h = harness((ver, s, n) => ok(n === 1 ? { version: 'v1', changed: true, n } : { version: 'v1', changed: false }));
  h.p.start(); await h.clock.advance(15000);
  assert.equal(h.datas.length, 1);
  assert.deepEqual(h.calls.map(c => c.ver), ['', 'v1', 'v1', 'v1', 'v1', 'v1']);
  assert.ok(h.states.every(s => s === 'live'));
});

test('a new version triggers onData again (scan from another device)', async () => {
  const h = harness((ver, s, n) => ok({ version: n < 3 ? 'v1' : 'v2', changed: ver !== (n < 3 ? 'v1' : 'v2'), n }));
  h.p.start(); await h.clock.advance(12000);
  assert.equal(h.datas.length, 2);
});

test('never starts a second request while one is in flight', async () => {
  const h = harness(() => new Promise(() => {}));            // never settles
  h.p.start(); await h.clock.advance(7000);
  assert.equal(h.calls.length, 1);
});

test('start() twice still runs a single loop', async () => {
  const h = harness(() => ok({ version: 'v', changed: false }));
  h.p.start(); h.p.start(); await h.clock.advance(1);
  assert.equal(h.calls.length, 1);
});

test('a hung request is aborted after the timeout, reported offline, then retried', async () => {
  let n = 0; const h = harness((ver, sig) => (++n === 1 ? hang(ver, sig) : ok({ version: 'v', changed: true })));
  h.p.start(); await h.clock.advance(8000);
  assert.deepEqual(h.states, ['offline']);
  await h.clock.advance(5999); assert.equal(h.calls.length, 1);   // backoff 6 s after the first failure
  await h.clock.advance(1);    assert.equal(h.calls.length, 2);
  assert.deepEqual(h.states, ['offline', 'live']); assert.equal(h.datas.length, 1);
});

test('backoff grows 6, 12, 24 then caps at 30 s, and resets after recovery', async () => {
  let n = 0; const h = harness(() => (++n <= 5 ? Promise.resolve({ ok: false, status: 502 }) : ok({ version: 'v', changed: false })));
  h.p.start(); await h.clock.advance(200000);
  const gaps = h.calls.slice(1, 7).map((c, i) => c.at - h.calls[i].at);
  assert.deepEqual(gaps, [6000, 12000, 24000, 30000, 30000, 3000]);
  assert.equal(h.p.state().fails, 0);
  assert.equal(h.states.filter(s => s === 'offline').length, 5); assert.equal(h.states[5], 'live');
});

test('network exception is treated like an outage and recovers by itself', async () => {
  let n = 0; const h = harness(() => (++n === 1 ? Promise.reject(new TypeError('Failed to fetch')) : ok({ version: 'v', changed: false })));
  h.p.start(); await h.clock.advance(7000);
  assert.deepEqual(h.states.slice(0, 2), ['offline', 'live']);
});

test('poke() aborts the in-flight request, resets the version and ignores its late answer', async () => {
  let resolveFirst; const h = harness((ver, sig, n) => (n === 1 ? new Promise(r => { resolveFirst = r; }) : ok({ version: 'new', changed: true, tag: 'second' })));
  h.p.start(); await h.clock.advance(1);
  h.p.poke(); await h.clock.advance(300);
  resolveFirst({ ok: true, status: 200, data: { version: 'old', changed: true, tag: 'stale' } }); await h.clock.advance(1);
  assert.deepEqual(h.datas.map(d => d.tag), ['second']);
  assert.equal(h.calls[1].ver, '');
});

test('poke() while a cancellable request is in flight cancels it without an offline warning', async () => {
  let n = 0; const h = harness((ver, sig) => (++n === 1 ? hang(ver, sig) : ok({ version: 'x', changed: true })));
  h.p.start(); await h.clock.advance(1); h.p.poke(); await h.clock.advance(5);
  assert.ok(!h.states.includes('offline')); assert.equal(h.datas.length, 1);
});

test('lost session stops polling for good', async () => {
  const h = harness(() => Promise.resolve({ auth: true }));
  h.p.start(); await h.clock.advance(60000);
  assert.deepEqual(h.states, ['auth']); assert.equal(h.calls.length, 1);
});

test('hidden tab makes no requests; nudge() refreshes immediately when visible again', async () => {
  const h = harness(() => ok({ version: 'v', changed: true }));
  h.setHidden(true); h.p.start(); await h.clock.advance(20000); assert.equal(h.calls.length, 0);
  h.setHidden(false); h.p.nudge(); await h.clock.advance(1); assert.equal(h.calls.length, 1);
});

test('stop() ends the loop and cancels the request in flight', async () => {
  const h = harness(hang);
  h.p.start(); await h.clock.advance(1); h.p.stop(); await h.clock.advance(60000);
  assert.equal(h.calls.length, 1); assert.equal(h.states.length, 0);
});

test('percent formatting matches the reference table (0.0, 100.0, 0.15, 99.85)', () => {
  assert.deepEqual([0, 100, 0.15, 99.85, 12.5].map(fmtPct), ['0.0', '100.0', '0.15', '99.85', '12.5']);
});
