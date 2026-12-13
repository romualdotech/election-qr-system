import os, io, re, secrets, time
from datetime import datetime, timezone, timedelta, date
from functools import wraps
from zoneinfo import ZoneInfo
import click, pandas as pd, qrcode
from flask import Flask, request, jsonify, render_template, redirect, url_for, send_file, flash, abort
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy.exc import IntegrityError
from PIL import Image, ImageDraw, ImageFont
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4, landscape as ls
from reportlab.lib.units import mm, inch
from reportlab.lib.utils import ImageReader
from extensions import db, login, csrf, migrate
from models import *

PAPERS = {"a4": A4, "letter": (8.5 * inch, 11 * inch), "legal": (8.5 * inch, 13 * inch)}
HEX = re.compile(r"#[0-9a-fA-F]{6}")

def lum(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in c]
    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]

def style_args(a):
    """QR colours/border from request args; rejects combinations that scan badly."""
    fg, bg, bc = (a.get(k) or d for k, d in (("fg", "#000000"), ("bg", "#ffffff"), ("bc", "#000000")))
    if not all(HEX.fullmatch(x) for x in (fg, bg, bc)): raise ValueError("Colors must be in #RRGGBB format.")
    if lum(fg) >= lum(bg) or (lum(bg) + .05) / (lum(fg) + .05) < 4.5:
        raise ValueError("QR needs dark modules on a light background (contrast at least 4.5:1).")
    try: bt = float(a.get("bt") or 2)
    except ValueError: raise ValueError("Border thickness must be a number.")
    if not .5 <= bt <= 6: raise ValueError("Border thickness must be between 0.5 and 6 (% of card width).")
    try: qs = float(a.get("qs") or 80); lf = float(a.get("lf") or 100)
    except ValueError: raise ValueError("QR size and label size must be numbers.")
    if not 55 <= qs <= 90: raise ValueError("QR size must be 55-90 % of the card width.")
    if not 70 <= lf <= 120: raise ValueError("Label size must be 70-120 %.")
    return dict(fg=fg, bg=bg, bc=bc, bt=bt, qs=qs, lf=lf, sv=bool(a.get("sv")), sp=bool(a.get("sp")))

TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Manila"))
COLS = ["id", "name", "precinct_no", "barangay", "municipality"]
FAILS = {}  # per-process login throttle (use Redis/flask-limiter for multi-worker)

def ph(dt):
    if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
    l = dt.astimezone(TZ); return l.strftime("%Y-%m-%d"), l.strftime("%I:%M:%S %p")

def log(action, desc=""):
    u = current_user if current_user.is_authenticated else None
    db.session.add(Audit(user_id=u.id if u else None, username=u.username if u else None,
                         action=action, description=desc, ip=request.remote_addr))

def role_required(role):
    def deco(f):
        @wraps(f)
        @login_required
        def w(*a, **k):
            if current_user.role != role: abort(403)
            return f(*a, **k)
        return w
    return deco

def new_qr(): return "VTR-" + secrets.token_urlsafe(24)
def new_key(used):
    while True:
        k = str(secrets.randbelow(10**10)).zfill(10)
        if k not in used and not Voter.query.filter_by(unique_key=k).first():
            used.add(k); return k

def font(sz):
    for p in ("DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arialbd.ttf"):
        try: return ImageFont.truetype(p, sz)
        except OSError: pass
    return ImageFont.load_default()

def fit_name(d, name, maxw, fs):
    """Fit the name on one line, else two lines, shrinking the font if needed (card size never changes)."""
    for sz in range(int(fs), 13, -2):
        f = font(sz)
        if d.textlength(name, font=f) <= maxw: return [name], f, sz
        if sz <= fs * .85:
            parts = name.split(" ")
            best = min(((max(d.textlength(a, font=f), d.textlength(b, font=f)), a, b) for a, b in
                        ((" ".join(parts[:i]), " ".join(parts[i:])) for i in range(1, len(parts)))), default=None)
            if best and best[0] <= maxw: return [best[1], best[2]], f, sz
    return [name], font(13), 13

def card(v, W=900, H=None, fg="#000000", bg="#ffffff", bc="#000000", bt=2.0, qs=80, lf=100, sv=False, sp=False):
    H = H or W * 4 // 3; U = min(W, H * .75); ex = int(bool(sv)) + int(bool(sp))
    im = Image.new("RGB", (W, H), bg); d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W - 1, H - 1], outline=bc, width=max(2, int(W * bt / 100)))
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    q.add_data(v.qr_identifier); q.make(fit=True)
    S = int(min(W * qs / 100, H * (.6 - .04 * ex)))              # fixed QR block for every card
    q.box_size = max(1, S // (q.modules_count + 8))               # whole pixels per module: crisp, uniform modules
    qi = q.make_image(fill_color=fg, back_color=bg).convert("RGB"); top = int(H * .05)
    im.paste(qi, ((W - qi.width) // 2, top + (S - qi.height) // 2))
    ty = top + S + int(H * .025); fs = U * .06 * lf / 100
    lines, f, sz = fit_name(d, v.full_name.upper(), W * .9, fs)
    for i, ln in enumerate(lines): d.text((W // 2, ty + i * int(sz * 1.15)), ln, font=f, fill="#000000", anchor="mt")
    ly = int(H * (.80 - .02 * ex)); d.rectangle([int(W * .1), ly, int(W * .9), ly + max(3, int(U * .012))], fill="#000000")
    ks = int(U * .10 * lf / 100); ky = ly + int(H * .03)
    d.text((W // 2, ky), v.unique_key, font=font(ks), fill="#000000", anchor="mt"); y = ky + int(ks * 1.25)
    for t in ([f"Voter ID: {v.voter_id}"] if sv else []) + ([f"Precinct: {v.precinct_no}"] if sp else []):
        d.text((W // 2, y), t, font=font(int(U * .04 * lf / 100)), fill="#000000", anchor="mt"); y += int(U * .05 * lf / 100)
    return im

def png(im):
    b = io.BytesIO(); im.save(b, "PNG", dpi=(300, 300)); b.seek(0); return b

def sheet_pdf(voters, rows, cols, land, margin, gap, guides, cwm=None, chm=None, paper="a4", style=None):
    if paper not in PAPERS: raise ValueError("Unknown paper size.")
    PW, PH = PAPERS[paper]
    if land: PW, PH = PH, PW
    m, g = margin * mm, gap * mm
    if margin < 3 or gap < 0 or 2 * m >= min(PW, PH): raise ValueError("Margins must be at least 3 mm (printers clip closer to the edge) and spacing cannot be negative.")
    if not rows or not cols:   # automatic: how many cards of this size fit
        if not (cwm and chm): raise ValueError("Enter rows and columns, or a card width and height.")
        cols = int((PW - 2 * m + g) // (cwm * mm + g)); rows = int((PH - 2 * m + g) // (chm * mm + g))
        if rows < 1 or cols < 1: raise ValueError("The card is larger than the printable page.")
    cw = (PW - 2 * m - (cols - 1) * g) / cols; ch = (PH - 2 * m - (rows - 1) * g) / rows
    if cw <= 0 or ch <= 0: raise ValueError("Margins/gaps leave no room for cards.")
    if cwm and chm:
        w, h = cwm * mm, chm * mm
        if w > cw + .01 or h > ch + .01:
            raise ValueError(f"Card {cwm:g}x{chm:g} mm does not fit its cell ({cw/mm:.0f}x{ch/mm:.0f} mm). Reduce card size, rows/columns or margins.")
    else:
        w, h = cw, ch                                  # card fills its grid cell: identical cards on every sheet
    qmm = min((style or {}).get("qs", 80) / 100 * w, .6 * h) / mm
    if qmm < 25:
        raise ValueError(f"QR would be {qmm:.0f} mm wide (minimum 25 mm). Use fewer rows/columns, smaller margins or a larger card.")
    px = int(w / mm / 25.4 * 300); per = rows * cols
    buf = io.BytesIO(); c = canvas.Canvas(buf, pagesize=(PW, PH))
    for i in range(0, len(voters), per):
        for j, v in enumerate(voters[i:i + per]):
            r, k = divmod(j, cols)
            top = PH - m - r * (ch + g); x = m + k * (cw + g) + (cw - w) / 2; y = top - (ch + h) / 2
            c.drawImage(ImageReader(card(v, px, int(px * h / w), **(style or {}))), x, y, w, h)
            if guides:
                c.setDash(2, 2); c.setLineWidth(.3); c.setStrokeGray(.6)
                c.rect(x - g / 2, y - g / 2, w + g, h + g)
        c.showPage()
    c.save(); buf.seek(0); return buf, -(-len(voters) // per)

def info(v, ev, s, status):
    d, t = ph(s.scanned_at)
    return dict(status=status, name=v.full_name, voter_id=v.voter_id, precinct_no=v.precinct_no,
                barangay=v.barangay, municipality=v.municipality, event=ev.name, date=d, time=t,
                scanner=s.scanner.full_name, username=s.scanner.username,
                station=s.station.name if s.station else "-")

def process_scan(code, user):
    ev = Event.query.filter_by(active=True).first()
    if not ev: return dict(status="NO_EVENT", message="No active election event.")
    code = "".join(code.split())                      # pasted identifiers often carry spaces / line breaks
    if code[:4].upper() == "VTR-": code = "VTR-" + code[4:]
    # QR ID (VTR-...) or the 10-digit unique key typed manually; the server decides, never the browser
    v = (Voter.query.filter_by(qr_identifier=code).first() if code.startswith("VTR-")
         else Voter.query.filter_by(unique_key=code).first() if code.isdigit() else None)
    if not v or v.registration_status != "ACTIVE":
        db.session.add(Audit(user_id=user.id, username=user.username, action="INVALID_SCAN", description="Unknown/inactive QR"))
        db.session.commit()
        return dict(status="INVALID", message="VOTER RECORD NOT FOUND")
    s = Scan(event_id=ev.id, voter_pk=v.id, scanner_id=user.id, station_id=user.station_id, scanned_at=datetime.now(timezone.utc))
    db.session.add(s)
    db.session.add(GsheetQueue(scan=s))   # saved in the same transaction as the scan
    db.session.add(Audit(user_id=user.id, username=user.username, action="SCAN", description=f"voter {v.voter_id} event {ev.id}"))
    try:
        db.session.commit()   # UNIQUE(event_id, voter_pk) decides the race atomically
        return info(v, ev, s, "SUCCESS")
    except IntegrityError:
        db.session.rollback()
        orig = Scan.query.filter_by(event_id=ev.id, voter_pk=v.id).first()
        db.session.add(DupAttempt(event_id=ev.id, voter_pk=v.id, scanner_id=user.id, station_id=user.station_id))
        db.session.add(Audit(user_id=user.id, username=user.username, action="DUPLICATE_SCAN", description=f"voter {v.voter_id}"))
        db.session.commit()
        return info(v, ev, orig, "DUPLICATE")

def create_app():
    app = Flask(__name__)
    prod = os.getenv("FLASK_ENV") == "production"
    uri = os.getenv("DATABASE_URL", "sqlite:///dev.db")
    if uri.startswith("postgres://"): uri = uri.replace("postgres://", "postgresql://", 1)
    app.config.update(SECRET_KEY=os.environ["SECRET_KEY"] if prod else os.getenv("SECRET_KEY", "dev-only"),
        SQLALCHEMY_DATABASE_URI=uri, SESSION_COOKIE_SECURE=prod, SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=10 * 1024 * 1024)
    db.init_app(app); login.init_app(app); csrf.init_app(app); migrate.init_app(app, db)
    login.login_view = "do_login"
    @login.user_loader
    def load(uid): return db.session.get(User, int(uid))
    @app.after_request
    def hdr(r):
        r.headers["Permissions-Policy"] = "camera=(self)"; r.headers["X-Content-Type-Options"] = "nosniff"
        if prod: r.headers["Strict-Transport-Security"] = "max-age=31536000"
        return r

    @app.route("/")
    def index():
        if not current_user.is_authenticated: return redirect(url_for("do_login"))
        return redirect(url_for("admin" if current_user.role == "ADMIN" else "scanner"))

    @app.route("/login", methods=["GET", "POST"])
    def do_login():
        if request.method == "POST":
            ip = request.remote_addr; tries = [t for t in FAILS.get(ip, []) if time.time() - t < 900]
            if len(tries) >= 5: return render_template("login.html", error="Too many attempts. Wait 15 minutes."), 429
            u = User.query.filter_by(username=request.form.get("username", "").strip()).first()
            if u and u.active and check_password_hash(u.password_hash, request.form.get("password", "")):
                login_user(u); FAILS.pop(ip, None)
                from flask import session; session.permanent = True
                log("LOGIN", u.username); db.session.commit(); return redirect(url_for("index"))
            FAILS[ip] = tries + [time.time()]
            log("LOGIN_FAILED", request.form.get("username", "")[:80]); db.session.commit()
            return render_template("login.html", error="Invalid username or password."), 401
        return render_template("login.html")

    @app.post("/logout")
    @login_required
    def logout():
        log("LOGOUT"); db.session.commit(); logout_user(); return redirect(url_for("do_login"))

    # ---------------- scanner ----------------
    @app.route("/scanner")
    @role_required("SCANNER")
    def scanner(): return render_template("scanner.html")

    @app.post("/api/scan")
    @role_required("SCANNER")
    def api_scan():
        code = ((request.get_json(silent=True) or {}).get("code") or "").strip()[:100]
        if not code: return jsonify(status="INVALID", message="VOTER RECORD NOT FOUND")
        return jsonify(process_scan(code, current_user))

    # ---------------- admin ----------------
    @app.route("/admin")
    @role_required("ADMIN")
    def admin():
        ev = Event.query.filter_by(active=True).first()
        total = Voter.query.count()
        scanned = Scan.query.filter_by(event_id=ev.id).count() if ev else 0
        dups = DupAttempt.query.filter_by(event_id=ev.id).count() if ev else 0
        recent = Scan.query.filter_by(event_id=ev.id).order_by(Scan.scanned_at.desc()).limit(10).all() if ev else []
        voters = []
        return render_template("admin.html", ev=ev, total=total, scanned=scanned, dups=dups,
                               pct=round(scanned / total * 100, 2) if total else 0, recent=recent, voters=voters, ph=ph)

    @app.get("/admin/template.xlsx")
    @role_required("ADMIN")
    def template():
        b = io.BytesIO(); pd.DataFrame(columns=COLS).to_excel(b, index=False); b.seek(0)
        return send_file(b, as_attachment=True, download_name="voter_import_template.xlsx")

    @app.post("/admin/import")
    @role_required("ADMIN")
    def do_import():
        f = request.files.get("file"); mode = request.form.get("mode", "skip")
        if not f or not f.filename.lower().endswith((".csv", ".xlsx")):
            flash("Choose a .csv or .xlsx file.", "danger"); return redirect(url_for("admin"))
        rd = pd.read_csv if f.filename.lower().endswith(".csv") else pd.read_excel
        df = rd(f, dtype=str, keep_default_na=False); df.columns = [str(c).strip() for c in df.columns]
        if [c for c in COLS if c not in df.columns]:
            flash("Missing columns. Required: " + ", ".join(COLS), "danger"); return redirect(url_for("admin"))
        existing = {v.voter_id: v for v in Voter.query.all()}; used = set()
        added = updated = skipped = invalid = 0
        for _, r in df.iterrows():
            vid, nm = r["id"], r["name"]
            if not vid.strip() or not nm.strip(): invalid += 1; continue
            cur = existing.get(vid)
            if cur is None:
                v = Voter(voter_id=vid, full_name=nm, precinct_no=r["precinct_no"], barangay=r["barangay"],
                          municipality=r["municipality"], qr_identifier=new_qr(), unique_key=new_key(used))
                db.session.add(v); existing[vid] = v; added += 1
            elif mode == "update":
                cur.full_name, cur.precinct_no, cur.barangay, cur.municipality = nm, r["precinct_no"], r["barangay"], r["municipality"]; updated += 1
            else: skipped += 1
        log("VOTER_IMPORT", f"{f.filename}: added {added}, updated {updated}, skipped {skipped}, invalid {invalid}")
        db.session.commit()
        flash(f"Import done: {added} added, {updated} updated, {skipped} duplicates skipped, {invalid} invalid.", "success")
        return redirect(url_for("admin"))

    def filtered():
        q = Voter.query
        for k in ("barangay", "municipality", "precinct_no"):
            if request.args.get(k): q = q.filter(getattr(Voter, k) == request.args[k])
        return q.order_by(Voter.id).all()

    @app.get("/admin/card/<int:vid>.png")
    @role_required("ADMIN")
    def card_png(vid):
        v = db.get_or_404(Voter, vid); log("QR_DOWNLOAD", v.voter_id); db.session.commit()
        return send_file(png(card(v, 900)), mimetype="image/png", as_attachment=True, download_name=f"card_{v.unique_key}.png")

    @app.get("/admin/print.pdf")
    @role_required("ADMIN")
    def print_pdf():
        try:
            rows, cols = int(request.args.get("rows") or 0), int(request.args.get("cols") or 0)
            margin, gap = float(request.args.get("margin", 10)), float(request.args.get("gap", 5))
            if not (0 <= rows <= 20 and 0 <= cols <= 20): raise ValueError("Rows and columns must be 0-20 (0 = automatic).")
            vs = filtered()
            if not vs: raise ValueError("No voters match the filter.")
            cwm = float(request.args.get("cw") or 0) or None; chm = float(request.args.get("ch") or 0) or None
            buf, pages = sheet_pdf(vs, rows, cols, request.args.get("orient") == "landscape", margin, gap, bool(request.args.get("guides")), cwm, chm, request.args.get("paper", "a4"), style_args(request.args))
        except ValueError as e:
            flash(str(e), "danger"); return redirect(url_for("admin"))
        log("QR_PRINT", f"{len(vs)} cards, {rows}x{cols}, {pages} pages"); db.session.commit()
        return send_file(buf, mimetype="application/pdf", download_name="qr_cards.pdf")

    # ---------------- CLI ----------------
    @app.cli.command("create-admin")
    @click.option("--username", prompt=True)
    @click.option("--full-name", prompt=True)
    @click.password_option()
    def create_admin(username, full_name, password):
        db.session.add(User(username=username, full_name=full_name, role="ADMIN", password_hash=generate_password_hash(password)))
        db.session.commit(); click.echo("Admin created.")

    @app.cli.command("create-station")
    @click.option("--name", prompt=True)
    @click.option("--barangay", default="")
    def create_station(name, barangay):
        db.session.add(Station(name=name, barangay=barangay)); db.session.commit(); click.echo("Station created.")

    @app.cli.command("create-scanner")
    @click.option("--username", prompt=True)
    @click.option("--full-name", prompt=True)
    @click.option("--station", prompt="Station name")
    @click.password_option()
    def create_scanner(username, full_name, station, password):
        st = Station.query.filter_by(name=station).first()
        if not st: raise click.ClickException("Station not found; run create-station first.")
        db.session.add(User(username=username, full_name=full_name, role="SCANNER", station_id=st.id,
                            password_hash=generate_password_hash(password)))
        db.session.commit(); click.echo("Scanner created.")

    @app.cli.command("create-event")
    @click.option("--name", prompt=True)
    @click.option("--date", "d", prompt="Date (YYYY-MM-DD)")
    @click.option("--activate/--no-activate", default=True)
    def create_event(name, d, activate):
        if activate: Event.query.update({"active": False})
        db.session.add(Event(name=name, event_date=date.fromisoformat(d), active=activate)); db.session.commit()
        click.echo("Event created.")
    import admin2, admin3, admin4
    admin2.register(app, role_required, log)
    admin3.register(app, role_required, log)
    admin4.register(app, role_required, log)
    import admin5
    admin5.register(app, role_required, log)
    import admin6
    admin6.register(app, role_required, log)
    return app
