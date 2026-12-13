import time, threading
from datetime import datetime, timezone
from flask import render_template, request, jsonify
from sqlalchemy import func, select
from extensions import db
from models import Voter, Scan, DupAttempt
from admin5 import ctx
from monitor_core import build, pct

REG_TTL, MAX_CACHE = 60, 16
_lock = threading.Lock()
_reg = {"t": 0.0, "data": {}}
_cache = {}                       # (event id, day) -> (token, snapshot): one computation serves every admin session
KEYS = (Voter.municipality, Voter.barangay)

def _now():
    return time.time()

def reset_cache():
    with _lock:
        _cache.clear(); _reg.update(t=0.0, data={})

def _grp(q):
    return {(m or "-", b or "-"): n for m, b, n in db.session.execute(q)}

def registered():
    """Eligible voters per (municipality, barangay). Changes rarely, so it is cached for REG_TTL seconds."""
    with _lock:
        if _now() - _reg["t"] < REG_TTL: return _reg["data"]
    data = _grp(select(*KEYS, func.count(Voter.id)).where(Voter.registration_status == "ACTIVE").group_by(*KEYS))
    with _lock: _reg.update(t=_now(), data=data)
    return data

def scanned(c, day_only):
    q = (select(*KEYS, func.count(Scan.id)).select_from(Scan).join(Voter, Scan.voter_pk == Voter.id)
         .where(Scan.event_id == c["ev"].id, Scan.scanned_at < c["end"], Voter.registration_status == "ACTIVE").group_by(*KEYS))
    return _grp(q.where(Scan.scanned_at >= c["start"]) if day_only else q)

def dups(c):
    return _grp(select(*KEYS, func.count(DupAttempt.id)).select_from(DupAttempt).join(Voter, DupAttempt.voter_pk == Voter.id)
                .where(DupAttempt.event_id == c["ev"].id, DupAttempt.attempted_at >= c["start"], DupAttempt.attempted_at < c["end"],
                       Voter.registration_status == "ACTIVE").group_by(*KEYS))

def token(c):
    """Cheap change marker: newest scan id + newest duplicate id (+ event, day, minute bucket for registered counts)."""
    ev = c["ev"].id
    s = db.session.scalar(select(func.coalesce(func.max(Scan.id), 0)).where(Scan.event_id == ev))
    d = db.session.scalar(select(func.coalesce(func.max(DupAttempt.id), 0)).where(DupAttempt.event_id == ev))
    return f"{ev}.{c['day']:%Y%m%d}.{s}.{d}.{int(_now() // REG_TTL)}"

def snapshot(c, tok):
    key = (c["ev"].id, c["day"])
    with _lock: hit = _cache.get(key)
    if hit and hit[0] == tok: return hit[1]
    muns, brg, tot = build(registered(), scanned(c, False), scanned(c, True), dups(c))
    snap = dict(event=dict(id=c["ev"].id, name=c["ev"].name), day=c["day"].isoformat(), totals=tot, municipalities=muns, barangays=brg)
    with _lock:
        if len(_cache) >= MAX_CACHE: _cache.clear()
        _cache[key] = (tok, snap)
    return snap

def _json(d):
    r = jsonify(d); r.headers["Cache-Control"] = "no-store"; return r

def register(app, role_required, log):
    @app.get("/admin/monitor")
    @role_required("ADMIN")
    def monitor():
        return render_template("monitor.html")

    @app.get("/admin/monitor/data")
    @role_required("ADMIN")
    def monitor_data():
        a = request.args; c = ctx({"event_id": a.get("event_id"), "date": a.get("date")})
        sel = (a.get("municipality") or "").strip()[:120]; now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if not c["ev"]:
            ver = "none"
            if a.get("since") == ver: return _json(dict(changed=False, version=ver, server_time=now))
            zero = dict(name="TOTAL", reg=0, sc=0, day=0, un=0, dup=0, pct=0.0, upct=0.0, tone="low")
            return _json(dict(changed=True, version=ver, server_time=now, empty="no_event", event=None, day=c["day"].isoformat(),
                              totals=zero, municipalities=[], selected=None))
        tok = token(c); ver = f"{tok}|{sel}"
        if a.get("since") == ver: return _json(dict(changed=False, version=ver, server_time=now))   # nothing new: tiny answer
        snap = snapshot(c, tok)
        out = {k: snap[k] for k in ("event", "day", "totals", "municipalities")}
        out.update(changed=True, version=ver, server_time=now, selected=None)
        if sel: out["selected"] = dict(name=sel, found=sel in snap["barangays"], barangays=snap["barangays"].get(sel, []))
        return _json(out)
