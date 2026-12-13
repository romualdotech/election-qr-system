"""Flask tests for the real time monitoring section.  Run:  python -m pytest -q tests
Reconnection / backoff / overlap behaviour of the browser code is tested in tests/monitor_poller.test.js (Node)."""
import json, os, pytest
from test_app import app, login, scan, add_voters, PW           # reuse the existing fixtures and helpers
import admin6
from extensions import db
from models import *
from werkzeug.security import generate_password_hash

FOOTER = "© Developed By: Noel Echon Romualdo"

@pytest.fixture(autouse=True)
def fresh_cache():
    admin6.reset_cache(); yield; admin6.reset_cache()

@pytest.fixture
def stable_clock(monkeypatch):
    monkeypatch.setattr(admin6, "_now", lambda: 1_000_000.0)      # keep the minute bucket of the token fixed inside a test

def seed(app):
    add_voters(app, 30); sc = login(app, "sc1")
    for i in (0, 1, 2): assert scan(sc, f"VTR-t{i}")["status"] == "SUCCESS"
    assert scan(sc, "VTR-t0")["status"] == "DUPLICATE"
    return sc

def data(c, **q): return c.get("/admin/monitor/data", query_string=q).get_json()

def test_authorization(app):
    anon = app.test_client(); sc = login(app, "sc1"); ad = login(app, "adm")
    for u in ("/admin/monitor", "/admin/monitor/data"):
        r = anon.get(u); assert r.status_code == 302 and "/login" in r.headers["Location"]
        assert sc.get(u).status_code == 403
        assert ad.get(u).status_code == 200

def test_municipality_cards_use_real_data_and_match_consolidation(app, stable_clock):
    seed(app); ad = login(app, "adm"); d = data(ad); t = d["totals"]
    assert [m["name"] for m in d["municipalities"]] == ["M0", "M1", "SANTA CRUZ"]                # alphabetical
    m = {x["name"]: x for x in d["municipalities"]}
    assert (m["M0"]["reg"], m["M0"]["sc"], m["M0"]["un"]) == (15, 2, 13) and (m["M1"]["reg"], m["M1"]["sc"]) == (15, 1)
    assert m["M0"]["pct"] == 13.33 and m["M0"]["tone"] == "low" and m["SANTA CRUZ"]["sc"] == 0
    assert (t["reg"], t["sc"], t["un"], t["day"], t["dup"]) == (31, 3, 28, 3, 1) and t["pct"] == 9.68
    j = ad.get("/admin/consolidation.json").get_json()["municipalities"]                           # same definitions as Daily Consolidation
    for x in j: assert (m[x["m"]]["reg"], m[x["m"]]["sc"], m[x["m"]]["day"], m[x["m"]]["dup"]) == (x["reg"], x["sc"], x["day"], x["dup"])

def test_barangay_drilldown(app, stable_clock):
    seed(app); ad = login(app, "adm"); d = data(ad, municipality="M0"); s = d["selected"]
    assert s["name"] == "M0" and s["found"] and [b["name"] for b in s["barangays"]] == ["B0", "B1", "B2"]
    assert sum(b["reg"] for b in s["barangays"]) == 15 and sum(b["sc"] for b in s["barangays"]) == 2
    assert {"reg", "sc", "day", "un", "dup", "pct", "upct"} <= set(s["barangays"][0])
    u = data(ad, municipality="NOPE")["selected"]; assert u["found"] is False and u["barangays"] == []
    assert data(ad)["selected"] is None

def test_empty_states(app, stable_clock):
    ad = login(app, "adm")
    z = data(ad); assert z["totals"]["sc"] == 0 and z["totals"]["pct"] == 0.0 and z["municipalities"][0]["name"] == "SANTA CRUZ"   # no scans yet
    with app.app_context(): Voter.query.delete(); db.session.commit()
    admin6.reset_cache(); e = data(ad); assert e["municipalities"] == [] and e["totals"]["pct"] == 0.0 and e["totals"]["upct"] == 0.0
    with app.app_context(): Event.query.delete(); db.session.commit()
    admin6.reset_cache(); n = data(ad); assert n["empty"] == "no_event" and n["municipalities"] == []
    assert data(ad, since="none")["changed"] is False

def test_realtime_update_without_reload(app, stable_clock):
    add_voters(app, 30); sc = login(app, "sc1"); a1 = login(app, "adm")
    with app.app_context(): db.session.add(User(username="adm2", full_name="Admin Two", role="ADMIN", password_hash=generate_password_hash(PW))); db.session.commit()
    a2 = login(app, "adm2")
    d0 = data(a1); v0 = d0["version"]; assert d0["changed"] and d0["totals"]["sc"] == 0
    idle = data(a1, since=v0); assert idle["changed"] is False and "municipalities" not in idle            # nothing new -> tiny answer
    assert scan(sc, "VTR-t0")["status"] == "SUCCESS"                                                          # Browser B scans
    d1 = data(a1, since=v0); assert d1["changed"] and d1["version"] != v0 and d1["totals"]["sc"] == 1 and d1["totals"]["day"] == 1
    assert data(a2, since=v0)["totals"]["sc"] == 1                                                            # a second admin session sees it too
    assert scan(sc, "VTR-t0")["status"] == "DUPLICATE"
    d2 = data(a1, since=d1["version"]); assert d2["changed"] and d2["totals"]["dup"] == 1 and d2["totals"]["sc"] == 1   # duplicates counted, not scanned
    assert scan(sc, "VTR-t1")["status"] == "SUCCESS"                                                          # a different municipality
    d3 = data(a1, since=d2["version"], municipality="M1"); m = {x["name"]: x for x in d3["municipalities"]}
    assert m["M0"]["sc"] == 1 and m["M1"]["sc"] == 1 and sum(b["sc"] for b in d3["selected"]["barangays"]) == 1
    assert data(a1, since=d3["version"], municipality="M1")["changed"] is False

def test_changing_selection_forces_full_answer(app, stable_clock):
    seed(app); ad = login(app, "adm"); v = data(ad)["version"]
    r = data(ad, since=v, municipality="M0"); assert r["changed"] and r["selected"]["name"] == "M0"
    assert data(ad, since=r["version"], municipality="M0")["changed"] is False

def test_snapshot_is_shared_between_sessions(app, stable_clock):
    seed(app); ad = login(app, "adm"); d = data(ad)
    with app.app_context(): ev = Event.query.first().id
    assert any(k[0] == ev for k in admin6._cache)                       # one cached computation per event+day
    first = list(admin6._cache.values())[0][1]; data(ad, municipality="M1"); assert list(admin6._cache.values())[0][1] is first

def test_date_filter(app, stable_clock):
    seed(app); ad = login(app, "adm")
    old = data(ad, date="2000-01-01")["totals"]; assert old["sc"] == 0 and old["day"] == 0 and old["dup"] == 0 and old["reg"] == 31
    fut = data(ad, date="2100-01-01")["totals"]; assert fut["sc"] == 3 and fut["day"] == 0 and fut["dup"] == 0
    assert data(ad, date="not-a-date")["totals"]["day"] == 3          # invalid date falls back to today

def test_response_has_no_personal_data_and_is_not_cached(app, stable_clock):
    seed(app); ad = login(app, "adm"); r = ad.get("/admin/monitor/data", query_string={"municipality": "M0"})
    assert r.headers["Cache-Control"] == "no-store"
    body = r.get_data(as_text=True); assert "PERSON" not in body and "VTR-" not in body and "unique_key" not in body

def test_page_footer_login_and_navigation(app):
    ad = login(app, "adm"); h = ad.get("/admin/monitor").get_data(as_text=True)
    assert "REAL TIME MONITORING SECTION" in h and "monitor.js" in h and "monitor.css" in h and FOOTER in h and "Real Time Monitoring" in h
    assert FOOTER in app.test_client().get("/login").get_data(as_text=True)
    assert FOOTER in login(app, "sc1").get("/scanner").get_data(as_text=True)
    assert FOOTER in ad.get("/admin").get_data(as_text=True)

def test_existing_features_unharmed_and_expenses_stay_removed(app):
    seed(app); ad = login(app, "adm")
    for u in ("/admin", "/admin/voters", "/admin/consolidation", "/admin/history", "/admin/qr-generator", "/admin/consolidation/report.pdf",
              "/admin/consolidation/report.xlsx", "/admin/consolidation/report.csv", "/admin/consolidation/report.html"): assert ad.get(u).status_code == 200, u
    assert ad.get("/admin/expenses").status_code == 404 and "Operational Expenses" not in ad.get("/admin").get_data(as_text=True)
    assert "expense" in db.metadata.tables                                # legacy table kept, no migration needed
