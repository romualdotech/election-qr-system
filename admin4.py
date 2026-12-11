import io, os, re, csv, time, secrets, zipfile, threading
from urllib.parse import urlencode
from flask import render_template, request, jsonify, send_file, Response, stream_with_context
from flask_login import current_user
from sqlalchemy import func, or_, select
from extensions import db
from models import *
from admin3 import safe

JOBS, TTL, PDF_CHUNK, BATCH = {}, 3600, 400, 200
PER = [25, 50, 100, 250, 500, 1000]
esc = lambda x: x.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
clean = lambda x: (re.sub(r"[^\w\- ]", "_", x or "").strip() or "UNKNOWN")[:60]

def vfilter(a):
    """One server-side filter used by masterlist, counts, exports and background jobs."""
    q = select(Voter); like = lambda col, v: col.ilike(f"%{esc(v)}%", escape="\\")
    s = (a.get("q") or "").strip()
    if s: q = q.where(or_(*(like(c, s) for c in (Voter.voter_id, Voter.full_name, Voter.unique_key, Voter.qr_identifier, Voter.precinct_no))))
    for k, col in (("name", Voter.full_name), ("unique_key", Voter.unique_key), ("qr_id", Voter.qr_identifier)):
        if (a.get(k) or "").strip(): q = q.where(like(col, a[k].strip()))
    for k, col in (("municipality", Voter.municipality), ("barangay", Voter.barangay), ("precinct_no", Voter.precinct_no)):
        if (a.get(k) or "").strip(): q = q.where(col == a[k].strip())
    return q

def count(q): return db.session.scalar(select(func.count()).select_from(q.subquery()))

def layout(a):
    return dict(rows=int(a.get("rows") or 0), cols=int(a.get("cols") or 0), land=a.get("orient") == "landscape",
                margin=float(a.get("margin") or 10), gap=float(a.get("gap") or 5), guides=bool(a.get("guides")),
                cwm=float(a.get("cw") or 0) or None, chm=float(a.get("ch") or 0) or None, paper=a.get("paper") or "a4")

def make_pdf(sheet_pdf, vs, lay, style):
    return sheet_pdf(vs, lay["rows"], lay["cols"], lay["land"], lay["margin"], lay["gap"], lay["guides"], lay["cwm"], lay["chm"], lay["paper"], style)

def register(app, role_required, log):
    from app import card, png, sheet_pdf, style_args
    JD = os.path.join(app.instance_path, "jobs")

    def sweep():  # delete expired or already-downloaded temporary files
        for k, j in list(JOBS.items()):
            if time.time() - j["created"] > TTL or j.get("downloaded"):
                if j.get("path") and os.path.exists(j["path"]):
                    try: os.remove(j["path"])
                    except OSError: continue
                JOBS.pop(k, None)

    @app.get("/admin/barangays.json")
    @role_required("ADMIN")
    def barangays():
        q = select(Voter.barangay).distinct().order_by(Voter.barangay)
        if request.args.get("municipality"): q = q.where(Voter.municipality == request.args["municipality"])
        return jsonify([b for (b,) in db.session.execute(q) if b])

    @app.get("/admin/voters")
    @role_required("ADMIN")
    def voters():
        a = request.args; q = vfilter(a); matched = count(q); total = db.session.scalar(select(func.count(Voter.id)))
        cap = int(os.getenv("VOTER_ALL_CAP", "10000")); pp = a.get("per_page", "50")
        per = cap if pp == "all" else (int(pp) if pp.isdigit() and int(pp) in PER else 50)
        pages = max(1, -(-matched // per)); pg = a.get("page", "1")
        page = min(max(int(pg) if pg.isdigit() else 1, 1), pages)
        rows = db.session.scalars(q.order_by(Voter.id).limit(per).offset((page - 1) * per)).all()
        munis = [m for (m,) in db.session.execute(select(Voter.municipality).distinct().order_by(Voter.municipality)) if m]
        bq = select(Voter.barangay).distinct().order_by(Voter.barangay)
        if a.get("municipality"): bq = bq.where(Voter.municipality == a["municipality"])
        return render_template("voters.html", rows=rows, total=total, matched=matched, page=page, pages=pages, per="all" if pp == "all" else per,
            capped=pp == "all" and matched > cap, cap=cap, munis=munis, brgys=[b for (b,) in db.session.execute(bq) if b], PER=PER,
            qs=urlencode({k: v for k, v in a.items() if k != "page" and v}), window=range(max(1, page - 2), min(pages, page + 2) + 1))

    @app.get("/admin/voters/count")
    @role_required("ADMIN")
    def voters_count(): return jsonify(matched=count(vfilter(request.args)))

    @app.get("/admin/voters.csv")
    @role_required("ADMIN")
    def voters_csv():
        q = vfilter(request.args).order_by(Voter.id).execution_options(yield_per=1000)
        log("VOTER_EXPORT", "filtered CSV"); db.session.commit()
        def gen():
            b = io.StringIO(); w = csv.writer(b); w.writerow(["voter_id", "full_name", "precinct_no", "barangay", "municipality", "unique_key"])
            yield "\ufeff" + b.getvalue()
            for v in db.session.scalars(q):
                b = io.StringIO(); csv.writer(b).writerow([safe(x) for x in (v.voter_id, v.full_name, v.precinct_no, v.barangay, v.municipality, v.unique_key)])
                yield b.getvalue()
        return Response(stream_with_context(gen()), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=masterlist_filtered.csv"})

    @app.get("/admin/qr-generator")
    @role_required("ADMIN")
    def qr_gen():
        munis = [m for (m,) in db.session.execute(select(Voter.municipality).distinct().order_by(Voter.municipality)) if m]
        return render_template("qr_generator.html", munis=munis, total=db.session.scalar(select(func.count(Voter.id))))

    @app.get("/admin/qr-preview.png")
    @role_required("ADMIN")
    def qr_preview():
        try: st = style_args(request.args)
        except ValueError as e: return str(e), 400
        v = db.session.scalars(vfilter(request.args).order_by(Voter.id).limit(1)).first()
        if not v: return "No voters match.", 404
        return send_file(png(card(v, 600, **st)), mimetype="image/png")

    @app.get("/admin/print-preview.pdf")
    @role_required("ADMIN")
    def print_preview():   # first N matching cards at the real paper size
        try:
            st = style_args(request.args); lay = layout(request.args); n = min(max(int(request.args.get("n") or 24), 1), 200)
            vs = db.session.scalars(vfilter(request.args).order_by(Voter.municipality, Voter.barangay, Voter.id).limit(n)).all()
            if not vs: return "No voters match.", 404
            buf, pages = make_pdf(sheet_pdf, vs, lay, st)
        except ValueError as e: return str(e), 400
        return send_file(buf, mimetype="application/pdf", download_name="preview.pdf")

    # ---------- background bulk jobs ----------
    @app.post("/admin/jobs")
    @role_required("ADMIN")
    def job_start():
        sweep(); f = request.form; kind = "pdf" if f.get("kind") == "pdf" else "zip"
        try:
            st = style_args(f); lay = layout(f); lim = int(f.get("limit") or 0)
            ids = [int(x) for x in (f.get("ids") or "").split(",") if x.strip().isdigit()]
            if kind == "pdf": make_pdf(sheet_pdf, [], lay, st)       # validate layout up front
        except ValueError as e: return jsonify(error=str(e)), 400
        if sum(1 for j in JOBS.values() if j["user"] == current_user.id and j["status"] == "running") >= 2:
            return jsonify(error="Two jobs are already running. Wait for one to finish."), 429
        jid = secrets.token_hex(16)
        JOBS[jid] = dict(user=current_user.id, status="running", total=0, done=0, batch=0, batches=0, created=time.time(), path=None, error=None)
        threading.Thread(target=run_job, args=(jid, f.to_dict(), ids, lim, kind, st, lay), daemon=True).start()
        log("BULK_" + kind.upper(), f"job {jid[:8]} limit={lim} selected={len(ids)}"); db.session.commit()
        return jsonify(id=jid)

    def run_job(jid, flt, ids_sel, lim, kind, st, lay):
        j = JOBS[jid]
        with app.app_context():
            path = os.path.join(JD, jid + ".zip"); tmp = os.path.join(JD, jid + ".csv")
            try:
                os.makedirs(JD, exist_ok=True); q = vfilter(flt)
                if ids_sel: q = q.where(Voter.id.in_(ids_sel))
                ids = [i for (i,) in db.session.execute(q.with_only_columns(Voter.id).order_by(Voter.municipality, Voter.barangay, Voter.id))]
                if lim > 0: ids = ids[:lim]
                chunks = [ids[i:i + BATCH] for i in range(0, len(ids), BATCH)]; j.update(total=len(ids), batches=len(chunks))
                grp, gkey, part = [], None, {}
                with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z, open(tmp, "w", newline="", encoding="utf-8-sig") as cf:
                    w = csv.writer(cf); w.writerow(["voter_id", "full_name", "precinct_no", "barangay", "municipality"])
                    def flush():
                        nonlocal grp
                        if not grp: return
                        k = (clean(grp[0].municipality), clean(grp[0].barangay)); part[k] = part.get(k, 0) + 1
                        buf, _ = make_pdf(sheet_pdf, grp, lay, st)
                        z.writestr(f"{k[0]}/{k[1]}/cards_part{part[k]:02d}.pdf", buf.getvalue()); grp = []
                    for n, ch in enumerate(chunks, 1):
                        j["batch"] = n
                        m = {v.id: v for v in db.session.scalars(select(Voter).where(Voter.id.in_(ch)))}
                        for i in ch:
                            v = m[i]
                            if kind == "zip":
                                z.writestr(f"{clean(v.municipality)}/{clean(v.barangay)}/{clean(v.voter_id)}.png", png(card(v, 900, **st)).getvalue())
                            else:
                                key = (v.municipality, v.barangay)
                                if grp and (key != gkey or len(grp) >= PDF_CHUNK): flush()
                                gkey = key; grp.append(v)
                            w.writerow([safe(x) for x in (v.voter_id, v.full_name, v.precinct_no, v.barangay, v.municipality)]); j["done"] += 1
                        db.session.expunge_all()
                    if kind == "pdf": flush()
                    cf.flush(); z.write(tmp, "generation_summary.csv")
                j.update(status="done", path=path)
            except Exception as e:
                j.update(status="error", error=str(e)[:200])
                if os.path.exists(path): os.remove(path)
            finally:
                if os.path.exists(tmp): os.remove(tmp)

    def mine(jid):
        j = JOBS.get(jid)
        return j if j and j["user"] == current_user.id else None

    @app.get("/admin/jobs/<jid>")
    @role_required("ADMIN")
    def job_status(jid):
        j = mine(jid)
        if not j: return jsonify(error="Job not found or expired."), 404
        return jsonify(status=j["status"], total=j["total"], done=j["done"], batch=j["batch"], batches=j["batches"], error=j["error"],
                       percent=round(j["done"] * 100 / j["total"], 1) if j["total"] else (100 if j["status"] == "done" else 0))

    @app.get("/admin/jobs/<jid>/download")
    @role_required("ADMIN")
    def job_download(jid):
        j = mine(jid)
        if not j or j["status"] != "done" or not os.path.exists(j["path"]): return "Not found or expired.", 404
        j["downloaded"] = True; log("BULK_DOWNLOAD", jid[:8]); db.session.commit()
        return send_file(j["path"], as_attachment=True, download_name="election_qr_cards.zip")
