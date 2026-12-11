from datetime import datetime, timezone
from flask_login import UserMixin
from extensions import db

def now(): return datetime.now(timezone.utc)

class Station(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    barangay = db.Column(db.Text)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime(timezone=True), default=now)

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    full_name = db.Column(db.Text, nullable=False)
    password_hash = db.Column(db.Text, nullable=False)
    role = db.Column(db.String(10), nullable=False)  # ADMIN | SCANNER
    active = db.Column(db.Boolean, default=True)
    station_id = db.Column(db.Integer, db.ForeignKey("station.id"))
    station = db.relationship("Station")
    @property
    def is_active(self): return bool(self.active)

class Voter(db.Model):
    __table_args__ = (db.Index("ix_voter_muni_brgy", "municipality", "barangay"),)
    id = db.Column(db.Integer, primary_key=True)
    voter_id = db.Column(db.Text, unique=True, nullable=False, index=True)   # original imported ID
    full_name = db.Column(db.Text, nullable=False, index=True)
    precinct_no = db.Column(db.Text, index=True)
    barangay = db.Column(db.Text, index=True)
    municipality = db.Column(db.Text, index=True)
    qr_identifier = db.Column(db.String(80), unique=True, nullable=False)    # encoded in QR
    unique_key = db.Column(db.String(20), unique=True, nullable=False)       # printed on card
    registration_status = db.Column(db.String(20), default="ACTIVE")
    created_at = db.Column(db.DateTime(timezone=True), default=now)
    updated_at = db.Column(db.DateTime(timezone=True), default=now, onupdate=now)

class Event(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.Text, nullable=False)
    event_date = db.Column(db.Date)
    active = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime(timezone=True), default=now)

class Scan(db.Model):
    __table_args__ = (db.UniqueConstraint("event_id", "voter_pk", name="uq_event_voter"), db.Index("ix_scan_event_time", "event_id", "scanned_at"),
                      db.Index("ix_scan_scanner", "scanner_id"), db.Index("ix_scan_station", "station_id"))
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey("event.id"), nullable=False, index=True)
    voter_pk = db.Column(db.Integer, db.ForeignKey("voter.id"), nullable=False)
    scanner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    station_id = db.Column(db.Integer, db.ForeignKey("station.id"))
    scanned_at = db.Column(db.DateTime(timezone=True), default=now, index=True)
    event = db.relationship("Event"); voter = db.relationship("Voter")
    scanner = db.relationship("User"); station = db.relationship("Station")

class DupAttempt(db.Model):
    __table_args__ = (db.Index("ix_dup_event_time", "event_id", "attempted_at"),)
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey("event.id"), nullable=False)
    voter_pk = db.Column(db.Integer, db.ForeignKey("voter.id"), nullable=False)
    scanner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    station_id = db.Column(db.Integer, db.ForeignKey("station.id"))
    attempted_at = db.Column(db.DateTime(timezone=True), default=now)

class Audit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer); username = db.Column(db.String(80))
    action = db.Column(db.String(60), index=True); description = db.Column(db.Text)
    ip = db.Column(db.String(64)); created_at = db.Column(db.DateTime(timezone=True), default=now)

class Setting(db.Model):
    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.Text)

class GsheetQueue(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    scan_id = db.Column(db.Integer, db.ForeignKey("scan.id"), unique=True, nullable=False)
    status = db.Column(db.String(10), default="PENDING", index=True)  # PENDING | SYNCED | FAILED
    attempts = db.Column(db.Integer, default=0)
    last_error = db.Column(db.Text)
    created_at = db.Column(db.DateTime(timezone=True), default=now)
    synced_at = db.Column(db.DateTime(timezone=True))
    scan = db.relationship("Scan")

class Expense(db.Model):
    """Operational / logistical expense. Deliberately has NO link to voters or scans."""
    __table_args__ = (db.Index("ix_expense_event_date", "event_id", "expense_date"),)
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey("event.id"), nullable=False)
    expense_date = db.Column(db.Date, nullable=False)
    category = db.Column(db.String(60), nullable=False)
    description = db.Column(db.Text, nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    municipality = db.Column(db.Text)
    station_id = db.Column(db.Integer, db.ForeignKey("station.id"))
    reference_no = db.Column(db.String(80))
    receipt_name = db.Column(db.String(120)); receipt_type = db.Column(db.String(40)); receipt_data = db.Column(db.LargeBinary)
    status = db.Column(db.String(10), default="PENDING", index=True)   # PENDING | APPROVED | REJECTED
    recorded_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    decided_by = db.Column(db.Integer, db.ForeignKey("user.id")); decided_at = db.Column(db.DateTime(timezone=True)); decision_note = db.Column(db.Text)
    created_at = db.Column(db.DateTime(timezone=True), default=now); updated_at = db.Column(db.DateTime(timezone=True), default=now, onupdate=now)
    event = db.relationship("Event"); station = db.relationship("Station")
    recorder = db.relationship("User", foreign_keys=[recorded_by]); decider = db.relationship("User", foreign_keys=[decided_by])
