import os, json, threading, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from extensions import db
from models import Setting, GsheetQueue, Scan

TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Manila"))
TAB = "ELECTION SCANNING RECORDS"
HEADERS = ["Transaction ID", "Event ID", "Scan Number", "Voter ID", "Full Name", "Precinct Number", "Barangay",
           "Municipality", "Scan Date", "Scan Time", "Scan Timestamp", "Scanner Username", "Scanning Station", "Scan Status"]
lock = threading.Lock()

def get(k, d=None):
    s = db.session.get(Setting, k); return s.value if s else d
def put(k, v):
    s = db.session.get(Setting, k)
    if not s: s = Setting(key=k); db.session.add(s)
    s.value = v
def sheet_id(): return get("sheet_id") or os.getenv("GOOGLE_SHEETS_SPREADSHEET_ID", "")
def creds_ok(): return bool(os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON") or os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE"))

def worksheet():
    import gspread
    if os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON"):
        gc = gspread.service_account_from_dict(json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]))
    else:
        gc = gspread.service_account(filename=os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"])
    sh = gc.open_by_key(sheet_id())
    try: ws = sh.worksheet(TAB)
    except gspread.WorksheetNotFound: ws = sh.add_worksheet(TAB, rows=1000, cols=len(HEADERS))
    if not ws.row_values(1): ws.insert_row(HEADERS, 1)
    return ws

def row(q):
    s = q.scan; v = s.voter; dt = s.scanned_at
    if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
    l = dt.astimezone(TZ)
    n = Scan.query.filter(Scan.event_id == s.event_id, Scan.id <= s.id).count()
    return [f"TX-{s.id}", s.event_id, n, v.voter_id, v.full_name, v.precinct_no, v.barangay, v.municipality,
            l.strftime("%Y-%m-%d"), l.strftime("%I:%M:%S %p"), l.isoformat(), s.scanner.username,
            s.station.name if s.station else "-", "SUCCESS"]

def sync_now():
    if not lock.acquire(blocking=False): return "A sync is already running."
    try:
        if not creds_ok() or not sheet_id(): return "Not configured (credentials or spreadsheet ID missing)."
        q = GsheetQueue.query.filter(GsheetQueue.status.in_(["PENDING", "FAILED"])).order_by(GsheetQueue.id).limit(200).all()
        if not q: return "Nothing to sync."
        try:
            ws = worksheet(); have = set(ws.col_values(1))     # stable TX ids: never append a row twice
            new = [x for x in q if f"TX-{x.scan_id}" not in have]
            if new: ws.append_rows([row(x) for x in new], value_input_option="RAW")
        except Exception as e:
            db.session.rollback()
            for x in GsheetQueue.query.filter(GsheetQueue.id.in_([y.id for y in q])):
                x.status = "FAILED"; x.attempts = (x.attempts or 0) + 1; x.last_error = str(e)[:300]
            db.session.commit(); return "Failed: " + str(e)[:200]
        now = datetime.now(timezone.utc)
        for x in q: x.status = "SYNCED"; x.synced_at = now; x.last_error = None
        put("last_sync", now.isoformat()); db.session.commit()
        return f"Synced {len(q)} record(s)."
    finally: lock.release()

def start_sync_loop(app):
    def run():
        while True:
            time.sleep(30)
            with app.app_context():
                try: sync_now()
                except Exception: db.session.rollback()
    threading.Thread(target=run, daemon=True).start()
