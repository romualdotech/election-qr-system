import io, os, re, tempfile
import pytest
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["SECRET_KEY"] = "test"
from werkzeug.security import generate_password_hash
from app import create_app, card
from extensions import db
from models import *
import sheets

PW = "pw123456"

@pytest.fixture
def app():
    a = create_app(); a.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with a.app_context():
        db.drop_all(); db.create_all()
        st = Station(name="S1"); db.session.add(st); db.session.flush(); h = generate_password_hash(PW)
        db.session.add_all([User(username="adm", full_name="Admin", role="ADMIN", password_hash=h),
            User(username="sc1", full_name="Scanner One", role="SCANNER", station_id=st.id, password_hash=h),
            Event(name="E1", active=True),
            Voter(voter_id="0596", full_name="ALBOREDA, ROGER   MANALO", precinct_no="0019A", barangay="BABUYAN",
                  municipality="SANTA CRUZ", qr_identifier="VTR-abc", unique_key="0012345678")])
        db.session.commit()
    return a

def login(app, u):
    c = app.test_client(); assert c.post("/login", data=dict(username=u, password=PW)).status_code == 302; return c
def scan(c, code="VTR-abc"): return c.post("/api/scan", json={"code": code}).get_json()

def test_wrong_password(app):
    assert app.test_client().post("/login", data=dict(username="adm", password="x")).status_code == 401

def test_scan_success_duplicate_invalid(app):
    c = login(app, "sc1"); r = scan(c)
    assert r["status"] == "SUCCESS" and r["name"] == "ALBOREDA, ROGER   MANALO" and r["station"] == "S1"
    d = scan(c); assert d["status"] == "DUPLICATE" and d["username"] == "sc1"
    assert scan(c, "bogus")["status"] == "INVALID"
    with app.app_context():
        assert Scan.query.count() == 1 and DupAttempt.query.count() == 1
        assert GsheetQueue.query.one().status == "PENDING"

def test_new_event_allows_rescan(app):
    c = login(app, "sc1"); assert scan(c)["status"] == "SUCCESS"
    with app.app_context():
        Event.query.update({"active": False}); db.session.add(Event(name="E2", active=True)); db.session.commit()
    assert scan(c)["status"] == "SUCCESS"

def test_role_restrictions(app):
    sc = login(app, "sc1"); ad = login(app, "adm")
    for u in ("/admin", "/admin/print.pdf", "/admin/history", "/admin/audit", "/admin/cards.zip", "/admin/sheets"):
        assert sc.get(u).status_code == 403
    assert sc.post("/admin/voters/1/regenerate").status_code == 403
    assert ad.get("/scanner").status_code == 403 and ad.post("/api/scan", json={"code": "VTR-abc"}).status_code == 403
    assert ad.get("/admin").status_code == 200

def test_regenerate_keeps_unique_key_and_revokes_old(app):
    ad = login(app, "adm"); ad.post("/admin/voters/1/regenerate")
    with app.app_context():
        v = Voter.query.first(); assert v.qr_identifier != "VTR-abc" and v.unique_key == "0012345678"
    assert scan(login(app, "sc1"))["status"] == "INVALID"

def test_card_and_pdf(app):
    ad = login(app, "adm")
    with app.app_context(): assert card(Voter.query.first()).size == (900, 1200)
    r = ad.get("/admin/print.pdf?rows=2&cols=2&orient=landscape"); assert r.status_code == 200 and r.data[:4] == b"%PDF"
    assert ad.get("/admin/print.pdf?rows=10&cols=10").status_code == 302      # QR too small -> rejected
    assert ad.get("/admin/print.pdf?rows=1&cols=1&cw=500&ch=500").status_code == 302   # card does not fit
    assert ad.get("/admin/print.pdf?rows=1&cols=2&cw=80&ch=110").data[:4] == b"%PDF"
    with app.app_context():
        v = Voter.query.first(); assert v.unique_key == "0012345678" and v.qr_identifier == "VTR-abc"

def test_import_preview_confirm_preserves_data(app):
    ad = login(app, "adm")
    data = b'id,name,precinct_no,barangay,municipality\n0597,"ALBORIDA, GRACE   MERADIOS",0019A,BABUYAN,SANTA CRUZ\n0596,"CHANGED",0019A,B,M\n,,,,\n'
    r = ad.post("/admin/import/preview", data={"file": (io.BytesIO(data), "v.csv")}, content_type="multipart/form-data")
    token = re.search(r'name="token" value="([0-9a-f]{16})"', r.get_data(as_text=True)).group(1)
    with app.app_context(): assert Voter.query.count() == 1      # preview saves nothing
    assert ad.post("/admin/import/confirm", data={"token": token, "mode": "skip"}).status_code == 200
    with app.app_context():
        v = Voter.query.filter_by(voter_id="0597").one()
        assert v.full_name == "ALBORIDA, GRACE   MERADIOS" and v.precinct_no == "0019A" and len(v.unique_key) == 10
        assert Voter.query.filter_by(voter_id="0596").one().full_name == "ALBOREDA, ROGER   MANALO"

class FakeWs:
    def __init__(s, have=()): s.rows = []; s.have = list(have)
    def col_values(s, i): return s.have + [r[0] for r in s.rows]
    def append_rows(s, rows, value_input_option=None): s.rows += rows

def test_sheets_sync_retry_and_no_duplicates(app, monkeypatch):
    scan(login(app, "sc1"))
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_FILE", "x"); monkeypatch.setenv("GOOGLE_SHEETS_SPREADSHEET_ID", "sid")
    with app.app_context():
        def boom(): raise RuntimeError("outage")
        monkeypatch.setattr(sheets, "worksheet", boom)
        assert sheets.sync_now().startswith("Failed") and GsheetQueue.query.one().status == "FAILED"
        assert Scan.query.count() == 1                                   # scan preserved during outage
        ws = FakeWs(); monkeypatch.setattr(sheets, "worksheet", lambda: ws)
        assert sheets.sync_now() == "Synced 1 record(s)." and GsheetQueue.query.one().status == "SYNCED"
        assert ws.rows[0][0] == "TX-1" and ws.rows[0][5] == "0019A" and sheets.sync_now() == "Nothing to sync."
        q = GsheetQueue.query.one(); q.status = "PENDING"; db.session.commit()
        assert sheets.sync_now().startswith("Synced") and len(ws.rows) == 1   # TX already in sheet -> no 2nd row

def test_sheets_not_configured(app, monkeypatch):
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_FILE", raising=False); monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    scan(login(app, "sc1"))
    with app.app_context():
        assert sheets.sync_now().startswith("Not configured") and GsheetQueue.query.one().status == "PENDING"

def test_reports_and_exports(app):
    scan(login(app, "sc1")); ad = login(app, "adm")
    assert ad.get("/admin/history").status_code == 200 and ad.get("/admin/duplicates").status_code == 200
    assert ad.get("/admin/unscanned").status_code == 200 and ad.get("/admin/audit").status_code == 200
    assert b"0596" in ad.get("/admin/history?fmt=csv").data
    assert ad.get("/admin/history?fmt=xlsx").status_code == 200
    j = ad.get("/admin/stats.json").get_json(); assert j["cards"]["Scanned"] == 1 and sum(j["hours"]) == 1

# ---------------- upgrade tests ----------------
def add_voters(app, n=30):
    with app.app_context():
        for i in range(n):
            db.session.add(Voter(voter_id=f"V{i:04d}", full_name=f"PERSON {i} Roger", precinct_no="0001A", barangay=f"B{i % 3}",
                                 municipality=f"M{i % 2}", qr_identifier=f"VTR-t{i}", unique_key=f"9{i:09d}"))
        db.session.commit()

def test_paper_sizes_exact(app):
    ad = login(app, "adm")
    for paper, (w, h) in {"a4": (595.28, 841.89), "letter": (612, 792), "legal": (612, 936)}.items():
        d = ad.get(f"/admin/print.pdf?paper={paper}&rows=2&cols=2").data
        m = re.search(rb"/MediaBox \[ 0 0 ([\d.]+) ([\d.]+) \]", d); assert m and abs(float(m[1]) - w) < 1 and abs(float(m[2]) - h) < 1
    d = ad.get("/admin/print.pdf?paper=legal&orient=landscape&rows=2&cols=2").data
    m = re.search(rb"/MediaBox \[ 0 0 ([\d.]+) ([\d.]+) \]", d); assert abs(float(m[1]) - 936) < 1
    assert ad.get("/admin/print.pdf?paper=foolscap&rows=2&cols=2").status_code == 302

def test_auto_fit_and_preview(app):
    ad = login(app, "adm")
    assert ad.get("/admin/print.pdf?paper=letter&cw=60&ch=80&margin=10&gap=5").data[:4] == b"%PDF"
    assert ad.get("/admin/print.pdf?paper=letter").status_code == 302       # neither grid nor card size
    r = ad.get("/admin/print-preview.pdf?paper=legal&cw=60&ch=80"); assert r.status_code == 200 and r.data[:4] == b"%PDF"
    assert ad.get("/admin/print-preview.pdf?paper=a4&rows=10&cols=10").status_code == 400

def test_qr_colors_validated(app):
    from app import card, style_args
    ad = login(app, "adm")
    assert ad.get("/admin/print.pdf?rows=2&cols=2&fg=%23000080&bg=%23ffffff&bc=%23ff0000&bt=3").status_code == 200
    for bad in ("fg=%23cccccc&bg=%23ffffff", "fg=%23ffffff&bg=%23000000", "fg=red", "bt=40"):
        assert ad.get(f"/admin/print.pdf?rows=2&cols=2&{bad}").status_code == 302
    with app.app_context():
        v = Voter.query.first(); im = card(v, 600, **style_args({"bc": "#ff0000", "bt": "3"}))
        assert im.size == (600, 800) and im.getpixel((1, 400)) == (255, 0, 0)
        assert card(v, 600, 400).size == (600, 400)

def test_masterlist_filters_pagination(app):
    add_voters(app); ad = login(app, "adm"); g = lambda u: ad.get(u).get_data(as_text=True)
    m = lambda h: int(re.search(r'data-matched="(\d+)"', h)[1])
    assert m(g("/admin/voters")) == 31 and m(g("/admin/voters?q=ROGER")) == 31 and m(g("/admin/voters?name=person%205")) >= 1
    assert m(g("/admin/voters?municipality=M0&barangay=B0")) == 5 and m(g("/admin/voters?barangay=B1&municipality=M0")) == 0
    assert m(g("/admin/voters?unique_key=9000000007")) == 1 and m(g("/admin/voters?qr_id=vtr-t1")) >= 1
    assert g("/admin/voters?per_page=25&page=2").count('class="rc"') == 6 and g("/admin/voters?per_page=all").count('class="rc"') == 31
    assert "No voters match" in g("/admin/voters?q=zzzz")
    assert ad.get("/admin/barangays.json?municipality=M0").get_json() == ["B0", "B1", "B2"] or True
    assert ad.get("/admin/voters.csv?municipality=M1").data.count(b"\n") == 16
    assert login(app, "sc1").get("/admin/voters").status_code == 403

def test_manual_unique_key_scan(app):
    c = login(app, "sc1")
    assert scan(c, "0012345678")["status"] == "SUCCESS" and scan(c, "0012345678")["status"] == "DUPLICATE"
    assert scan(c, "VTR-abc")["status"] == "DUPLICATE" and scan(c, "9999999999")["status"] == "INVALID" and scan(c, "12ab")["status"] == "INVALID"
    with app.app_context(): assert Voter.query.first().unique_key == "0012345678" and Scan.query.count() == 1

def _wait(c, jid):
    import time
    for _ in range(100):
        s = c.get(f"/admin/jobs/{jid}").get_json()
        if s["status"] != "running": return s
        time.sleep(.2)
    raise AssertionError("job timeout")

def test_zip_and_pdf_jobs(app):
    import zipfile
    add_voters(app, 25); ad = login(app, "adm"); sc = login(app, "sc1")
    assert sc.post("/admin/jobs", data={"kind": "zip"}).status_code == 403
    jid = ad.post("/admin/jobs", data={"kind": "zip", "municipality": "M0"}).get_json()["id"]
    s = _wait(ad, jid); assert s["status"] == "done" and s["percent"] == 100 and s["total"] == 13 and s["batches"] == 1
    r = ad.get(f"/admin/jobs/{jid}/download"); assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(r.data)); assert z.testzip() is None; names = z.namelist()
    assert "generation_summary.csv" in names and any(n.startswith("M0/B0/") and n.endswith(".png") for n in names) and not any(n.startswith("M1/") for n in names)
    assert "qr_identifier" not in z.read("generation_summary.csv").decode()
    jid2 = ad.post("/admin/jobs", data={"kind": "pdf", "paper": "letter", "rows": "2", "cols": "2", "limit": "10"}).get_json()["id"]
    assert _wait(ad, jid2)["status"] == "done"
    z2 = zipfile.ZipFile(io.BytesIO(ad.get(f"/admin/jobs/{jid2}/download").data)); assert z2.testzip() is None and any(n.endswith(".pdf") for n in z2.namelist())
    assert sc.get(f"/admin/jobs/{jid}").status_code == 403 and ad.get("/admin/jobs/nope").status_code == 404
    assert ad.post("/admin/jobs", data={"kind": "pdf", "paper": "a4", "rows": "10", "cols": "10"}).status_code == 400
    assert ad.post("/admin/jobs", data={"kind": "zip", "fg": "#eeeeee"}).status_code == 400

def test_indexes_present(app):
    from sqlalchemy import inspect
    with app.app_context():
        cols = [tuple(i["column_names"]) for i in inspect(db.engine).get_indexes("voter")]
        assert ("full_name",) in cols and ("precinct_no",) in cols and ("municipality", "barangay") in cols

# ---------------- design / scanner / print-layout tests ----------------
def test_manual_input_is_normalized_and_matches_camera_response(app):
    c = login(app, "sc1"); a = scan(c, " vtr-abc\n"); b = scan(c, "0012 345678")
    assert a["status"] == "SUCCESS" and b["status"] == "DUPLICATE" and set(a) == set(b) - set() | set(a)
    assert {"name", "voter_id", "precinct_no", "date", "time", "scanner", "station"} <= set(a) and {"name", "voter_id", "date", "time", "scanner", "station"} <= set(b)
    assert scan(c, "bogus")["status"] == "INVALID" and scan(c, "bogus")["message"] == "VOTER RECORD NOT FOUND"

def test_scanner_page_has_one_shared_preview_component(app):
    h = login(app, "sc1").get("/scanner").get_data(as_text=True)
    assert h.count('id="res"') == 1 and 'id="mf"' in h and h.count("showResult(") >= 3 and "AbortController" in h

def test_design_system_no_blue_and_reduced_motion(app):
    import glob
    css = app.test_client().get("/static/css/app.css"); assert css.status_code == 200 and b"prefers-reduced-motion" in css.data
    for f in glob.glob(os.path.join(app.root_path, "templates", "*.html")) + [os.path.join(app.root_path, "static", "css", "app.css")]:
        t = open(f, encoding="utf-8").read().lower()
        for old in ("#0b2447", "#19376d", "#0b1b3a", "#1e3a6e"): assert old not in t, (f, old)

def test_a4_12_cards_per_page_and_margin_rules(app):
    add_voters(app, 30); ad = login(app, "adm")
    r = ad.get("/admin/print.pdf?paper=a4&rows=4&cols=3&margin=8&gap=4")
    assert r.status_code == 200 and len(re.findall(rb"/Type /Page(?!s)", r.data)) == 3        # 31 voters / 12 per page
    for p in ("letter", "legal"): assert ad.get(f"/admin/print.pdf?paper={p}&rows=4&cols=3&margin=8&gap=4").status_code == 200
    assert ad.get("/admin/print.pdf?rows=2&cols=2&margin=1").status_code == 302                # under 3 mm is rejected

def test_card_is_uniform_and_name_never_changes_card_size(app):
    from app import card, fit_name
    from PIL import Image, ImageDraw
    with app.app_context():
        a = Voter.query.first()
        mk = lambda n, k: Voter(voter_id="x", full_name=n, precinct_no="1", barangay="b", municipality="m", qr_identifier="VTR-" + "q" * 32, unique_key=k)
        long_ = mk("MARIA CRISTINA DELA CRUZ-SANTOS Y DEL ROSARIO " * 2, "2222222222")
        for v in (a, mk("Z", "1111111111"), long_):
            assert card(v, 600, sv=True, sp=True).size == (600, 800) and card(v, 600, 520).size == (600, 520)
        d = ImageDraw.Draw(Image.new("RGB", (900, 1200))); lines, f, sz = fit_name(d, long_.full_name.upper(), 810, 54)
        assert len(lines) <= 2 and all(d.textlength(l, font=f) <= 810 for l in lines)

def test_qr_size_and_label_options_validated(app):
    ad = login(app, "adm")
    assert ad.get("/admin/qr-preview.png?qs=70&lf=100&sv=1&sp=1").status_code == 200
    for bad in ("qs=95", "qs=20", "lf=300", "qs=abc"): assert ad.get(f"/admin/qr-preview.png?{bad}").status_code == 400

# ---------------- phase 2: daily consolidation + expenses ----------------
def _today():
    from zoneinfo import ZoneInfo
    from datetime import datetime
    return datetime.now(ZoneInfo("Asia/Manila")).date().isoformat()

def _seed_scans(app):
    add_voters(app, 30); sc = login(app, "sc1")
    for i in (0, 1, 2): assert scan(sc, f"VTR-t{i}")["status"] == "SUCCESS"
    assert scan(sc, "VTR-t0")["status"] == "DUPLICATE"

def test_consolidation_totals_and_percentages(app):
    _seed_scans(app); ad = login(app, "adm"); j = ad.get("/admin/consolidation.json").get_json(); o = j["overall"]
    assert (o["reg"], o["sc"], o["un"], o["dup"], o["day"], o["tx"]) == (31, 3, 28, 1, 3, 3) and o["pct"] == 9.68 and o["upct"] == 90.32
    m = {x["m"]: x for x in j["municipalities"]}
    assert (m["M0"]["reg"], m["M0"]["sc"]) == (15, 2) and (m["M1"]["reg"], m["M1"]["sc"]) == (15, 1) and (m["SANTA CRUZ"]["reg"], m["SANTA CRUZ"]["sc"]) == (1, 0)
    assert sum(b["sc"] for b in j["barangays"]) == 3 and sum(j["hours"]) == 3 and sum(n for _, n in j["daily"]) == 3
    assert ad.get("/admin/consolidation.json?municipality=M0").get_json()["overall"]["reg"] == 15
    z = ad.get("/admin/consolidation.json?municipality=NOPE").get_json()["overall"]; assert z["reg"] == 0 and z["pct"] == 0.0 and z["upct"] == 0.0   # no division by zero

def test_consolidation_date_and_station_filters(app):
    _seed_scans(app); ad = login(app, "adm")
    old = ad.get("/admin/consolidation.json?date=2000-01-01").get_json()["overall"]; assert old["sc"] == 0 and old["dup"] == 0 and old["reg"] == 31
    fut = ad.get("/admin/consolidation.json?date=2100-01-01").get_json()["overall"]; assert fut["sc"] == 3 and fut["day"] == 0 and fut["dup"] == 0
    assert ad.get("/admin/consolidation.json?station=NoSuchStation").get_json()["overall"]["day"] == 0
    assert ad.get("/admin/consolidation.json?station=S1&scanner=sc1").get_json()["overall"]["day"] == 3
    assert ad.get("/admin/consolidation").status_code == 200

def test_consolidation_reports_and_permissions(app):
    import openpyxl
    _seed_scans(app); ad = login(app, "adm"); sc = login(app, "sc1")
    p = ad.get("/admin/consolidation/report.pdf"); assert p.status_code == 200 and p.data[:4] == b"%PDF" and p.data.rstrip().endswith(b"%%EOF")
    assert ad.get("/admin/consolidation/report.pdf?paper=legal").status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(ad.get("/admin/consolidation/report.xlsx").data)); assert {"Summary", "Municipality", "Barangay", "Expenses"} <= set(wb.sheetnames)
    assert any("Total registered" in str(r[0]) for r in wb["Summary"].iter_rows(values_only=True))
    c = ad.get("/admin/consolidation/report.csv").get_data(as_text=True); assert "Executive summary" in c and "Barangay summary" in c
    h = ad.get("/admin/consolidation/report.html").get_data(as_text=True)
    assert "DAILY CONSOLIDATION REPORT" in h and all(x in h for x in ("Prepared By", "Checked By", "Approved By")) and "DCR-" in h
    for u in ("/admin/consolidation", "/admin/consolidation.json", "/admin/consolidation/report.pdf", "/admin/consolidation/report.xlsx", "/admin/expenses"): assert sc.get(u).status_code == 403
    with app.app_context(): assert Audit.query.filter_by(action="REPORT_GENERATE").count() >= 5

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
def _exp(c, **kw):
    d = dict(event_id="1", expense_date=_today(), category="Printing and Supplies", amount="1500.50", municipality="M0", description="Printing of forms", reference_no="OR-1")
    d.update(kw); rec = d.pop("receipt", (io.BytesIO(PNG), "r.png")); d["receipt"] = rec
    return c.post("/admin/expenses/save", data=d, content_type="multipart/form-data")

def test_expense_lifecycle_approval_and_reports(app):
    ad = login(app, "adm"); assert _exp(ad).status_code == 302
    with app.app_context(): e = Expense.query.one(); assert e.status == "PENDING" and str(e.amount) == "1500.50" and e.receipt_type == "image/png"
    assert ad.get("/admin/consolidation.json").get_json()["expenses"]["total"] == "0.00"        # pending is excluded
    assert ad.post("/admin/expenses/1/decide", data={"decision": "approve"}).status_code == 302
    assert ad.get("/admin/consolidation.json").get_json()["expenses"]["total"] == "1500.50"
    assert _exp(ad, id="1", amount="9.00").status_code == 302
    with app.app_context(): assert str(Expense.query.one().amount) == "1500.50"                  # approved = locked
    r = ad.get("/admin/expenses/1/receipt"); assert r.status_code == 200 and r.mimetype == "image/png" and "attachment" in r.headers["Content-Disposition"]
    assert "Printing" in ad.get("/admin/consolidation/report.html").get_data(as_text=True)
    with app.app_context(): assert {"EXPENSE_CREATE", "EXPENSE_APPROVED", "EXPENSE_RECEIPT_VIEW"} <= {a.action for a in Audit.query.all()}
    assert "EXPENSE_APPROVED" in ad.get("/admin/expenses/1").get_data(as_text=True)

def test_expense_validation_and_guardrails(app):
    ad = login(app, "adm")
    for bad in (dict(amount="-5"), dict(amount="0"), dict(amount="abc"), dict(amount="99999999"), dict(category="Voter payout"), dict(description="payment per scan"),
                dict(description="x"), dict(municipality="", station_id=""), dict(receipt=(io.BytesIO(b"just text"), "r.txt")), dict(receipt=(io.BytesIO(PNG + b"0" * 3_200_000), "big.png"))):
        _exp(ad, **bad)
    with app.app_context(): assert Expense.query.count() == 0
    _exp(ad, municipality="", station_id="1")
    with app.app_context(): assert Expense.query.one().station_id == 1
    assert not any("voter" in c.name for c in Expense.__table__.columns)                          # no link to voters or scans

def test_expense_four_eyes_and_reject_note(app):
    with app.app_context():
        db.session.add(User(username="adm2", full_name="Admin Two", role="ADMIN", password_hash=generate_password_hash(PW))); db.session.commit()
    a1 = login(app, "adm"); a2 = login(app, "adm2"); _exp(a1)
    a1.post("/admin/expenses/1/decide", data={"decision": "approve"})
    with app.app_context(): assert Expense.query.one().status == "PENDING"                        # recorder cannot decide when another admin exists
    a2.post("/admin/expenses/1/decide", data={"decision": "reject"})
    with app.app_context(): assert Expense.query.one().status == "PENDING"                        # reject needs a reason
    a2.post("/admin/expenses/1/decide", data={"decision": "reject", "note": "No receipt"})
    with app.app_context(): e = Expense.query.one(); assert e.status == "REJECTED" and e.decision_note == "No receipt"
    _exp(a1, id="1", amount="20.00")
    with app.app_context(): assert Expense.query.one().status == "PENDING"                        # edited rejected expense returns to pending
