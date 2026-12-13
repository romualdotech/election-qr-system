import io, re, csv, secrets
from collections import Counter
from datetime import datetime, timezone, date, time as dtime, timedelta
from xml.sax.saxutils import escape as xesc
import pandas as pd
from flask import render_template, request, redirect, url_for, flash, send_file, Response, jsonify
from flask_login import current_user
from sqlalchemy import func, select
from extensions import db
from models import *
import sheets
from admin3 import safe

TZ = sheets.TZ
pc = lambda a, b: round(a * 100 / b, 2) if b else 0.0
loc = lambda dt: (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(TZ)
r3 = lambda q: {(m or "-", b or "-"): n for m, b, n in db.session.execute(q)}

def ctx(a):
    ev = db.session.get(Event, int(a["event_id"])) if (a.get("event_id") or "").isdigit() else None
    ev = ev or Event.query.filter_by(active=True).first() or Event.query.order_by(Event.id.desc()).first()
    try: day = date.fromisoformat(a.get("date") or "")
    except ValueError: day = datetime.now(TZ).date()
    g = lambda k: (a.get(k) or "").strip()
    return dict(ev=ev, day=day, start=datetime.combine(day, dtime.min, TZ).astimezone(timezone.utc),
                end=datetime.combine(day + timedelta(days=1), dtime.min, TZ).astimezone(timezone.utc),
                municipality=g("municipality"), barangay=g("barangay"), precinct_no=g("precinct_no"), station=g("station"), scanner=g("scanner"))

def conds(c, active=True):
    w = [Voter.registration_status == "ACTIVE"] if active else []
    for k, col in (("municipality", Voter.municipality), ("barangay", Voter.barangay), ("precinct_no", Voter.precinct_no)):
        if c[k]: w.append(col == c[k])
    return w

def _act(q, c):
    if c["station"]: q = q.where(Station.name == c["station"])
    if c["scanner"]: q = q.where(User.username == c["scanner"])
    return q

def scans(c, *cols, day=False, act=False, active=True):
    q = (select(*cols).select_from(Scan).join(Voter, Scan.voter_pk == Voter.id).outerjoin(Station, Scan.station_id == Station.id)
         .join(User, Scan.scanner_id == User.id).where(Scan.event_id == c["ev"].id, Scan.scanned_at < c["end"], *conds(c, active)))
    if day: q = q.where(Scan.scanned_at >= c["start"])
    return _act(q, c) if act else q

def dups(c, *cols):
    q = (select(*cols).select_from(DupAttempt).join(Voter, DupAttempt.voter_pk == Voter.id).outerjoin(Station, DupAttempt.station_id == Station.id)
         .join(User, DupAttempt.scanner_id == User.id).where(DupAttempt.event_id == c["ev"].id, DupAttempt.attempted_at >= c["start"],
                                                           DupAttempt.attempted_at < c["end"], *conds(c)))
    return _act(q, c)

def consolidate(a):
    c = ctx(a)
    if not c["ev"]: return None
    keys3 = (Voter.municipality, Voter.barangay)
    reg = r3(select(*keys3, func.count(Voter.id)).where(*conds(c)).group_by(*keys3))
    sc = r3(scans(c, *keys3, func.count(Scan.id)).group_by(*keys3))
    sd = r3(scans(c, *keys3, func.count(Scan.id), day=True, act=True).group_by(*keys3))
    dp = r3(dups(c, *keys3, func.count(DupAttempt.id)).group_by(*keys3))
    brg, mun = [], {}
    for k in sorted(set(reg) | set(sc) | set(sd) | set(dp)):
        R, S = reg.get(k, 0), sc.get(k, 0); U = max(R - S, 0)
        brg.append(dict(m=k[0], b=k[1], reg=R, sc=S, day=sd.get(k, 0), un=U, dup=dp.get(k, 0), pct=pc(S, R), upct=pc(U, R)))
    for r in brg:
        m = mun.setdefault(r["m"], dict(m=r["m"], reg=0, sc=0, day=0, un=0, dup=0, kids=[]))
        for f in ("reg", "sc", "day", "un", "dup"): m[f] += r[f]
        m["kids"].append(r)
    muns = sorted(mun.values(), key=lambda x: x["m"])
    for m in muns: m["pct"], m["upct"] = pc(m["sc"], m["reg"]), pc(m["un"], m["reg"])
    R = sum(m["reg"] for m in muns); S = sum(m["sc"] for m in muns); U = max(R - S, 0)
    tx = db.session.scalar(select(func.count()).select_from(scans(c, Scan.id, active=False).subquery()))
    over = dict(reg=R, sc=S, un=U, dup=sum(m["dup"] for m in muns), tx=tx, day=sum(m["day"] for m in muns), pct=pc(S, R), upct=pc(U, R))
    hours = [0] * 24
    for (t,) in db.session.execute(scans(c, Scan.scanned_at, day=True, act=True).execution_options(yield_per=5000)): hours[loc(t).hour] += 1
    days = Counter(loc(t).date() for (t,) in db.session.execute(scans(c, Scan.scanned_at, act=True).execution_options(yield_per=5000)))
    st = {n: k for n, k in db.session.execute(scans(c, func.coalesce(Station.name, "-"), func.count(Scan.id), day=True, act=True).group_by(Station.name))}
    sdup = {n: k for n, k in db.session.execute(dups(c, func.coalesce(Station.name, "-"), func.count(DupAttempt.id)).group_by(Station.name))}
    scn = {u: [fn, k, 0] for u, fn, k in db.session.execute(scans(c, User.username, User.full_name, func.count(Scan.id), day=True, act=True).group_by(User.username, User.full_name))}
    for u, k in db.session.execute(dups(c, User.username, func.count(DupAttempt.id)).group_by(User.username)): scn.setdefault(u, ["", 0, 0])[2] = k
    return dict(c=c, brg=brg, mun=muns, over=over, hours=hours, daily=[(d.isoformat(), n) for d, n in sorted(days.items())],
                stations=[(n, st.get(n, 0), sdup.get(n, 0)) for n in sorted(set(st) | set(sdup))],
                scanners=[(u, v[0], v[1], v[2]) for u, v in sorted(scn.items())],
                top_un=sorted([r for r in brg if r["un"]], key=lambda r: -r["un"])[:15])

def coverage(c): return ", ".join(x for x in (c["municipality"] or "All municipalities", c["barangay"], ("Precinct " + c["precinct_no"]) if c["precinct_no"] else "") if x)
def filt_text(c):
    f = [f"Event: {c['ev'].name}", f"Date: {c['day']:%Y-%m-%d}"] + [f"{l}: {c[k]}" for l, k in (("Municipality", "municipality"), ("Barangay", "barangay"), ("Precinct", "precinct_no"), ("Station", "station"), ("Scanner", "scanner")) if c[k]]
    return "; ".join(f)

def meta(d, org, ref, gen):
    c = d["c"]
    return [("Organization", org), ("Election event", c["ev"].name), ("Reporting date", f"{c['day']:%B %d, %Y}"), ("Municipality coverage", coverage(c)),
            ("Generated", gen), ("Prepared by", current_user.full_name), ("Reference no.", ref), ("Filters", filt_text(c))]

def summary_rows(o):
    return [("Total registered (eligible) voters", o["reg"]), ("Total successfully scanned (to end of date)", o["sc"]), ("Scanned on the reporting date", o["day"]),
            ("Total not yet scanned", o["un"]), ("Total duplicate attempts (on date)", o["dup"]), ("Successful scanning transactions", o["tx"]),
            ("Overall scanning percentage", f"{o['pct']}%"), ("Overall unscanned percentage", f"{o['upct']}%")]

HB = ["Municipality", "Barangay", "Registered", "Scanned", "Scanned on date", "Not yet scanned", "Duplicate attempts", "Scanning %", "Unscanned %"]
brow = lambda r: [r["m"], r["b"], r["reg"], r["sc"], r["day"], r["un"], r["dup"], r["pct"], r["upct"]]
mrow = lambda m: [m["m"], m["reg"], m["sc"], m["day"], m["un"], m["dup"], m["pct"], m["upct"]]
HM = [HB[0]] + HB[2:]

def csv_bytes(d, org, ref, gen):
    b = io.StringIO(); w = csv.writer(b)
    def sec(t, h, rows): w.writerow([t]); w.writerow(h); w.writerows([[safe(x) for x in r] for r in rows]); w.writerow([])
    sec("DAILY CONSOLIDATION REPORT", ["Field", "Value"], meta(d, org, ref, gen)); sec("Executive summary", ["Measure", "Value"], summary_rows(d["over"]))
    sec("Municipality summary", HM, [mrow(m) for m in d["mun"]]); sec("Barangay summary", HB, [brow(r) for r in d["brg"]])
    sec("Hourly scanning (reporting date)", ["Hour", "Scans"], [(f"{h:02d}:00", n) for h, n in enumerate(d["hours"])]); sec("Daily scanning", ["Date", "Scans"], d["daily"])
    sec("Station activity", ["Station", "Scans (date)", "Duplicate attempts (date)"], d["stations"]); sec("Scanner activity", ["Username", "Name", "Scans (date)", "Duplicate attempts (date)"], d["scanners"])
    return ("\ufeff" + b.getvalue()).encode("utf-8")

def xlsx_bytes(d, org, ref, gen):
    c = d["c"]; b = io.BytesIO(); S = lambda rows: [[safe(x) for x in r] for r in rows]
    unsc = db.session.execute(select(Voter.voter_id, Voter.full_name, Voter.precinct_no, Voter.barangay, Voter.municipality).where(
        *conds(c), ~Voter.id.in_(select(Scan.voter_pk).where(Scan.event_id == c["ev"].id, Scan.scanned_at < c["end"]))).order_by(Voter.municipality, Voter.barangay, Voter.id).limit(50000)).all()
    sheets_ = {"Summary": (["Field", "Value"], meta(d, org, ref, gen) + [("", "")] + summary_rows(d["over"])), "Municipality": (HM, [mrow(m) for m in d["mun"]]), "Barangay": (HB, [brow(r) for r in d["brg"]]),
        "Hourly": (["Hour", "Scans"], [(f"{h:02d}:00", n) for h, n in enumerate(d["hours"])]), "Daily": (["Date", "Scans"], d["daily"]),
        "Stations": (["Station", "Scans (date)", "Duplicate attempts"], d["stations"]), "Scanners": (["Username", "Name", "Scans (date)", "Duplicate attempts"], d["scanners"]),
        "Unscanned (max 50,000)": (["Voter ID", "Full name", "Precinct", "Barangay", "Municipality"], [tuple(r) for r in unsc])}
    with pd.ExcelWriter(b, engine="openpyxl") as w:
        for name, (h, rows) in sheets_.items():
            pd.DataFrame(S(rows), columns=h).to_excel(w, sheet_name=name[:31], index=False); ws = w.sheets[name[:31]]
            for col in ws.columns: ws.column_dimensions[col[0].column_letter].width = min(60, max(len(str(x.value or "")) for x in col) + 2)
    b.seek(0); return b

def pdf_bytes(d, org, ref, gen, paper, PAPERS):
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rc
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
    W, H = PAPERS[paper]; W, H = max(W, H), min(W, H); AW = W - 24 * mm; c = d["c"]; o = d["over"]
    class NC(rc.Canvas):
        def __init__(s, *a, **k): super().__init__(*a, **k); s._p = []
        def showPage(s): s._p.append(dict(s.__dict__)); s._startPage()
        def save(s):
            n = len(s._p)
            for st in s._p:
                s.__dict__.update(st); s.setFont("Helvetica", 7.5); s.setFillGray(.4)
                s.drawString(12 * mm, 8 * mm, f"{ref} - generated {gen}"); s.drawRightString(W - 12 * mm, 8 * mm, f"Page {s._pageNumber} of {n}"); rc.Canvas.showPage(s)
            rc.Canvas.save(s)
    ss = getSampleStyleSheet(); sm = ParagraphStyle("sm", parent=ss["BodyText"], fontSize=8, leading=10)
    cl = ParagraphStyle("cl", parent=sm, fontSize=7.5, leading=9); ch = ParagraphStyle("ch", parent=cl, textColor=colors.white, fontName="Helvetica-Bold")
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontSize=15, leading=18, spaceAfter=0); h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=10.5, spaceBefore=9, spaceAfter=4)
    P = lambda t, s=cl: Paragraph(xesc(str(t)), s)
    def T(heads, rows, fr, left=(0,)):
        data = [[P(h, ch) for h in heads]] + [[P(x) if i in left else str(x) for i, x in enumerate(r)] for r in rows]
        t = Table(data, colWidths=[AW * f for f in fr], repeatRows=1)
        st = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1c1f23")), ("GRID", (0, 0), (-1, -1), .25, colors.HexColor("#c9c5bb")), ("FONTSIZE", (0, 0), (-1, -1), 7.5),
              ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f4f0")]), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
        st += [("ALIGN", (i, 1), (i, -1), "RIGHT") for i in range(len(heads)) if i not in left]; t.setStyle(TableStyle(st)); return t
    S = [P(org, sm), Paragraph("ELECTION QR CODE SCANNING", h1), Paragraph("DAILY CONSOLIDATION REPORT", h1), Spacer(1, 5)]
    m = meta(d, org, ref, gen)[1:]; S.append(T(["Field", "Value", "Field", "Value"], [(m[i][0], m[i][1], m[i + 4][0], m[i + 4][1]) for i in range(0, 3)] + [(m[3][0], m[3][1], m[7][0], m[7][1])] if False else
              [(m[i][0], m[i][1], m[i + 1][0], m[i + 1][1]) for i in range(0, len(m) - 1, 2)], [.14, .36, .14, .36], left=(0, 1, 2, 3)))
    S += [Paragraph("Executive summary", h2), T(["Measure", "Value"], summary_rows(o), [.6, .4], left=(0,))]
    S += [Paragraph("Municipality summary", h2), T(HM, [mrow(x) for x in d["mun"]] + [["TOTAL", o["reg"], o["sc"], o["day"], o["un"], o["dup"], o["pct"], o["upct"]]], [.24, .11, .11, .11, .11, .11, .105, .105])]
    S += [Paragraph("Barangay summary", h2), T(HB, [brow(r) for r in d["brg"]], [.15, .19, .09, .09, .09, .10, .09, .10, .10], left=(0, 1))]
    S += [Paragraph("Detailed statistics", h2), Paragraph("Daily scanning totals", sm), T(["Date", "Successful scans"], d["daily"] or [("-", 0)], [.5, .5], left=(0,)), Spacer(1, 4), Paragraph("Hourly scanning totals (reporting date, Asia/Manila)", sm)]
    hr = [[f"{h:02d}:00", d["hours"][h]] + [f"{h + k:02d}:00" if False else "" for k in ()] for h in range(24)]
    S.append(T(["Hour", "Scans"] * 4, [sum(([f"{h + 6 * k:02d}:00", d["hours"][h + 6 * k]] for k in range(4)), []) for h in range(6)], [.125] * 8, left=()))
    S += [Spacer(1, 4), Paragraph("Station activity", sm), T(["Station", "Scans (date)", "Duplicate attempts (date)"], d["stations"] or [("-", 0, 0)], [.5, .25, .25]),
          Spacer(1, 4), Paragraph("Scanner activity", sm), T(["Username", "Name", "Scans (date)", "Duplicate attempts (date)"], d["scanners"] or [("-", "", 0, 0)], [.2, .4, .2, .2], left=(0, 1))]
    S += [Spacer(1, 4), Paragraph(f"Remaining unscanned records: {o['un']:,} of {o['reg']:,} eligible voters. Barangays with the most unscanned voters:", sm),
          T(["Municipality", "Barangay", "Not yet scanned", "Unscanned %"], [(r["m"], r["b"], r["un"], r["upct"]) for r in d["top_un"]] or [("-", "-", 0, 0)], [.3, .3, .2, .2], left=(0, 1))]
    sg = Table([["", "", ""], ["Prepared By", "Checked By", "Approved By"], ["Name / Signature / Date"] * 3], colWidths=[AW / 3] * 3, rowHeights=[16 * mm, 6 * mm, 6 * mm])
    sg.setStyle(TableStyle([("LINEABOVE", (0, 1), (-1, 1), .6, colors.black), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("FONTSIZE", (0, 0), (-1, -1), 8), ("TEXTCOLOR", (0, 2), (-1, 2), colors.grey)]))
    S += [Spacer(1, 10), KeepTogether([sg])]
    b = io.BytesIO(); SimpleDocTemplate(b, pagesize=(W, H), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=15 * mm, title="Daily Consolidation Report " + ref, author=current_user.full_name).build(S, canvasmaker=NC)
    b.seek(0); return b

def register(app, role_required, log):
    from app import PAPERS
    org_name = lambda: sheets.get("org_name") or "Election Office"

    def lists():
        return dict(events=Event.query.order_by(Event.id.desc()).all(), stations=Station.query.order_by(Station.name).all(),
                    scanners=[u for (u,) in db.session.execute(select(User.username).where(User.role == "SCANNER").order_by(User.username))],
                    munis=[m for (m,) in db.session.execute(select(Voter.municipality).distinct().order_by(Voter.municipality)) if m])

    @app.get("/admin/consolidation")
    @role_required("ADMIN")
    def consol():
        d = consolidate(request.args)
        if d is None: flash("Create an election event first.", "warning"); return redirect(url_for("manage"))
        c = d["c"]; bq = select(Voter.barangay).distinct().order_by(Voter.barangay)
        if c["municipality"]: bq = bq.where(Voter.municipality == c["municipality"])
        return render_template("consolidation.html", d=d, c=c, org=org_name(), brgys=[b for (b,) in db.session.execute(bq) if b], **lists(),
                               qs="&".join(f"{k}={v}" for k, v in request.args.items() if v and k != "fmt"))

    @app.get("/admin/consolidation.json")
    @role_required("ADMIN")
    def consol_json():
        d = consolidate(request.args)
        if d is None: return jsonify(error="No event"), 404
        return jsonify(overall=d["over"], municipalities=[{k: v for k, v in m.items() if k != "kids"} for m in d["mun"]], barangays=d["brg"], hours=d["hours"], daily=d["daily"])

    @app.post("/admin/consolidation/org")
    @role_required("ADMIN")
    def consol_org():
        n = (request.form.get("org") or "").strip()[:120]
        if n: sheets.put("org_name", n); log("REPORT_ORG", n); db.session.commit(); flash("Office name saved.", "success")
        return redirect(request.referrer or url_for("consol"))

    @app.get("/admin/consolidation/report.<fmt>")
    @role_required("ADMIN")
    def consol_report(fmt):
        if fmt not in ("pdf", "xlsx", "csv", "html"): return "Unknown format.", 404
        d = consolidate(request.args)
        if d is None: return "No event.", 404
        c = d["c"]; gen = datetime.now(TZ).strftime("%Y-%m-%d %I:%M:%S %p"); ref = f"DCR-{c['day']:%Y%m%d}-{secrets.token_hex(3).upper()}"
        paper = request.args.get("paper", "a4"); paper = paper if paper in PAPERS else "a4"
        log("REPORT_GENERATE", f"{ref} {fmt} {filt_text(c)}"); db.session.commit()
        if fmt == "pdf": return send_file(pdf_bytes(d, org_name(), ref, gen, paper, PAPERS), mimetype="application/pdf", download_name=f"{ref}.pdf")
        if fmt == "xlsx": return send_file(xlsx_bytes(d, org_name(), ref, gen), as_attachment=True, download_name=f"{ref}.xlsx")
        if fmt == "csv": return Response(csv_bytes(d, org_name(), ref, gen), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={ref}.csv"})
        return render_template("consolidation_report.html", d=d, c=c, meta=meta(d, org_name(), ref, gen), summ=summary_rows(d["over"]), ref=ref, HB=HB, HM=HM, brow=brow, mrow=mrow)
