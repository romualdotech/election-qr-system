import io, os, re, csv, secrets, zipfile
from datetime import datetime, timezone, date, time as dtime, timedelta
from urllib.parse import urlencode
import pandas as pd
from flask import render_template, request, redirect, url_for, flash, send_file, Response, jsonify
from sqlalchemy import func
from extensions import db
from models import *

COLS = ["id", "name", "precinct_no", "barangay", "municipality"]
TOKEN = re.compile(r"[0-9a-f]{16}")

def safe(x):  # blocks spreadsheet formula injection in exports
    return "'" + x if isinstance(x, str) and x and x[0] in "=+-@" else x

def register(app, role_required, log):
    from app import card, png, new_qr, new_key, ph, TZ, style_args
    UP = os.path.join(app.root_path, "uploads")
    A = lambda: redirect(url_for("admin"))

    def respond(title, heads, rows, filters, name, limit=500):
        fmt = request.args.get("fmt")
        if fmt in ("csv", "xlsx"):
            out = [[safe(c) for c in r] for r in rows]
            log("REPORT_EXPORT", f"{name} {fmt} {len(out)} rows"); db.session.commit()
            if fmt == "csv":
                b = io.StringIO(); w = csv.writer(b); w.writerow(heads); w.writerows(out)
                return Response("\ufeff" + b.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={name}.csv"})
            b = io.BytesIO(); pd.DataFrame(out, columns=heads).to_excel(b, index=False); b.seek(0)
            return send_file(b, as_attachment=True, download_name=f"{name}.xlsx")
        qs = urlencode({k: v for k, v in request.args.items() if k != "fmt"})
        return render_template("table.html", title=title, heads=heads, rows=rows[:limit], total=len(rows), filters=filters, qs=qs, limit=limit)

    def eq(q, cols):
        for k, col in cols:
            if request.args.get(k): q = q.filter(col == request.args[k])
        return q

    # ---------- import with preview / confirmation / error report ----------
    @app.post("/admin/import/preview")
    @role_required("ADMIN")
    def imp_preview():
        f = request.files.get("file")
        if not f or not f.filename.lower().endswith((".csv", ".xlsx")):
            flash("Choose a .csv or .xlsx file.", "danger"); return A()
        try:
            df = (pd.read_csv if f.filename.lower().endswith(".csv") else pd.read_excel)(f, dtype=str, keep_default_na=False)
        except Exception:
            flash("The file could not be read.", "danger"); return A()
        df.columns = [str(c).strip() for c in df.columns]
        miss = [c for c in COLS if c not in df.columns]
        if miss: flash("Missing columns: " + ", ".join(miss), "danger"); return A()
        df = df[COLS].copy()
        existing = {v for (v,) in db.session.query(Voter.voter_id)}; seen = set(); st = []
        for _, r in df.iterrows():
            vid = r["id"]
            if not vid.strip() or not r["name"].strip(): st.append("INVALID")
            elif vid in seen: st.append("DUPLICATE_IN_FILE")
            elif vid in existing: st.append("EXISTS")
            else: st.append("NEW")
            seen.add(vid)
        df["status"] = st
        t = secrets.token_hex(8); os.makedirs(UP, exist_ok=True)
        df.to_csv(os.path.join(UP, t + ".csv"), index=False)
        bad = df[df.status.isin(["INVALID", "DUPLICATE_IN_FILE"])]
        bad.to_csv(os.path.join(UP, t + "_errors.csv"), index=False)
        return render_template("import_preview.html", token=t, counts=df.status.value_counts().to_dict(),
                               heads=list(df.columns), sample=df.head(30).values.tolist(), has_err=len(bad) > 0)

    @app.post("/admin/import/confirm")
    @role_required("ADMIN")
    def imp_confirm():
        t = request.form.get("token", ""); mode = request.form.get("mode", "skip"); path = os.path.join(UP, t + ".csv")
        if not TOKEN.fullmatch(t) or not os.path.exists(path):
            flash("Import session expired. Upload the file again.", "danger"); return A()
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        existing = {v.voter_id: v for v in Voter.query.all()}; used = set(); a = u = s = 0
        for _, r in df.iterrows():
            if r["status"] in ("INVALID", "DUPLICATE_IN_FILE"): continue
            cur = existing.get(r["id"])
            if cur is None:
                v = Voter(voter_id=r["id"], full_name=r["name"], precinct_no=r["precinct_no"], barangay=r["barangay"],
                          municipality=r["municipality"], qr_identifier=new_qr(), unique_key=new_key(used))
                db.session.add(v); existing[r["id"]] = v; a += 1
            elif mode == "update":
                cur.full_name, cur.precinct_no, cur.barangay, cur.municipality = r["name"], r["precinct_no"], r["barangay"], r["municipality"]; u += 1
            else: s += 1
        inv = int((df.status == "INVALID").sum()); dup = int((df.status == "DUPLICATE_IN_FILE").sum())
        log("VOTER_IMPORT", f"added {a}, updated {u}, skipped {s}, invalid {inv}, dup-in-file {dup}"); db.session.commit()
        os.remove(path)
        return render_template("import_done.html", a=a, u=u, s=s, inv=inv, dup=dup, token=t, has_err=inv + dup > 0)

    @app.get("/admin/import/errors/<token>.csv")
    @role_required("ADMIN")
    def imp_errors(token):
        p = os.path.join(UP, token + "_errors.csv")
        if not TOKEN.fullmatch(token) or not os.path.exists(p): flash("Error report not found.", "danger"); return A()
        return send_file(p, as_attachment=True, download_name="import_errors.csv")

    # ---------- QR regeneration, preview, ZIP ----------
    @app.post("/admin/voters/<int:i>/regenerate")
    @role_required("ADMIN")
    def regen(i):
        v = db.get_or_404(Voter, i); v.qr_identifier = new_qr()   # unique_key stays the same
        log("QR_REGENERATE", v.voter_id); db.session.commit()
        flash(f"New QR created for {v.voter_id}. The old QR no longer works - reprint the card.", "warning"); return A()

    @app.get("/admin/card/<int:i>/preview.png")
    @role_required("ADMIN")
    def card_preview(i):
        try: st = style_args(request.args)
        except ValueError as e: return str(e), 400
        return send_file(png(card(db.get_or_404(Voter, i), 600, **st)), mimetype="image/png")

    @app.get("/admin/cards.zip")
    @role_required("ADMIN")
    def cards_zip():
        q = eq(Voter.query, [("barangay", Voter.barangay), ("municipality", Voter.municipality), ("precinct_no", Voter.precinct_no)])
        vs = q.order_by(Voter.id).limit(501).all()
        if not vs: flash("No voters match the filter.", "danger"); return A()
        if len(vs) > 500: flash("ZIP limited to the first 500 cards. Filter by barangay/precinct for the rest.", "warning"); vs = vs[:500]
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", zipfile.ZIP_STORED) as z:
            for v in vs: z.writestr(f"card_{v.unique_key}.png", png(card(v, 900)).getvalue())
        log("QR_ZIP", f"{len(vs)} cards"); db.session.commit(); b.seek(0)
        return send_file(b, as_attachment=True, download_name="qr_cards.zip")

    # ---------- dashboard stats ----------
    @app.get("/admin/stats.json")
    @role_required("ADMIN")
    def stats():
        ev = Event.query.filter_by(active=True).first(); total = Voter.query.count()
        hours = [0] * 24; bar = {}; stn = {}; sc = dups = 0
        if ev:
            dups = DupAttempt.query.filter_by(event_id=ev.id).count()
            for s, v, st in (db.session.query(Scan, Voter, Station).join(Voter, Scan.voter_pk == Voter.id)
                             .outerjoin(Station, Scan.station_id == Station.id).filter(Scan.event_id == ev.id)):
                sc += 1; d = s.scanned_at if s.scanned_at.tzinfo else s.scanned_at.replace(tzinfo=timezone.utc)
                hours[d.astimezone(TZ).hour] += 1
                bar[v.barangay or "-"] = bar.get(v.barangay or "-", 0) + 1
                k = st.name if st else "-"; stn[k] = stn.get(k, 0) + 1
        tb = dict(db.session.query(Voter.barangay, func.count(Voter.id)).group_by(Voter.barangay).all())
        return jsonify(cards={"Registered voters": total, "Scanned": sc, "Not yet scanned": total - sc, "Duplicate attempts": dups,
                              "Scanned %": round(sc / total * 100, 2) if total else 0},
                       hours=hours, station=stn,
                       barangay=[{"n": k or "-", "scanned": bar.get(k or "-", 0), "total": t} for k, t in tb.items()])

    # ---------- history / duplicates / not scanned / audit ----------
    @app.get("/admin/history")
    @role_required("ADMIN")
    def history():
        a = request.args
        q = (db.session.query(Scan, Voter, User, Station, GsheetQueue).join(Voter, Scan.voter_pk == Voter.id)
             .join(User, Scan.scanner_id == User.id).outerjoin(Station, Scan.station_id == Station.id)
             .outerjoin(GsheetQueue, GsheetQueue.scan_id == Scan.id))
        if a.get("event_id", "").isdigit(): q = q.filter(Scan.event_id == int(a["event_id"]))
        try:
            if a.get("date_from"):
                q = q.filter(Scan.scanned_at >= datetime.combine(date.fromisoformat(a["date_from"]), dtime.min, TZ).astimezone(timezone.utc))
            if a.get("date_to"):
                q = q.filter(Scan.scanned_at < datetime.combine(date.fromisoformat(a["date_to"]) + timedelta(days=1), dtime.min, TZ).astimezone(timezone.utc))
        except ValueError: flash("Invalid date.", "danger")
        q = eq(q, [("barangay", Voter.barangay), ("municipality", Voter.municipality), ("precinct_no", Voter.precinct_no),
                   ("scanner", User.username), ("station", Station.name), ("sync_status", GsheetQueue.status)])
        rows = []
        for s, v, u, st, g in q.order_by(Scan.scanned_at.desc()):
            d, t = ph(s.scanned_at)
            rows.append([f"TX-{s.id}", s.event_id, v.voter_id, v.full_name, v.precinct_no, v.barangay, v.municipality, d, t,
                         u.username, st.name if st else "-", "SUCCESS", g.status if g else "-"])
        return respond("Scanning History", ["Transaction", "Event", "Voter ID", "Full Name", "Precinct", "Barangay", "Municipality",
                       "Date", "Time", "Scanner", "Station", "Status", "Sheets sync"], rows,
                       ["event_id", "date_from", "date_to", "barangay", "municipality", "precinct_no", "scanner", "station", "sync_status"], "scanning_history")

    @app.get("/admin/duplicates")
    @role_required("ADMIN")
    def duplicates():
        q = (db.session.query(DupAttempt, Voter, User, Station, Event).join(Voter, DupAttempt.voter_pk == Voter.id)
             .join(User, DupAttempt.scanner_id == User.id).outerjoin(Station, DupAttempt.station_id == Station.id)
             .join(Event, DupAttempt.event_id == Event.id))
        q = eq(q, [("barangay", Voter.barangay), ("scanner", User.username), ("station", Station.name)])
        rows = []
        for d_, v, u, st, e in q.order_by(DupAttempt.attempted_at.desc()):
            d, t = ph(d_.attempted_at)
            rows.append([d_.id, e.name, v.voter_id, v.full_name, d, t, u.username, st.name if st else "-"])
        return respond("Duplicate Scan Attempts", ["ID", "Event", "Voter ID", "Full Name", "Date", "Time", "Scanner", "Station"],
                       rows, ["barangay", "scanner", "station"], "duplicate_attempts")

    @app.get("/admin/unscanned")
    @role_required("ADMIN")
    def unscanned():
        ev = Event.query.filter_by(active=True).first()
        if not ev: flash("No active event.", "danger"); return A()
        q = Voter.query.filter(~Voter.id.in_(db.session.query(Scan.voter_pk).filter(Scan.event_id == ev.id)))
        q = eq(q, [("barangay", Voter.barangay), ("municipality", Voter.municipality), ("precinct_no", Voter.precinct_no)])
        rows = [[v.voter_id, v.full_name, v.precinct_no, v.barangay, v.municipality] for v in q.order_by(Voter.id)]
        return respond(f"Not Yet Scanned - {ev.name}", ["Voter ID", "Full Name", "Precinct", "Barangay", "Municipality"],
                       rows, ["barangay", "municipality", "precinct_no"], "not_scanned")

    @app.get("/admin/audit")
    @role_required("ADMIN")
    def audit():
        q = Audit.query
        if request.args.get("action"): q = q.filter(Audit.action == request.args["action"])
        if request.args.get("username"): q = q.filter(Audit.username == request.args["username"])
        rows = []
        for a in q.order_by(Audit.id.desc()).limit(2000):
            d, t = ph(a.created_at); rows.append([a.id, f"{d} {t}", a.username or "-", a.action, a.description or "", a.ip or ""])
        return respond("Audit Logs (read-only)", ["ID", "When", "User", "Action", "Description", "IP"], rows, ["action", "username"], "audit_logs")
