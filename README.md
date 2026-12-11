# Election QR Scanning & Voter Monitoring (core build)

## Local
    python -m venv venv && source venv/bin/activate
    pip install -r requirements.txt
    export FLASK_APP=wsgi.py
    flask db init && flask db migrate -m "initial" && flask db upgrade
    flask create-admin
    flask create-station --name "Station 1" --barangay BABUYAN
    flask create-scanner            # prompts: username, name, station, password
    flask create-event --name "Barangay Election 2026" --date 2026-12-15
    flask run          # camera needs HTTPS (or localhost)

## Render
1. Push to GitHub (commit `migrations/` after `flask db init/migrate`; never commit `.env`).
2. Render > New PostgreSQL; copy its Internal Database URL.
3. Render > New Web Service from the repo. Build: `pip install -r requirements.txt`. Start: `gunicorn wsgi:app`.
4. Env vars: SECRET_KEY (long random), DATABASE_URL, FLASK_ENV=production, TIMEZONE=Asia/Manila.
5. In the Render Shell: `export FLASK_APP=wsgi.py; flask db upgrade; flask create-admin`.
6. Back up with `pg_dump "$DATABASE_URL" > backup.sql`; restore with `psql "$DATABASE_URL" < backup.sql`.

## Workflow
Admin: import voters, then download/print ID cards (QR encodes only `qr_identifier`; card shows `unique_key`).
Scanner: logs in, lands on the scanner, starts the camera once; scans or types identifiers + Enter.

## Still NOT built
Voter add/edit/delete + search/pagination page, PDF export of reports, precinct/daily charts, DUPLICATE SCAN ATTEMPTS Google tab,
backup-management screen, system-settings page, live card preview that reacts to layout settings, Redis-backed login throttling,
PostgreSQL concurrent-scan stress test, browser/camera and printed-QR tests on real devices.

## Google Sheets setup (batch 2)
1. console.cloud.google.com > create a project > APIs & Services > enable **Google Sheets API**.
2. IAM & Admin > Service Accounts > create one > Keys > Add key > JSON (download; never commit it).
3. Create a Google Sheet, click Share, add the service account's `client_email` as **Editor**.
4. Copy the Spreadsheet ID from the sheet URL (between `/d/` and `/edit`).
5. Server env: `GOOGLE_SERVICE_ACCOUNT_FILE=C:\path\key.json` (local) or `GOOGLE_SERVICE_ACCOUNT_JSON=<full JSON>` (Render).
6. Admin > Google Sheets: paste the ID, **Test Connection**, then **Sync Now**.
After pulling this update run: `flask db migrate -m "admin and sheets"` then `flask db upgrade`.

## Tests
    pip install pytest
    python -m pytest -q tests

## Backup and recovery
- PostgreSQL (Render): `pg_dump "$DATABASE_URL" -Fc -f backup_YYYYMMDD.dump`; restore into an EMPTY database with `pg_restore -d "$DATABASE_URL" --no-owner backup_YYYYMMDD.dump`.
- Render paid Postgres plans also keep automatic backups; download one dump before election day and after closing.
- Local SQLite: stop the app and copy `instance/dev.db`.
- Never run `flask db downgrade` or drop tables on the production database.

## Security checklist
- [ ] FLASK_ENV=production, long random SECRET_KEY, HTTPS only (Render provides it)
- [ ] PostgreSQL in production; no SQLite, no dev.db committed
- [ ] `.env` and the Google JSON key are NOT in GitHub
- [ ] Only ADMIN accounts know the admin password; scanner passwords 8+ chars, reset per election
- [ ] Gunicorn stays at 1 worker (login throttle + sheet sync are per-process)
- [ ] Deactivate scanner accounts after the event; export and archive audit logs
- [ ] Printed QR codes contain only a random identifier, never personal data; reprint after any QR regeneration
- [ ] Data Privacy Act (RA 10173): limit admin access, delete voter data and exports after the retention period, keep uploads/ clean
- [ ] Test a real printed card with a real phone/webcam before election day

## Upgrade notes (paper sizes, bulk ZIP, masterlist)
After replacing the project run `flask db migrate -m "indexes and search"` then `flask db upgrade` (adds voter indexes; no data is touched).
Temporary ZIP/PDF jobs live in `instance/jobs/` and are deleted after download or after 1 hour. Jobs are tracked in memory, so keep gunicorn at 1 worker.
Optional (PostgreSQL, >50k voters): `CREATE EXTENSION pg_trgm; CREATE INDEX ix_voter_name_trgm ON voter USING gin (full_name gin_trgm_ops);` speeds partial name search.
`VOTER_ALL_CAP` (default 10000) limits how many rows one masterlist page may show when "All" is chosen; exports and ZIP jobs always use the full filtered set.

## Deploying on DigitalOcean
App Platform (simplest): push to GitHub > Create App from the repo > add a Managed PostgreSQL database > set env vars SECRET_KEY, DATABASE_URL (use the DB's connection string), FLASK_ENV=production, TIMEZONE=Asia/Manila, GOOGLE_SERVICE_ACCOUNT_JSON > Run command `gunicorn wsgi:app --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:8080` > add a pre-deploy job `FLASK_APP=wsgi.py flask db upgrade` > then, in the app console, `flask create-admin`.
Droplet: Ubuntu 22.04, python3-venv, nginx + certbot (HTTPS is required for phone cameras), a systemd service running the same gunicorn command, DATABASE_URL pointing to a Managed Database. Never put the Google JSON key in GitHub.

## Upgrade notes - design system, scanner, QR cards (phase 1)
No database migration is needed for this phase. New: `static/css/app.css` (charcoal / emerald design system, reduced-motion aware).
Cards now fill their grid cell, so all cards on a sheet are identical; default A4 layout is 3 columns x 4 rows (12 per page), 8 mm margins, 4 mm spacing.
Still to build (next phases): Daily Consolidation + printable reports + operational-expense records, and background import for up to 500,000 voters.

## Phase 2 - Daily Consolidation and Operational Expenses
New admin pages: **Daily Consolidation** (filters: event, date, municipality, barangay, precinct, station, scanner) and **Operational Expenses**.
Exports: PDF (landscape, page numbers, repeating headers, signature lines), Excel, CSV, print-ready HTML.
Definitions: *Scanned / Not yet scanned* count everything up to the end of the reporting date; *duplicate attempts* and *scanned on date* use that day only (Asia/Manila).
Duplicate attempts are never counted as scans and each voter is counted once per event.
Expenses are operational only, stored in the database (receipts up to 2 MB, PDF/PNG/JPEG), locked after approval, fully audit-logged, and never linked to voters or scans.
**Database change:** a new `expense` table and new indexes on scan/duplicate tables. Run `flask db migrate -m "consolidation and expenses"` then `flask db upgrade`. Nothing is dropped or altered in existing data.

## Upgrade notes - Daily Consolidation and Operational Expenses (phase 2)
**Database change (additive only):** new `expense` table plus two indexes (`scan`: event+time, `duplicate attempts`: event+time). Back up first, then:
`flask db migrate -m "daily consolidation and expenses"` and `flask db upgrade`. No existing table or row is modified or deleted.
Receipts are stored inside the database (so they survive redeploys), limited to PDF/PNG/JPG up to 3 MB.
Report definitions: *Scanned* = successful scans up to the end of the reporting date (Asia/Manila); *on date* = scans that day; duplicates are never counted as scans;
eligible voters = registration status ACTIVE. Station/scanner filters apply to the activity figures only. Reports list approved expenses only.
Expenses are operational only and have no relation to voters or scans; a different administrator must approve an expense you recorded (when more than one active admin exists).
