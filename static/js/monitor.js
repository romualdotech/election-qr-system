/* Real time monitoring: polling controller (no DOM, unit-tested with Node) + page rendering. */
(function (root) {
  'use strict';

  function fmtPct(v) { v = Number(v); return Number.isInteger(v) ? v.toFixed(1) : String(v); }
  function fmtInt(v) { return Number(v).toLocaleString('en-US'); }

  function createPoller(o) {
    var baseMs = o.baseMs || 3000, maxMs = o.maxMs || 30000, timeoutMs = o.timeoutMs || 8000;
    var setT = o.setT || setTimeout, clearT = o.clearT || clearTimeout, hidden = o.isHidden || function () { return false; };
    var timer = null, inflight = null, ver = '', fails = 0, stopped = false, started = false, epoch = 0;

    function schedule(ms) { if (stopped) return; if (timer !== null) clearT(timer); timer = setT(tick, ms); }

    async function tick() {
      timer = null;
      if (stopped) return;
      if (inflight) { schedule(200); return; }               // never two requests at once
      if (hidden()) { schedule(baseMs); return; }            // background tab: no traffic
      var my = epoch, ac = new AbortController(), delay = baseMs;
      inflight = ac;
      var to = setT(function () { ac.abort(); }, timeoutMs);
      try {
        var r = await o.request(ver, ac.signal);
        if (my !== epoch) return;                            // answer for an old selection: ignore
        if (r.auth) { stopped = true; o.onState('auth'); return; }
        if (!r.ok) throw new Error('http ' + r.status);
        fails = 0; o.onState('live');
        if (r.data.version !== undefined) ver = r.data.version;
        if (r.data.changed !== false) o.onData(r.data);
      } catch (e) {
        if (my !== epoch) return;                            // aborted on purpose by poke()
        fails++; o.onState('offline', { fails: fails });
        delay = Math.min(maxMs, baseMs * Math.pow(2, Math.min(fails, 5)));
      } finally {
        clearT(to);
        if (inflight === ac) inflight = null;
        if (my === epoch && !stopped) schedule(delay);
      }
    }

    return {
      start: function () { if (started) return; started = true; stopped = false; schedule(0); },
      stop: function () { stopped = true; epoch++; if (timer !== null) clearT(timer); timer = null; if (inflight) { inflight.abort(); inflight = null; } },
      poke: function () { epoch++; ver = ''; if (inflight) { inflight.abort(); inflight = null; } schedule(0); },   // selection/date changed: full refresh now
      nudge: function () { if (!stopped && !inflight) schedule(0); },                          // tab visible / back online
      state: function () { return { fails: fails, version: ver, busy: !!inflight, stopped: stopped }; }
    };
  }

  function makeRequest(buildUrl) {
    return async function (ver, signal) {
      var r = await fetch(buildUrl(ver), { signal: signal, credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } });
      if (r.redirected || r.status === 401 || r.status === 403) return { auth: true };
      if (!r.ok) return { ok: false, status: r.status };
      if ((r.headers.get('content-type') || '').indexOf('json') < 0) return { ok: false, status: 0 };
      return { ok: true, status: r.status, data: await r.json() };
    };
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = { createPoller: createPoller, fmtPct: fmtPct, fmtInt: fmtInt };
  if (typeof document === 'undefined' || !document.getElementById('mon')) return;

  // ------------------------------------------------------------------ page
  var $ = function (id) { return document.getElementById(id); };
  var rootEl = $('mon'), endpoint = rootEl.dataset.endpoint;
  var sel = null, dateVal = '', haveData = false, cardMap = new Map(), rowMap = new Map();
  try { sel = sessionStorage.getItem('mon.sel') || null; } catch (e) {}
  var reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; }
  function put(node, text) {                                  // update only when changed; flash the changed value
    text = String(text);
    if (node.textContent === text) return;
    node.textContent = text;
    if (haveData) { node.classList.remove('flash'); void node.offsetWidth; node.classList.add('flash'); }
  }
  function reconcile(container, items, map, key, make, update) {
    var seen = new Set();
    items.forEach(function (it, i) {
      var k = key(it), n = map.get(k); seen.add(k);
      if (!n) { n = make(it); map.set(k, n); }
      update(n, it);
      if (container.children[i] !== n) container.insertBefore(n, container.children[i] || null);
    });
    Array.from(map.keys()).forEach(function (k) { if (!seen.has(k)) { map.get(k).remove(); map.delete(k); } });
  }

  function makeCard(m) {
    var b = el('button', 'mon-card'); b.type = 'button';
    var t = el('span', 'mon-card-title'); t.append('MUNICIPALITY OF ', el('b', '', m.name));
    var pc = el('span', 'mon-pct'), pv = el('strong'); pc.append(pv, el('small', '', ' scanned'));
    var bar = el('span', 'mon-bar'), fill = el('span', 'mon-fill'); bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100'); bar.append(fill);
    var dl = el('dl', 'mon-stats'), f = {};
    [['sc', 'SCANNED:'], ['un', 'UNSCAN:'], ['reg', 'Registered'], ['day', 'On date'], ['dup', 'Dup.']].forEach(function (p) {
      var d = el('div'), dd = el('dd'); d.append(el('dt', '', p[1]), dd); dl.append(d); f[p[0]] = dd;
    });
    b.append(t, pc, bar, dl); b._f = f; b._pv = pv; b._bar = bar; b._fill = fill; b._name = m.name;
    b.addEventListener('click', function () { choose(m.name); });
    return b;
  }
  function updateCard(b, m) {
    put(b._pv, fmtPct(m.pct) + '%');
    ['sc', 'un', 'reg', 'day', 'dup'].forEach(function (k) { put(b._f[k], fmtInt(m[k])); });
    b.dataset.tone = m.tone; b._fill.style.width = Math.min(100, m.pct) + '%';
    b._bar.setAttribute('aria-valuenow', String(m.pct));
    b._bar.setAttribute('aria-label', 'Scan progress for ' + m.name + ': ' + fmtPct(m.pct) + '%');
    var on = sel === m.name; b.classList.toggle('is-selected', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  function makeRow(r) {
    var tr = el('tr'), th = el('th', '', r.name); th.scope = 'row'; tr.append(th); tr._c = {};
    ['reg', 'sc', 'day', 'un', 'dup', 'pct', 'upct'].forEach(function (k) { var td = el('td', 'num'); tr.append(td); tr._c[k] = td; });
    return tr;
  }
  function updateRow(tr, r) {
    ['reg', 'sc', 'day', 'un', 'dup'].forEach(function (k) { put(tr._c[k], r[k]); });
    put(tr._c.pct, fmtPct(r.pct)); put(tr._c.upct, fmtPct(r.upct));
  }

  function message(text, kind) { var n = $('msg'); n.textContent = text || ''; n.hidden = !text; n.dataset.kind = kind || ''; }
  function dstate(text, kind) { var n = $('dState'); n.textContent = text || ''; n.hidden = !text; n.dataset.kind = kind || ''; }
  function warn(text) { var n = $('warn'); n.replaceChildren(); if (text) n.append(text); n.hidden = !text; }
  function setLive(kind, text) { $('live').className = 'live live--' + kind; $('liveText').textContent = text; }
  function timeText(iso) {
    try { return new Date(iso).toLocaleTimeString('en-US', { timeZone: 'Asia/Manila' }); } catch (e) { return ''; }
  }

  function renderSummary(t) {
    Array.prototype.forEach.call(document.querySelectorAll('[data-s]'), function (n) {
      n.classList.remove('skel'); var k = n.dataset.s; put(n, k === 'pct' ? fmtPct(t.pct) + '%' : fmtInt(t[k]));
    });
  }
  function renderDetail(d) {
    var panel = $('detail');
    if (!sel) { panel.hidden = true; return; }
    panel.hidden = false; $('dTitle').textContent = 'MUNICIPALITY OF ' + sel;
    var s = d.selected;
    if (!s || s.name !== sel) return;                         // not the answer for the current selection
    if (!s.found || !s.barangays.length) {
      reconcile($('dBody'), [], rowMap, function (r) { return r.name; }, makeRow, updateRow);
      $('dFoot').hidden = true; dstate('No barangay records for this municipality.', 'empty'); return;
    }
    dstate('');
    reconcile($('dBody'), s.barangays, rowMap, function (r) { return r.name; }, makeRow, updateRow);
    var m = d.municipalities.filter(function (x) { return x.name === sel; })[0], foot = $('dFoot');
    if (m) {
      if (!foot._row) { foot._row = makeRow(m); foot._row.firstChild.textContent = 'TOTAL'; foot.append(foot._row); foot._row.querySelectorAll('td').forEach(function (td) { td.className = 'num'; }); }
      updateRow(foot._row, m); foot.hidden = false;
    }
  }
  function onData(d) {
    $('cards').setAttribute('aria-busy', 'false');
    Array.prototype.forEach.call(document.querySelectorAll('.skel-card'), function (n) { n.remove(); });
    $('evname').textContent = d.event ? d.event.name : 'none'; $('dateShown').textContent = d.day || 'today';
    renderSummary(d.totals);
    if (d.empty === 'no_event') message('No election event yet. Create and activate an event to start monitoring.', 'empty');
    else if (!d.municipalities.length) message('No voters found yet. Import a voter list to start monitoring.', 'empty');
    else message('');
    reconcile($('cards'), d.municipalities, cardMap, function (m) { return m.name; }, makeCard, updateCard);
    renderDetail(d);
    $('updated').textContent = 'Updated ' + timeText(d.server_time);
    haveData = true;
  }
  function onState(s) {
    if (s === 'live') { setLive('ok', 'LIVE'); warn(''); }
    else if (s === 'offline') {
      setLive('warn', 'RECONNECTING'); warn('Connection interrupted. Retrying automatically...');
      if (!haveData) message('Unable to load the data yet. Retrying...', 'error');
      if (sel && !rowMap.size) dstate('Could not load the barangays. Retrying automatically...', 'error');
    } else if (s === 'auth') {
      setLive('bad', 'SIGNED OUT'); var a = el('a', '', 'Sign in again'); a.href = '/login'; warn(''); $('warn').append('Your session ended. ', a, ' to continue.'); $('warn').hidden = false;
    }
  }

  var poller = createPoller({
    request: makeRequest(function (ver) {
      return endpoint + '?' + new URLSearchParams({ since: ver, municipality: sel || '', date: dateVal }).toString();
    }),
    onData: onData, onState: onState, isHidden: function () { return document.hidden; }
  });

  function choose(name) {
    sel = name; try { sessionStorage.setItem('mon.sel', name); } catch (e) {}
    rowMap.clear(); $('dBody').replaceChildren(); $('dFoot').hidden = true;
    cardMap.forEach(function (b, k) { b.classList.toggle('is-selected', k === name); b.setAttribute('aria-pressed', k === name ? 'true' : 'false'); });
    $('detail').hidden = false; $('dTitle').textContent = 'MUNICIPALITY OF ' + name; dstate('Loading barangays...', 'loading');
    poller.poke();
    $('detail').scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' });
    $('dTitle').focus({ preventScroll: true });
  }
  function closeDetail() {
    var prev = sel; sel = null; try { sessionStorage.removeItem('mon.sel'); } catch (e) {}
    $('detail').hidden = true;
    cardMap.forEach(function (b) { b.classList.remove('is-selected'); b.setAttribute('aria-pressed', 'false'); });
    poller.poke(); if (prev && cardMap.get(prev)) cardMap.get(prev).focus();
  }
  $('back').addEventListener('click', closeDetail);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && sel) closeDetail(); });
  $('date').addEventListener('change', function (e) { dateVal = e.target.value; poller.poke(); });
  $('today').addEventListener('click', function () { $('date').value = ''; dateVal = ''; poller.poke(); });
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poller.nudge(); });
  window.addEventListener('online', function () { poller.nudge(); });
  window.addEventListener('offline', function () { onState('offline'); });
  window.addEventListener('pagehide', function () { poller.stop(); });
  if (sel) { $('detail').hidden = false; $('dTitle').textContent = 'MUNICIPALITY OF ' + sel; dstate('Loading barangays...', 'loading'); }
  poller.start();
})(typeof window !== 'undefined' ? window : globalThis);
