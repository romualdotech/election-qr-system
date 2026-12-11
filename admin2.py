from datetime import date, datetime, timezone
from flask import render_template, request, redirect, url_for, flash
from flask_login import current_user
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash
from extensions import db
from models import *
import sheets

def register(app, role_required, log):
    back = lambda to="manage": redirect(url_for(to))
    def done(msg, action, desc):
        log(action, desc)
        try: db.session.commit(); flash(msg, "success")
        except IntegrityError: db.session.rollback(); flash("Name/username already exists.", "danger")
        return back()

    @app.get("/admin/manage")
    @role_required("ADMIN")
    def manage():
        return render_template("manage.html", events=Event.query.order_by(Event.id.desc()).all(),
            stations=Station.query.order_by(Station.id).all(),
            users=User.query.filter_by(role="SCANNER").order_by(User.id).all())

    @app.post("/admin/events/save")
    @role_required("ADMIN")
    def ev_save():
        f = request.form; name = f.get("name", "").strip()
        try: d = date.fromisoformat(f.get("event_date", ""))
        except ValueError: d = None
        if not name or not d: flash("Event name and a valid date are required.", "danger"); return back()
        e = db.session.get(Event, int(f["id"])) if f.get("id") else Event()
        if e is None: flash("Event not found.", "danger"); return back()
        e.name, e.event_date = name, d; db.session.add(e); db.session.flush()
        return done("Event saved.", "EVENT_SAVE", f"{e.id} {name}")

    @app.post("/admin/events/<int:i>/toggle")
    @role_required("ADMIN")
    def ev_toggle(i):
        e = db.get_or_404(Event, i)
        if e.active: e.active = False
        else: Event.query.update({"active": False}); e.active = True   # only one active event
        return done("Event " + ("activated." if e.active else "deactivated."), "EVENT_ACTIVE", f"{i} -> {e.active}")

    @app.post("/admin/stations/save")
    @role_required("ADMIN")
    def st_save():
        f = request.form; name = f.get("name", "").strip()
        if not name: flash("Station name required.", "danger"); return back()
        s = db.session.get(Station, int(f["id"])) if f.get("id") else Station()
        if s is None: flash("Station not found.", "danger"); return back()
        s.name, s.barangay = name, f.get("barangay", "").strip(); db.session.add(s); db.session.flush()
        return done("Station saved.", "STATION_SAVE", f"{s.id} {name}")

    @app.post("/admin/stations/<int:i>/toggle")
    @role_required("ADMIN")
    def st_toggle(i):
        s = db.get_or_404(Station, i); s.active = not s.active
        return done("Station updated.", "STATION_ACTIVE", f"{i} -> {s.active}")

    @app.post("/admin/users/save")
    @role_required("ADMIN")
    def us_save():
        f = request.form; pw = f.get("password", ""); name = f.get("full_name", "").strip()
        st = db.session.get(Station, int(f["station_id"])) if f.get("station_id") else None
        if not name or not st: flash("Full name and a station are required.", "danger"); return back()
        if pw and len(pw) < 8: flash("Password must be at least 8 characters.", "danger"); return back()
        if f.get("id"):
            u = User.query.filter_by(id=int(f["id"]), role="SCANNER").first()
            if not u: flash("Scanner not found.", "danger"); return back()
            u.full_name, u.station_id = name, st.id
            if pw: u.password_hash = generate_password_hash(pw)
            return done("Scanner updated" + (" and password reset." if pw else "."), "USER_UPDATE", u.username)
        un = f.get("username", "").strip()
        if not un or not pw: flash("Username and password (8+ chars) required.", "danger"); return back()
        db.session.add(User(username=un, full_name=name, role="SCANNER", station_id=st.id, password_hash=generate_password_hash(pw)))
        return done("Scanner created.", "USER_CREATE", un)

    @app.post("/admin/users/<int:i>/toggle")
    @role_required("ADMIN")
    def us_toggle(i):
        u = User.query.filter_by(id=i, role="SCANNER").first_or_404(); u.active = not u.active
        return done("Scanner " + ("activated." if u.active else "deactivated."), "USER_ACTIVE", f"{u.username} -> {u.active}")

    @app.get("/admin/sheets")
    @role_required("ADMIN")
    def sheets_page():
        cnt = {k: GsheetQueue.query.filter_by(status=k).count() for k in ("PENDING", "SYNCED", "FAILED")}
        ls = sheets.get("last_sync"); last = None
        if ls:
            last = datetime.fromisoformat(ls).astimezone(sheets.TZ).strftime("%Y-%m-%d %I:%M:%S %p")
        hist = GsheetQueue.query.order_by(GsheetQueue.id.desc()).limit(30).all()
        return render_template("sheets.html", cnt=cnt, last=last, sid=sheets.sheet_id(), creds=sheets.creds_ok(), hist=hist)

    @app.post("/admin/sheets/config")
    @role_required("ADMIN")
    def sheets_cfg():
        sheets.put("sheet_id", request.form.get("sheet_id", "").strip())
        return done("Spreadsheet ID saved.", "SHEETS_CONFIG", "spreadsheet id changed") if False else _cfg_done()

    def _cfg_done():
        log("SHEETS_CONFIG", "spreadsheet id changed"); db.session.commit(); flash("Spreadsheet ID saved.", "success")
        return back("sheets_page")

    @app.post("/admin/sheets/test")
    @role_required("ADMIN")
    def sheets_test():
        if not sheets.creds_ok() or not sheets.sheet_id():
            flash("Set the service-account credentials and the spreadsheet ID first.", "danger")
        else:
            try:
                ws = sheets.worksheet(); flash(f"Connected to '{ws.spreadsheet.title}'; worksheet '{ws.title}' is ready.", "success")
            except Exception as e: flash("Connection failed: " + str(e)[:250], "danger")
        return back("sheets_page")

    @app.post("/admin/sheets/sync")
    @role_required("ADMIN")
    def sheets_sync():
        msg = sheets.sync_now(); log("SHEETS_SYNC", msg); db.session.commit()
        flash(msg, "danger" if msg.startswith(("Failed", "Not conf")) else "info"); return back("sheets_page")
