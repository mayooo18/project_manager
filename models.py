from extensions import db
from datetime import datetime, timedelta, date
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin

# Expense categories — single source of truth for the form dropdown and the
# per-job / total breakdowns. 'labor' is intentionally excluded: labor cost
# flows through Payments (crew time clock + work logs), so tracking it as an
# expense too would double-count it against a job.
EXPENSE_CATEGORIES = [
    ('materials', 'Materials'),
    ('fuel', 'Fuel / Gas'),
    ('meals', 'Meals / Food'),
    ('equipment', 'Equipment'),
    ('misc', 'Miscellaneous'),
]
EXPENSE_CATEGORY_LABELS = dict(EXPENSE_CATEGORIES)


def summarize_expense_categories(expenses):
    """Roll a list of Expense rows up by category.

    Returns (rows, grand_total) where rows is [(label, total), ...] ordered by
    EXPENSE_CATEGORIES, with any legacy/unknown categories (e.g. old 'labor'
    rows) appended after. Categories with no spend are omitted.
    """
    totals = {}
    for e in expenses:
        totals[e.category] = totals.get(e.category, 0.0) + (e.amount or 0)
    rows = []
    for key, label in EXPENSE_CATEGORIES:
        if totals.get(key):
            rows.append((label, round(totals[key], 2)))
    for key, amt in totals.items():
        if key not in EXPENSE_CATEGORY_LABELS and amt:
            rows.append(((key or 'uncategorized').title(), round(amt, 2)))
    grand = round(sum(a for _, a in rows), 2)
    return rows, grand


class Worker(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))
    daily_rate = db.Column(db.Float)
    active = db.Column(db.Boolean, default=True, index=True)
    # Crew portal login (Phase 8): phone (digits only) + hashed PIN.
    phone = db.Column(db.String(30), index=True)
    pin_hash = db.Column(db.String(255))

    payments = db.relationship("Payment", back_populates="worker", cascade="all, delete-orphan")


    work_logs = db.relationship('WorkLog', back_populates='worker', cascade='all, delete-orphan')

    def set_pin(self, pin):
        self.pin_hash = generate_password_hash(str(pin))

    def check_pin(self, pin):
        return bool(self.pin_hash) and check_password_hash(self.pin_hash, str(pin))

    @staticmethod
    def normalize_phone(raw):
        return ''.join(ch for ch in (raw or '') if ch.isdigit())

class Project(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text)
    address = db.Column(db.String(200))
    start_date = db.Column(db.Date)
    status = db.Column(db.String(50), default="Active", index=True)
    # Manual "% complete" the user sets per job (0-100). Separate from the
    # computed "% billed" (billed_to_date / contract_total) shown alongside it.
    progress = db.Column(db.Integer, default=0)
    google_folder_id = db.Column(db.String(200), nullable=True)
    google_doc_id = db.Column(db.String(200), nullable=True)
    # Client portal magic-link (Phase 5): one private, revocable link per job.
    portal_token = db.Column(db.String(64), unique=True, nullable=True)
    portal_token_revoked_at = db.Column(db.DateTime, nullable=True)
    # Customer + Location links (Phase 7): who the job is for, and which property.
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=True)
    location_id = db.Column(db.Integer, db.ForeignKey('location.id'), nullable=True)
    # Set when the property is formally closed out (F12). Starts the retainage-
    # release clock (F2) and later the warranty clock (F13).
    closeout_accepted_at = db.Column(db.DateTime)
    # Warranty window (F13). Defaults to 1 year from closeout acceptance.
    warranty_start = db.Column(db.Date)
    warranty_end = db.Column(db.Date)
    customer = db.relationship('Customer', backref='projects')
    location = db.relationship('Location', backref='projects')

    work_logs = db.relationship('WorkLog', back_populates='project', cascade='all, delete-orphan')
    files = db.relationship("ProjectFile", backref="project", cascade="all, delete-orphan")
    expenses = db.relationship('Expense', backref='project', cascade='all, delete-orphan')
    incomes = db.relationship('Income', backref='incomes', cascade='all, delete-orphan')
    payments = db.relationship('Payment', backref='project_payments', cascade='all, delete-orphan')

    @property
    def lot_release_required(self):
        """True when any contract on this job has lot releases turned on (F6)."""
        return any(getattr(c, 'lot_releases_enabled', False) for c in self.contracts)

    @property
    def lot_release_ok(self):
        """Whether work/invoicing is allowed: fine unless a lot release is
        required and none is fully signed yet."""
        if not self.lot_release_required:
            return True
        return any(lr.is_fully_signed for lr in self.lot_releases)

    @property
    def hold_points_required(self):
        """True when any contract on this job has hold points turned on (F7)."""
        return any(getattr(c, 'hold_points_enabled', False) for c in self.contracts)

    @property
    def is_closed_out(self):
        return self.closeout_accepted_at is not None

    @property
    def open_punch_count(self):
        return sum(1 for p in self.punch_items if p.status != 'closed')

    @property
    def warranty_active(self):
        return self.warranty_end is not None and date.today() <= self.warranty_end

    @property
    def warranty_days_left(self):
        if self.warranty_end is None:
            return None
        return (self.warranty_end - date.today()).days

class Expense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False, index=True)
    description = db.Column(db.String(200))
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(50), nullable=False, index=True)
    date = db.Column(db.DateTime, nullable=False, index=True)
    note = db.Column(db.String(200))
    receipt_filename = db.Column(db.String(200))
    receipt_filepath = db.Column(db.String(300))
    
    # No relationship needed here - it's defined in Project

class Income(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False, index=True)
    amount = db.Column(db.Float, nullable=False)
    source = db.Column(db.String(100))
    date = db.Column(db.DateTime, nullable=False, index=True)
    note = db.Column(db.Text)
    
    # No relationship needed here - it's defined in Project

class Payment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    worker_id = db.Column(db.Integer, db.ForeignKey('worker.id'), index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), index=True)
    amount = db.Column(db.Float, nullable=False)
    payment_date = db.Column(db.Date, nullable=False, index=True)
    method = db.Column(db.String(50))
    check_number = db.Column(db.String(60))
    note = db.Column(db.Text)
    receipt_filename = db.Column(db.String(200))
    receipt_filepath = db.Column(db.String(300))
    # Set when this payment was auto-generated from a work log (Phase 7 §5a).
    work_log_id = db.Column(db.Integer, db.ForeignKey('work_log.id'), nullable=True, index=True)

    worker = db.relationship('Worker', back_populates='payments')
    work_log = db.relationship('WorkLog', backref=db.backref('payment', uselist=False))
    # No project relationship needed here - it's defined in Project

class ProjectFile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False)
    filename = db.Column(db.String(200), nullable=False)
    filepath = db.Column(db.String(300), nullable=False)
    category = db.Column(db.String(50))  
    note = db.Column(db.String(200))
    upload_date = db.Column(db.DateTime, default=datetime.utcnow)

class WorkLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    worker_id = db.Column(db.Integer, db.ForeignKey('worker.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False, index=True)
    start_date = db.Column(db.Date, index=True)
    end_date = db.Column(db.Date)
    days_worked = db.Column(db.Float)
    note = db.Column(db.Text)

    worker = db.relationship('Worker', back_populates='work_logs')
    project = db.relationship('Project', back_populates='work_logs')




class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    password_hash = db.Column(db.String(512), nullable=False)
    phone_number = db.Column(db.String(20), unique=True, nullable=True)
    sms_pending_action_id = db.Column(db.Integer, nullable=True)
    # Office roles (Phase 8 §4): owner (full) or admin (foreman).
    role = db.Column(db.String(20), default='owner', nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_owner(self):
        return self.role == 'owner'

    @property
    def is_active(self):   # Flask-Login refuses login when this is False
        return bool(self.active)


class ProjectNote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False)
    note_type = db.Column(db.String(20), nullable=False)  # 'voice', 'customer', 'general'
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    project = db.relationship('Project', backref=db.backref('notes', cascade='all, delete-orphan'))


class Reminder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    text = db.Column(db.Text, nullable=False)
    due_date = db.Column(db.Date, nullable=True, index=True)
    is_done = db.Column(db.Boolean, default=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    vehicle_id = db.Column(db.Integer, db.ForeignKey('vehicle.id'), nullable=True)
    vehicle_field = db.Column(db.String(50), nullable=True)
    vehicle_offset_days = db.Column(db.Integer, nullable=True)
    # Same auto-reminder mechanism, reused for subcontractor license/insurance expirations.
    subcontractor_id = db.Column(db.Integer, db.ForeignKey('subcontractor.id'), nullable=True)
    subcontractor_field = db.Column(db.String(50), nullable=True)
    subcontractor_offset_days = db.Column(db.Integer, nullable=True)
    # Same auto-reminder mechanism, reused for the company's own license/credential renewals.
    license_id = db.Column(db.Integer, db.ForeignKey('license.id'), nullable=True)
    license_field = db.Column(db.String(50), nullable=True)
    license_offset_days = db.Column(db.Integer, nullable=True)
    # Permit expiration + inspection scheduled-date reminders (Phase 6c).
    permit_id = db.Column(db.Integer, db.ForeignKey('permit.id'), nullable=True)
    permit_field = db.Column(db.String(50), nullable=True)
    permit_offset_days = db.Column(db.Integer, nullable=True)
    inspection_id = db.Column(db.Integer, db.ForeignKey('inspection.id'), nullable=True)
    inspection_field = db.Column(db.String(50), nullable=True)
    inspection_offset_days = db.Column(db.Integer, nullable=True)
    # Payment-deadline reminders link to the invoice they track (F2), so a
    # payment reminder can be auto-completed when that invoice is paid.
    invoice_id = db.Column(db.Integer, db.ForeignKey('invoice.id'), nullable=True)

    user = db.relationship('User', backref=db.backref('reminders', cascade='all, delete-orphan'))


class Vehicle(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    vehicle_type = db.Column(db.String(20), default='Vehicle')
    make = db.Column(db.String(50))
    model = db.Column(db.String(50))
    year = db.Column(db.Integer)
    vin = db.Column(db.String(17))
    plate_number = db.Column(db.String(20))
    plate_expiration = db.Column(db.Date)
    registration_expiration = db.Column(db.Date)
    insurance_provider = db.Column(db.String(100))
    insurance_policy_number = db.Column(db.String(100))
    insurance_expiration = db.Column(db.Date)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('vehicles', cascade='all, delete-orphan'))
    reminders = db.relationship('Reminder', backref='vehicle', cascade='all, delete-orphan')


class Subcontractor(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(150), nullable=False)   # company or person
    trade = db.Column(db.String(80))                   # Electrical, Plumbing, HVAC, Framing...
    # 'subcontractor' or 'supplier' (F3) — lets suppliers live in the same list
    # and be filtered. Existing rows default to subcontractor.
    kind = db.Column(db.String(20), default='subcontractor')
    contact_name = db.Column(db.String(120))
    phone = db.Column(db.String(30))
    email = db.Column(db.String(150))
    license_number = db.Column(db.String(80))
    license_expiration = db.Column(db.Date)
    insurance_carrier = db.Column(db.String(120))
    insurance_policy_number = db.Column(db.String(80))
    insurance_expiration = db.Column(db.Date)
    w9_on_file = db.Column(db.Boolean, default=False)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('subcontractors', cascade='all, delete-orphan'))
    reminders = db.relationship('Reminder', backref='subcontractor', cascade='all, delete-orphan')


class License(db.Model):
    """The company's own credentials (electrical/HVAC/GC licenses, bonds, insurance)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(150), nullable=False)   # e.g. "IL Electrical Contractor License"
    credential_type = db.Column(db.String(40), default='License')  # License / Insurance / Bond / Certification
    number = db.Column(db.String(80))
    issuer = db.Column(db.String(120))                 # state, municipality, carrier, surety
    issued_date = db.Column(db.Date)
    expiration_date = db.Column(db.Date)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('licenses', cascade='all, delete-orphan'))
    reminders = db.relationship('Reminder', backref='license', cascade='all, delete-orphan')


class Permit(db.Model):
    """A building/trade permit pulled for a project (Phase 6c)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=True)
    permit_type = db.Column(db.String(80))      # Building / Electrical / Plumbing / Mechanical (HVAC)...
    permit_number = db.Column(db.String(80))
    issuing_authority = db.Column(db.String(120))  # city / county / village
    status = db.Column(db.String(30), default='Applied')  # Applied / Issued / Expired / Finaled / Closed
    applied_date = db.Column(db.Date)
    issued_date = db.Column(db.Date)
    expiration_date = db.Column(db.Date)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('permits', cascade='all, delete-orphan'))
    project = db.relationship('Project', backref='permits')
    inspections = db.relationship('Inspection', back_populates='permit',
                                  cascade='all, delete-orphan',
                                  order_by='Inspection.scheduled_date')
    reminders = db.relationship('Reminder', backref='permit', cascade='all, delete-orphan')


class Inspection(db.Model):
    """An inspection under a permit (Phase 6c)."""
    id = db.Column(db.Integer, primary_key=True)
    permit_id = db.Column(db.Integer, db.ForeignKey('permit.id'), nullable=False)
    inspection_type = db.Column(db.String(80), nullable=False)  # Footing / Framing / Rough Electrical / Final...
    scheduled_date = db.Column(db.Date)
    status = db.Column(db.String(30), default='Scheduled')  # Scheduled / Passed / Failed / Cancelled
    result_notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    permit = db.relationship('Permit', back_populates='inspections')
    reminders = db.relationship('Reminder', backref='inspection', cascade='all, delete-orphan')


class GcDocument(db.Model):
    """Lien waivers + certificates of completion (Phase 6d). PDF-generated records."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    # conditional_progress / unconditional_progress / conditional_final /
    # unconditional_final / completion
    doc_kind = db.Column(db.String(40), nullable=False, default='conditional_progress')
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=True)

    owner_name = db.Column(db.String(150))
    property_address = db.Column(db.String(250))
    amount = db.Column(db.Float)               # payment amount (waivers)
    through_date = db.Column(db.Date)          # "through" date (progress) or completion date
    check_number = db.Column(db.String(60))
    exceptions = db.Column(db.Text)            # disputed/excluded amounts
    notes = db.Column(db.Text)                 # scope of work for completion certs
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('gc_documents', cascade='all, delete-orphan'))
    project = db.relationship('Project', backref='gc_documents')
    customer = db.relationship('Customer', backref='gc_documents')


def find_or_create_location(user_id, customer_id, address):
    """Return the customer's Location for this address (reused if it already
    exists, case/space-insensitive), creating one if needed. None if no
    customer or address. Flushes so the caller gets an id."""
    addr = (address or '').strip()
    if not customer_id or not addr:
        return None
    norm = ' '.join(addr.lower().split())
    for loc in Location.query.filter_by(customer_id=customer_id).all():
        if ' '.join((loc.address or '').strip().lower().split()) == norm:
            return loc
    loc = Location(user_id=user_id, customer_id=customer_id, label=addr[:150], address=addr)
    db.session.add(loc)
    db.session.flush()
    return loc


class Task(db.Model):
    """A task on a job, assigned by an owner/admin to a worker (Phase 8 §2)."""
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False, index=True)
    worker_id = db.Column(db.Integer, db.ForeignKey('worker.id'), nullable=True, index=True)
    description = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), default='assigned', nullable=False, index=True)  # assigned / in_progress / done
    due_date = db.Column(db.Date)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    completed_at = db.Column(db.DateTime)

    project = db.relationship('Project', backref=db.backref('tasks', cascade='all, delete-orphan'))
    worker = db.relationship('Worker', backref=db.backref('tasks', cascade='all, delete-orphan'))


class TimePunch(db.Model):
    """A worker's clock-in/out on a job (Phase 8 §3). One open punch at a time."""
    id = db.Column(db.Integer, primary_key=True)
    worker_id = db.Column(db.Integer, db.ForeignKey('worker.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=True, index=True)
    clock_in = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    clock_out = db.Column(db.DateTime, index=True)
    approved = db.Column(db.Boolean, default=False, index=True)
    note = db.Column(db.Text)
    # The labor Payment generated when this punch was approved (Phase 8, so
    # crew time flows into per-job cost/profit). Cleared/removed on un-approve.
    payment_id = db.Column(db.Integer, db.ForeignKey('payment.id'), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # GPS captured on the crew phone at clock-in / clock-out (attendance proof).
    clock_in_lat = db.Column(db.Float)
    clock_in_lng = db.Column(db.Float)
    clock_out_lat = db.Column(db.Float)
    clock_out_lng = db.Column(db.Float)

    worker = db.relationship('Worker', backref=db.backref('time_punches', cascade='all, delete-orphan'))
    project = db.relationship('Project', backref=db.backref('time_punches', cascade='all, delete-orphan'))
    payment = db.relationship('Payment', foreign_keys=[payment_id])

    HOURS_PER_DAY = 8.0   # convert daily_rate to an hourly cost

    @property
    def is_open(self):
        return self.clock_out is None

    @property
    def hours(self):
        end = self.clock_out or datetime.utcnow()
        return round((end - self.clock_in).total_seconds() / 3600.0, 2)

    @property
    def day_pay(self):
        """What this punch pays: one day at the worker's daily rate. Pay is by
        the day, not the hour — the clock is for attendance (who showed up,
        when, and where). Hours are still recorded for the attendance record."""
        return round(self.worker.daily_rate or 0, 2) if self.worker else 0

    # Back-compat alias used by the approve flow and existing templates.
    @property
    def labor_cost(self):
        return self.day_pay

    @property
    def clock_in_map_url(self):
        if self.clock_in_lat is not None and self.clock_in_lng is not None:
            return f'https://maps.google.com/?q={self.clock_in_lat},{self.clock_in_lng}'
        return None

    @property
    def clock_out_map_url(self):
        if self.clock_out_lat is not None and self.clock_out_lng is not None:
            return f'https://maps.google.com/?q={self.clock_out_lat},{self.clock_out_lng}'
        return None


class AIActionLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    channel = db.Column(db.String(20), nullable=False)  # 'web', 'sms', 'voice'
    original_msg = db.Column(db.Text, nullable=False)
    transcript = db.Column(db.Text, nullable=True)
    tool_called = db.Column(db.String(50), nullable=True)
    extracted_data = db.Column(db.Text, nullable=True)  # JSON string
    status = db.Column(db.String(20), default='pending')  # 'pending', 'confirmed', 'rejected'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    confirmed_at = db.Column(db.DateTime, nullable=True)
    result_id = db.Column(db.Integer, nullable=True)


# ── Customer-facing sales: Customers & Quotes (Phase 1) ──

class Customer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(150))
    # Optional extra addresses CC'd on every document sent to this customer
    # (proposals, contracts, invoices, receipts, reports). Comma-separated.
    cc_emails = db.Column(db.Text)
    phone = db.Column(db.String(30))
    address = db.Column(db.String(250))
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    quotes = db.relationship('Quote', back_populates='customer', cascade='all, delete-orphan')
    approvers = db.relationship('CustomerApprover', back_populates='customer',
                                cascade='all, delete-orphan',
                                order_by='CustomerApprover.id')

    @property
    def cc_header(self):
        """Clean comma-joined CC list for a MIME 'Cc' header, or None if empty.

        Accepts commas or newlines as separators and drops blanks, so a
        customer with no extra addresses yields None (no Cc header added).
        """
        if not self.cc_emails:
            return None
        parts = [p.strip() for p in self.cc_emails.replace('\n', ',').split(',')]
        parts = [p for p in parts if p]
        return ', '.join(parts) or None


class Location(db.Model):
    """A property/address belonging to a customer (Phase 7). A customer can have
    many locations; a location can have many jobs over time (repeat work)."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False)
    label = db.Column(db.String(150))     # short name, defaults to the address
    address = db.Column(db.String(250))
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    customer = db.relationship('Customer', backref=db.backref('locations', cascade='all, delete-orphan'))


class Quote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False, index=True)
    # Optional link to an internal project, so an approved quote can feed cost/profit tracking.
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=True, index=True)
    # Optional property/site address for this proposal. When the proposal is
    # converted to a contract, the new Job inherits this location's address
    # instead of the customer's default address — lets one customer have jobs
    # at different addresses.
    location_id = db.Column(db.Integer, db.ForeignKey('location.id'), nullable=True, index=True)
    # Links a revised proposal back to the one it supersedes, so #12→#14→#15
    # read as one family instead of three unrelated rows.
    revision_of_id = db.Column(db.Integer, db.ForeignKey('quote.id'),
                               nullable=True, index=True)

    title = db.Column(db.String(200), nullable=False)
    # draft → sent → approved / declined → converted (to invoice, Phase 2)
    status = db.Column(db.String(20), default='draft', nullable=False, index=True)
    notes = db.Column(db.Text)  # customer-facing notes shown on the PDF / approval page
    total = db.Column(db.Float, default=0.0)
    deposit = db.Column(db.Float)          # optional upfront deposit
    po_number = db.Column(db.String(50))   # optional purchase-order number

    # Secret token for the public approval link (/q/<token>) — no login required.
    public_token = db.Column(db.String(64), unique=True, nullable=False)
    public_token_expires_at = db.Column(
        db.DateTime,
        default=lambda: datetime.utcnow() + timedelta(days=30),
        nullable=False,
    )
    public_token_revoked_at = db.Column(db.DateTime)

    # E-signature capture
    signature_name = db.Column(db.String(150))
    signature_data = db.Column(db.Text)  # base64 data-URL of the drawn signature
    signed_at = db.Column(db.DateTime)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    sent_at = db.Column(db.DateTime)

    customer = db.relationship('Customer', back_populates='quotes')
    project = db.relationship('Project', backref='quotes')
    location = db.relationship('Location')
    items = db.relationship('QuoteItem', back_populates='quote',
                            cascade='all, delete-orphan', order_by='QuoteItem.id')
    # Self-reference: `revision_of` points to the superseded proposal;
    # `revisions` is the list of proposals that revise this one.
    revision_of = db.relationship('Quote', remote_side=[id], backref='revisions')

    def recalculate_total(self):
        self.total = sum((item.line_total or 0) for item in self.items)
        return self.total


class QuoteItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    quote_id = db.Column(db.Integer, db.ForeignKey('quote.id'), nullable=False)
    description = db.Column(db.Text, nullable=False)
    quantity = db.Column(db.Float, default=1.0)
    unit_price = db.Column(db.Float, default=0.0)

    quote = db.relationship('Quote', back_populates='items')

    @property
    def line_total(self):
        return (self.quantity or 0) * (self.unit_price or 0)


# ── Customer-facing sales: Invoices (Phase 2) ──

class Invoice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False, index=True)
    # Optional links back to the internal project and the source quote.
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=True, index=True)
    quote_id = db.Column(db.Integer, db.ForeignKey('quote.id'), nullable=True, index=True)
    # Set when this invoice bills a milestone of a contract's draw schedule (Phase 3).
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'), nullable=True, index=True)

    number = db.Column(db.String(50))       # human-friendly invoice number, e.g. INV-0007
    title = db.Column(db.String(200), nullable=False)
    # draft → sent → paid  (void = cancelled)
    status = db.Column(db.String(20), default='draft', nullable=False, index=True)
    notes = db.Column(db.Text)              # customer-facing notes shown on the PDF
    total = db.Column(db.Float, default=0.0)
    deposit = db.Column(db.Float)           # deposit already collected (reduces balance due)
    po_number = db.Column(db.String(50))

    # ── Retainage (F1) ──
    # Only set when the contract has retainage turned on. `total` stays the
    # GROSS of this period's work; `retainage_amount` is held back, so the
    # customer's NET due = total − deposit − retainage_amount. Both the amount
    # and the % are frozen snapshots: a later change to the contract's % never
    # alters an invoice already issued. null here means "no retainage", i.e.
    # every existing/Simple invoice behaves exactly as before.
    retainage_amount = db.Column(db.Float)      # withheld this invoice (gross × %)
    retainage_percent = db.Column(db.Float)     # snapshot of the % applied
    # True on the single invoice that bills the accumulated retainage back to
    # the customer at closeout (not tied to a draw).
    is_retainage_release = db.Column(db.Boolean, default=False, nullable=False)

    # Payment record
    paid_at = db.Column(db.DateTime)
    payment_method = db.Column(db.String(50))   # Cash / Zelle / Check / Bank transfer / Card / Other
    # If marking paid also recorded income on the linked project, we keep the id
    # so the action can be undone without leaving an orphan Income row.
    income_id = db.Column(db.Integer, db.ForeignKey('income.id'), nullable=True, index=True)

    # ── Paid receipt (final receipt / paid invoice) ──
    # A receipt is numbered separately from invoices (RCT-XXXX). The number is
    # assigned once, the first time a receipt PDF is generated for this invoice,
    # and stays stable on reprints. The *_sent_at / recipient fields summarise
    # the last time the receipt was emailed (full history lives in ReceiptSend).
    receipt_number = db.Column(db.String(50))
    receipt_first_sent_at = db.Column(db.DateTime)
    receipt_last_sent_at = db.Column(db.DateTime)
    receipt_last_recipient = db.Column(db.String(200))

    # Public, tokenized view link (/i/<token>) — mirrors the quote approval link.
    public_token = db.Column(db.String(64), unique=True, nullable=False)
    public_token_expires_at = db.Column(
        db.DateTime,
        default=lambda: datetime.utcnow() + timedelta(days=30),
        nullable=False,
    )
    public_token_revoked_at = db.Column(db.DateTime)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    sent_at = db.Column(db.DateTime)
    # When the client received the invoice (F2). Auto-set the first time the
    # public link is opened; can be overridden. The payment clock starts here
    # (falling back to sent_at). null for every invoice that has no deadlines.
    received_at = db.Column(db.DateTime)

    customer = db.relationship('Customer', backref='invoices')
    project = db.relationship('Project', backref='invoices')
    quote = db.relationship('Quote', backref='invoices')
    # Set when this invoice bills a contract draw or a retainage release (F1).
    # Lets the invoice PDF show the contract-level progress-billing summary.
    contract = db.relationship('Contract', foreign_keys=[contract_id])
    items = db.relationship('InvoiceItem', back_populates='invoice',
                            cascade='all, delete-orphan', order_by='InvoiceItem.id')

    def recalculate_total(self):
        self.total = sum((item.line_total or 0) for item in self.items)
        return self.total

    @property
    def net_due(self):
        """Gross this period minus deposit and retainage held (ignores paid)."""
        return (self.total or 0) - (self.deposit or 0) - (self.retainage_amount or 0)

    @property
    def balance_due(self):
        if self.status == 'paid':
            return 0.0
        # Retainage held reduces what the customer owes now; null = 0, so
        # non-retainage invoices are unchanged.
        return (self.total or 0) - (self.deposit or 0) - (self.retainage_amount or 0)

    # ── Payment deadlines (F2) ──
    # Days before the due date at which an invoice is flagged "due soon".
    DUE_SOON_DAYS = 3

    @property
    def has_deadlines(self):
        """Deadlines apply only to invoices on a contract that has them on."""
        c = self.contract
        return bool(c is not None and c.deadlines_enabled)

    @property
    def clock_start(self):
        """When the payment clock starts: received date, else sent date.

        (When F4's invoice packet exists this can switch to packet-complete.)
        Returns a date, or None if the invoice hasn't been sent/received.
        """
        dt = self.received_at or self.sent_at
        return dt.date() if dt else None

    @property
    def payment_due_date(self):
        if not self.has_deadlines:
            return None
        start = self.clock_start
        if start is None:
            return None
        days = self.contract.payment_days
        return start + timedelta(days=days if days is not None else 10)

    @property
    def review_due_date(self):
        if not self.has_deadlines:
            return None
        start = self.clock_start
        if start is None:
            return None
        days = self.contract.review_days
        return start + timedelta(days=days if days is not None else 5)

    @property
    def deadline_status(self):
        """'on_time' / 'due_soon' / 'overdue', or None when not applicable.

        None once paid/void or when the invoice has no deadlines or no clock.
        """
        if not self.has_deadlines or self.status in ('paid', 'void'):
            return None
        due = self.payment_due_date
        if due is None:
            return None
        from datetime import date as _date
        today = _date.today()
        if today > due:
            return 'overdue'
        if (due - today).days <= self.DUE_SOON_DAYS:
            return 'due_soon'
        return 'on_time'

    @property
    def days_until_due(self):
        due = self.payment_due_date
        if due is None:
            return None
        from datetime import date as _date
        return (due - _date.today()).days


class InvoiceItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey('invoice.id'), nullable=False)
    description = db.Column(db.Text, nullable=False)
    quantity = db.Column(db.Float, default=1.0)
    unit_price = db.Column(db.Float, default=0.0)

    invoice = db.relationship('Invoice', back_populates='items')

    @property
    def line_total(self):
        return (self.quantity or 0) * (self.unit_price or 0)


class ReceiptSend(db.Model):
    """One row per paid-receipt email sent to a customer.

    Gives the invoice a send history (date + recipient + receipt #) and feeds
    the job's Recent activity. The invoice also caches the latest send on its
    own receipt_last_sent_at / receipt_last_recipient for quick list display.
    """
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey('invoice.id'),
                           nullable=False, index=True)
    receipt_number = db.Column(db.String(50))
    recipient = db.Column(db.String(200))
    sent_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    invoice = db.relationship('Invoice', backref=db.backref(
        'receipt_sends', cascade='all, delete-orphan',
        order_by='ReceiptSend.sent_at.desc()'))


# ── Contracts + draw schedule / progress billing (Phase 3) ──

class Contract(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=True, index=True)
    quote_id = db.Column(db.Integer, db.ForeignKey('quote.id'), nullable=True, index=True)

    number = db.Column(db.String(50))        # e.g. CON-0003
    title = db.Column(db.String(200), nullable=False)
    contract_total = db.Column(db.Float, default=0.0)
    retainage_percent = db.Column(db.Float)  # optional % held back (informational)

    # ── Terms profile + per-contract feature toggles (F0) ──
    # A profile pre-fills the toggles below; each toggle stays individually
    # editable. Everything defaults to the "Simple" / off state so existing
    # contracts and ordinary homeowner jobs are completely unaffected: a
    # feature only shows up on the contract screen, invoice PDF or progress
    # billing panel when its toggle is explicitly turned on.
    #   simple        — plain contract (today's behaviour), all toggles off
    #   progress      — progress billing with payment deadlines
    #   developer_gc  — full developer/GC package (retainage, deadlines,
    #                   sworn statements, lot releases, hold points, evidence)
    terms_profile = db.Column(db.String(20), default='simple',
                              nullable=False, index=True)
    retainage_enabled = db.Column(db.Boolean, default=False, nullable=False)
    deadlines_enabled = db.Column(db.Boolean, default=False, nullable=False)
    sworn_statements_enabled = db.Column(db.Boolean, default=False, nullable=False)
    lot_releases_enabled = db.Column(db.Boolean, default=False, nullable=False)
    hold_points_enabled = db.Column(db.Boolean, default=False, nullable=False)
    evidence_required = db.Column(db.Boolean, default=False, nullable=False)

    # ── Payment deadline windows (F2) ──
    # Used only when deadlines_enabled. Defaults match the Developer/GC terms:
    # review due 5 days after a complete invoice, payment due 10 days after,
    # retainage release due 30 days after closeout acceptance. Editable per
    # contract; ignored entirely when deadlines are off.
    review_days = db.Column(db.Integer, default=5)
    payment_days = db.Column(db.Integer, default=10)
    retainage_release_days = db.Column(db.Integer, default=30)

    # Markup % applied to unit-rate extras (F9). null until set.
    unit_rate_markup_percent = db.Column(db.Float)
    # draft → sent → accepted → active → completed
    status = db.Column(db.String(20), default='draft', nullable=False, index=True)
    notes = db.Column(db.Text)
    # Frozen snapshot of the Scope of Work, taken from the source proposal's
    # line-item descriptions when the contract is created. Editable afterwards;
    # later proposal edits never change it, so a signed contract stays fixed.
    scope_of_work = db.Column(db.Text)

    # Customer-facing acceptance (mirrors proposals / change orders): a tokenized
    # public link + captured e-signature, so the customer accepts the full terms —
    # including the draw schedule — that aren't on the signed proposal. The
    # signature is retained permanently so the signed contract can be reproduced.
    public_token = db.Column(db.String(64), unique=True)   # null until sent
    public_token_expires_at = db.Column(db.DateTime)
    public_token_revoked_at = db.Column(db.DateTime)
    signature_name = db.Column(db.String(150))
    signature_data = db.Column(db.Text)      # base64 data-URL of the drawn signature
    signed_at = db.Column(db.DateTime)
    sent_at = db.Column(db.DateTime)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    # ── Retainage release (F1) ──
    # Set exactly once, when the accumulated retainage is billed back to the
    # customer at closeout. null = nothing released yet (every Simple contract).
    retainage_released_at = db.Column(db.DateTime)
    retainage_release_invoice_id = db.Column(
        db.Integer, db.ForeignKey('invoice.id'), nullable=True)

    customer = db.relationship('Customer', backref='contracts')
    project = db.relationship('Project', backref='contracts')
    quote = db.relationship('Quote', backref='contracts')
    # The single invoice that released retainage (if any). Explicit FK because
    # Invoice also points back here via Invoice.contract_id.
    retainage_release_invoice = db.relationship(
        'Invoice', foreign_keys=[retainage_release_invoice_id], post_update=True)
    draws = db.relationship('ContractDraw', back_populates='contract',
                            cascade='all, delete-orphan',
                            order_by='ContractDraw.sequence')
    # Every approved proposal rolled into this contract (beyond the primary
    # quote_id). Additive — single-proposal contracts simply have none here.
    proposals = db.relationship('ContractProposal', back_populates='contract',
                                cascade='all, delete-orphan',
                                order_by='ContractProposal.id')
    # Unit-rate sheet for extras (F9).
    unit_rates = db.relationship('UnitRate', back_populates='contract',
                                 cascade='all, delete-orphan',
                                 order_by='UnitRate.sequence')

    @property
    def scheduled_total(self):
        return sum((d.amount or 0) for d in self.draws)

    @property
    def sov_variance(self):
        """Schedule-of-Values variance: scheduled draws minus the contract
        total. 0 means the milestones balance to the price (F9)."""
        return round(self.scheduled_total - (self.contract_total or 0), 2)

    @property
    def sov_balanced(self):
        return abs(self.sov_variance) < 0.01

    @property
    def billed_to_date(self):
        return sum((d.amount or 0) for d in self.draws if d.invoice_id is not None)

    @property
    def paid_to_date(self):
        return sum((d.amount or 0) for d in self.draws if d.is_paid)

    @property
    def remaining_to_bill(self):
        return (self.contract_total or 0) - self.billed_to_date

    @property
    def retainage_amount(self):
        if not self.retainage_percent:
            return 0.0
        return (self.contract_total or 0) * (self.retainage_percent / 100.0)

    # ── Retainage, real (F1) ──

    @property
    def retainage_active(self):
        """Retainage only applies when the toggle is on AND a % is set."""
        return bool(self.retainage_enabled and self.retainage_percent)

    @property
    def retainage_held_to_date(self):
        """Sum of retainage actually withheld on this contract's draw invoices.

        Summing the stored per-invoice amounts (not re-deriving from %) keeps the
        figure exact and immune to later % changes — the release bills exactly
        what was held, to the cent.
        """
        return sum((d.invoice.retainage_amount or 0)
                   for d in self.draws if d.invoice is not None)

    @property
    def retainage_released(self):
        inv = self.retainage_release_invoice
        return (inv.total or 0) if inv is not None else 0.0

    @property
    def retainage_is_released(self):
        return self.retainage_released_at is not None

    @property
    def all_draws_billed(self):
        return bool(self.draws) and all(d.is_billed for d in self.draws)

    @property
    def all_draws_paid(self):
        return bool(self.draws) and all(d.is_paid for d in self.draws)

    @property
    def can_release_retainage(self):
        """Release is a one-time action, allowed once every draw is PAID and
        there is something held to bill back."""
        return (self.retainage_active
                and not self.retainage_is_released
                and self.all_draws_paid
                and self.retainage_held_to_date > 0)


class ContractDraw(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'), nullable=False, index=True)
    sequence = db.Column(db.Integer, default=0)
    description = db.Column(db.String(200), nullable=False)  # e.g. "Deposit", "Rough-in complete"
    amount = db.Column(db.Float, default=0.0)
    # pending → invoiced → paid (paid is derived from the linked invoice)
    status = db.Column(db.String(20), default='pending', nullable=False, index=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey('invoice.id'), nullable=True, index=True)

    contract = db.relationship('Contract', back_populates='draws')
    invoice = db.relationship('Invoice', backref='contract_draw')
    # Milestone evidence attached to this draw (F5).
    evidence = db.relationship('MilestoneEvidence', back_populates='draw',
                               cascade='all, delete-orphan',
                               order_by='MilestoneEvidence.uploaded_at')

    @property
    def is_billed(self):
        return self.invoice_id is not None

    @property
    def is_paid(self):
        return self.invoice is not None and self.invoice.status == 'paid'

    @property
    def has_evidence(self):
        return len(self.evidence) > 0

    @property
    def evidence_ok(self):
        """Whether this draw satisfies its contract's evidence requirement.

        When evidence is required, at least one attachment is needed before the
        draw can be billed. When it isn't required, nothing blocks billing.
        """
        if self.contract is None or not self.contract.evidence_required:
            return True
        return self.has_evidence


class ContractProposal(db.Model):
    """Links a contract to each approved proposal merged into it.

    The contract still keeps its primary `quote_id` (the first proposal it was
    created from). This table records every proposal rolled into the contract,
    so the signed total and scope can always be traced back to the quotes they
    came from. Purely additive — it changes nothing about how single-proposal
    contracts behave.
    """
    id = db.Column(db.Integer, primary_key=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'),
                            nullable=False, index=True)
    quote_id = db.Column(db.Integer, db.ForeignKey('quote.id'),
                         nullable=False, index=True)
    # Snapshot of the proposal's total when it was merged, so later edits to the
    # quote never silently change the contract's recorded breakdown.
    amount = db.Column(db.Float, default=0.0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint('contract_id', 'quote_id',
                            name='uq_contract_proposal'),
    )

    contract = db.relationship('Contract', back_populates='proposals')
    quote = db.relationship('Quote')


# ── Change Orders (Phase 4) ──

class ChangeOrder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False)

    number = db.Column(db.String(50))
    title = db.Column(db.String(200), nullable=False)
    reason = db.Column(db.Text)                # the cause
    location = db.Column(db.String(250))       # where on the property (F10)
    schedule_impact_days = db.Column(db.Integer)  # +/- days to the schedule (F10)
    status = db.Column(db.String(20), default='draft', nullable=False)
    total = db.Column(db.Float, default=0.0)
    notes = db.Column(db.Text)
    add_as_draw = db.Column(db.Boolean, default=True)

    # Snapshots prove exactly how an approved amendment changed the contract.
    applied_at = db.Column(db.DateTime)
    contract_total_before = db.Column(db.Float)
    contract_total_after = db.Column(db.Float)

    public_token = db.Column(db.String(64), unique=True, nullable=False)
    public_token_expires_at = db.Column(
        db.DateTime,
        default=lambda: datetime.utcnow() + timedelta(days=30),
        nullable=False,
    )
    public_token_revoked_at = db.Column(db.DateTime)

    signature_name = db.Column(db.String(150))
    signature_data = db.Column(db.Text)
    signed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    sent_at = db.Column(db.DateTime)

    contract = db.relationship('Contract', backref='change_orders')
    customer = db.relationship('Customer')
    items = db.relationship(
        'ChangeOrderItem', back_populates='change_order',
        cascade='all, delete-orphan', order_by='ChangeOrderItem.id')
    photos = db.relationship(
        'ChangeOrderPhoto', back_populates='change_order',
        cascade='all, delete-orphan', order_by='ChangeOrderPhoto.uploaded_at')

    def recalculate_total(self):
        self.total = sum((item.line_total or 0) for item in self.items)
        return self.total


class ChangeOrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    change_order_id = db.Column(
        db.Integer, db.ForeignKey('change_order.id'), nullable=False)
    description = db.Column(db.Text, nullable=False)
    quantity = db.Column(db.Float, default=1.0)
    unit_price = db.Column(db.Float, default=0.0)

    change_order = db.relationship('ChangeOrder', back_populates='items')

    @property
    def line_total(self):
        return (self.quantity or 0) * (self.unit_price or 0)


# ── E-signature audit trail (Feature 8) ──

class SignatureEvent(db.Model):
    """Immutable audit record of an e-signature action on a customer-facing
    document (quote or change order). The signature *image* stays on the
    source record; this captures who / what / when / where + intent-to-sign."""
    id = db.Column(db.Integer, primary_key=True)
    doc_type = db.Column(db.String(20), nullable=False, index=True)   # 'quote' | 'change_order'
    doc_id = db.Column(db.Integer, nullable=False, index=True)
    action = db.Column(db.String(20), nullable=False)                 # 'approved' | 'declined'
    signer_name = db.Column(db.String(150))
    signer_ip = db.Column(db.String(64))
    consent_text = db.Column(db.Text)        # exact intent-to-sign wording shown at signing
    decline_reason = db.Column(db.Text)      # nullable; only on declines
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


# ── Contractor's sworn statements (F3) ──

class SwornStatement(db.Model):
    """An Illinois-style contractor's sworn statement for one invoice.

    Lists each subcontractor/supplier with their contract amount, previously
    paid, this payment and balance. One invoice can have several (e.g. a
    corrected version); each later statement on the same contract pre-fills
    from the most recent prior one, with the amounts rolled forward.
    Only used on contracts with sworn statements turned on (F0).
    """
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey('invoice.id'), nullable=False, index=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'), nullable=True, index=True)
    statement_date = db.Column(db.Date, default=date.today)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    invoice = db.relationship('Invoice', backref=db.backref('sworn_statements',
                              cascade='all, delete-orphan'))
    contract = db.relationship('Contract')
    lines = db.relationship('SwornStatementLine', back_populates='statement',
                            cascade='all, delete-orphan',
                            order_by='SwornStatementLine.id')

    @property
    def total_contract(self):
        return sum((ln.contract_amount or 0) for ln in self.lines)

    @property
    def total_previously_paid(self):
        return sum((ln.previously_paid or 0) for ln in self.lines)

    @property
    def total_this_payment(self):
        return sum((ln.this_payment or 0) for ln in self.lines)

    @property
    def total_balance(self):
        return sum(ln.balance for ln in self.lines)


class SwornStatementLine(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sworn_statement_id = db.Column(db.Integer, db.ForeignKey('sworn_statement.id'),
                                   nullable=False, index=True)
    # Optional link to a saved subcontractor/supplier; `name`/`trade` always hold
    # a snapshot so the statement is stable even if the sub record changes.
    subcontractor_id = db.Column(db.Integer, db.ForeignKey('subcontractor.id'), nullable=True)
    name = db.Column(db.String(150))         # sub/supplier name (snapshot or typed)
    trade = db.Column(db.String(80))
    description = db.Column(db.Text)          # work done / material furnished
    contract_amount = db.Column(db.Float, default=0.0)
    previously_paid = db.Column(db.Float, default=0.0)
    this_payment = db.Column(db.Float, default=0.0)

    statement = db.relationship('SwornStatement', back_populates='lines')
    subcontractor = db.relationship('Subcontractor')

    @property
    def balance(self):
        return (self.contract_amount or 0) - (self.previously_paid or 0) - (self.this_payment or 0)

    @property
    def display_name(self):
        return self.name or (self.subcontractor.name if self.subcontractor else '')


# ── Milestone evidence attachments (F5) ──

class MilestoneEvidence(db.Model):
    """A photo, concrete ticket, inspection report or test result attached to a
    contract draw/milestone. The file lives under UPLOAD_FOLDER (a Render Disk
    in production); this row records where it is and what it is."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    draw_id = db.Column(db.Integer, db.ForeignKey('contract_draw.id'),
                        nullable=False, index=True)
    # photo / concrete_ticket / inspection_report / test_result / other
    kind = db.Column(db.String(30), default='photo')
    filename = db.Column(db.String(300), nullable=False)   # stored name under UPLOAD_FOLDER
    original_name = db.Column(db.String(300))              # what the user uploaded
    note = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    draw = db.relationship('ContractDraw', back_populates='evidence')
    user = db.relationship('User')

    @property
    def is_image(self):
        ext = (self.original_name or self.filename or '').rsplit('.', 1)[-1].lower()
        return ext in ('png', 'jpg', 'jpeg', 'gif', 'heic')


# ── Sent-document archive (immutable "this is what I sent" snapshots) ──

class SentDocumentArchive(db.Model):
    """A permanent PDF snapshot taken when a customer-facing document is sent.

    Each send stores the exact PDF on disk, so a later edit or dispute can't
    change what was actually delivered. Multiple rows per document are kept —
    one per send — as a history.
    """
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    doc_type = db.Column(db.String(20), nullable=False, index=True)  # invoice / contract / change_order
    doc_id = db.Column(db.Integer, nullable=False, index=True)
    number = db.Column(db.String(50))          # human number at send time
    label = db.Column(db.String(200))          # e.g. the document title
    filename = db.Column(db.String(300), nullable=False)   # stored under UPLOAD_FOLDER
    archived_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    user = db.relationship('User')


# ── Lot releases (F6) ──

class LotRelease(db.Model):
    """A per-job/property lot-release form (F6). Draft until signed by BOTH the
    contractor and the owner. When a job's contract has lot releases turned on,
    work logging and invoicing on that job are blocked until a release is fully
    signed. Opt-in: jobs on contracts without the toggle are unaffected.
    """
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False, index=True)
    status = db.Column(db.String(20), default='draft', nullable=False, index=True)

    # Property
    address = db.Column(db.String(250))
    pin = db.Column(db.String(60))                 # parcel identification number
    deed_survey_ref = db.Column(db.String(200))
    plan_revision = db.Column(db.String(100))
    # Permit
    permit_number = db.Column(db.String(80))
    permit_status = db.Column(db.String(80))
    # Schedule
    start_date = db.Column(db.Date)
    framing_handoff_date = db.Column(db.Date)
    superintendent = db.Column(db.String(150))
    # Utilities — water + sanitary connections
    water_connection = db.Column(db.Text)          # endpoint, length/size/depth
    sanitary_connection = db.Column(db.Text)
    # Site
    stockpile = db.Column(db.Text)                 # map / capacity
    cut_fill_disposal = db.Column(db.Text)         # quantities
    water_control_plan = db.Column(db.Text)
    # Testing + handoff
    testing_contact = db.Column(db.String(200))
    testing_plan = db.Column(db.Text)
    handoff_reviewer = db.Column(db.String(150))
    deferred_operations = db.Column(db.Text)
    # Pricing
    base_price = db.Column(db.Float, default=0.0)
    signed_changes = db.Column(db.Float, default=0.0)
    notes = db.Column(db.Text)

    # Dual e-signatures. Owner signs via a public link (reusing the quote/CO
    # pattern); the contractor counter-signs in-app. Fully signed only when both
    # are present.
    public_token = db.Column(db.String(64), unique=True)
    public_token_expires_at = db.Column(db.DateTime)
    public_token_revoked_at = db.Column(db.DateTime)
    owner_signature_name = db.Column(db.String(150))
    owner_signature_data = db.Column(db.Text)
    owner_signed_at = db.Column(db.DateTime)
    contractor_signature_name = db.Column(db.String(150))
    contractor_signature_data = db.Column(db.Text)
    contractor_signed_at = db.Column(db.DateTime)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    sent_at = db.Column(db.DateTime)

    project = db.relationship('Project', backref=db.backref(
        'lot_releases', cascade='all, delete-orphan'))

    @property
    def total(self):
        return (self.base_price or 0) + (self.signed_changes or 0)

    @property
    def is_fully_signed(self):
        return self.owner_signed_at is not None and self.contractor_signed_at is not None


# ── Hold-point checklist (F7) ──

HOLD_POINT_GATES = [
    'Before excavation', 'Before footings', 'Before walls',
    'Before backfill', 'Before slab', 'Before framing release',
]


class HoldPoint(db.Model):
    """One gate in a property's hold-point checklist (F7). Gates are ordered and
    sequential: a gate can be passed only once every earlier gate has passed.
    Each gate can link to an existing Inspection for the official result, so the
    Permits & Inspections module stays the single source of inspection truth.
    Opt-in: only jobs on a contract with hold points enabled use these.
    """
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False, index=True)
    sequence = db.Column(db.Integer, default=0, index=True)
    name = db.Column(db.String(80), nullable=False)
    required_items = db.Column(db.Text)
    inspection_id = db.Column(db.Integer, db.ForeignKey('inspection.id'), nullable=True)
    status = db.Column(db.String(20), default='open', nullable=False)  # open / passed
    approved_by = db.Column(db.String(150))
    approved_at = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    project = db.relationship('Project', backref=db.backref(
        'hold_points', cascade='all, delete-orphan', order_by='HoldPoint.sequence'))
    inspection = db.relationship('Inspection')
    photos = db.relationship('HoldPointPhoto', back_populates='hold_point',
                             cascade='all, delete-orphan',
                             order_by='HoldPointPhoto.uploaded_at')

    @property
    def is_passed(self):
        return self.status == 'passed'

    @property
    def is_unlocked(self):
        """A gate is actionable only once all earlier gates have passed."""
        for g in self.project.hold_points:
            if g.sequence < self.sequence and not g.is_passed:
                return False
        return True


class HoldPointPhoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    hold_point_id = db.Column(db.Integer, db.ForeignKey('hold_point.id'),
                              nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)   # stored under UPLOAD_FOLDER
    original_name = db.Column(db.String(300))
    caption = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    hold_point = db.relationship('HoldPoint', back_populates='photos')


# ── Insurance & bond compliance (F8) ──

INSURANCE_COVERAGE_TYPES = [
    'General liability — per occurrence',
    'General liability — aggregate',
    'Automobile liability',
    "Employer's liability",
    "Workers' compensation",
    'Additional insured — ongoing operations',
    'Additional insured — completed operations',
    'Bond',
]


class InsuranceRequirement(db.Model):
    """A required coverage line on a contract (F8). The amount is recorded for
    documentation; automatic compliance is expiration-based (see the routes)."""
    id = db.Column(db.Integer, primary_key=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'),
                            nullable=False, index=True)
    coverage_type = db.Column(db.String(80), nullable=False)
    required_amount = db.Column(db.Float)
    notes = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    contract = db.relationship('Contract', backref=db.backref(
        'insurance_requirements', cascade='all, delete-orphan',
        order_by='InsuranceRequirement.id'))


class ContractSubcontractor(db.Model):
    """Which subcontractors are assigned to a contract (F8). No such link existed
    before; compliance checks only the subs actually on the job."""
    id = db.Column(db.Integer, primary_key=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'),
                            nullable=False, index=True)
    subcontractor_id = db.Column(db.Integer, db.ForeignKey('subcontractor.id'),
                                 nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint('contract_id', 'subcontractor_id',
                            name='uq_contract_subcontractor'),
    )

    contract = db.relationship('Contract', backref=db.backref(
        'sub_links', cascade='all, delete-orphan'))
    subcontractor = db.relationship('Subcontractor')


# ── Unit-rate sheet for extras (F9) ──

UNIT_RATE_DEFAULTS = [
    ('Unsuitable soil removal', '$/bank CY'),
    ('Imported fill', '$/compacted CY'),
    ('Stone', '$/ton'),
    ('Hauling / disposal', '$/load'),
    ('Dewatering', '$/day'),
    ('Standby', '$/crew-equipment hour'),
    ('Remobilization', '$/event'),
]


class UnitRate(db.Model):
    """A unit rate for extra/change work on a contract (F9). Feeds the Exhibit-C
    export and gives change orders a rate to price against."""
    id = db.Column(db.Integer, primary_key=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'),
                            nullable=False, index=True)
    sequence = db.Column(db.Integer, default=0)
    label = db.Column(db.String(120), nullable=False)
    unit = db.Column(db.String(60))          # e.g. "$/bank CY"
    rate = db.Column(db.Float, default=0.0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    contract = db.relationship('Contract', back_populates='unit_rates')


# ── Change-order photos + authorized approvers (F10) ──

class ChangeOrderPhoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    change_order_id = db.Column(db.Integer, db.ForeignKey('change_order.id'),
                                nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)   # under UPLOAD_FOLDER
    original_name = db.Column(db.String(300))
    caption = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    change_order = db.relationship('ChangeOrder', back_populates='photos')


class CustomerApprover(db.Model):
    """A person authorized to approve change orders for a customer (F10),
    e.g. a primary and an alternate."""
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'),
                            nullable=False, index=True)
    name = db.Column(db.String(150), nullable=False)
    role = db.Column(db.String(20), default='primary')   # primary / alternate
    email = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    customer = db.relationship('Customer', back_populates='approvers')


# ── Weekly progress report (F11) ──

class WeeklyReport(db.Model):
    """A per-customer weekly progress report (F11). The data sections (per-
    property stage, work completed, upcoming inspections, open change orders)
    are derived live at preview/PDF time; only the editable narrative persists.
    """
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'),
                            nullable=False, index=True)
    week_start = db.Column(db.Date, nullable=False)
    week_end = db.Column(db.Date, nullable=False)
    summary = db.Column(db.Text)          # editable overview
    delays_issues = db.Column(db.Text)    # editable delays / issues
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    customer = db.relationship('Customer')
    user = db.relationship('User')


# ── Closeout punch list (F12) ──

class PunchItem(db.Model):
    """A punch-list item for a job's closeout (F12)."""
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'),
                           nullable=False, index=True)
    description = db.Column(db.String(400), nullable=False)
    status = db.Column(db.String(20), default='open')   # open / closed
    closed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    project = db.relationship('Project', backref=db.backref(
        'punch_items', cascade='all, delete-orphan',
        order_by='PunchItem.created_at'))


# ── Warranty tracker (F13) ──

class WarrantyCall(db.Model):
    """A warranty call/claim logged against a property (F13)."""
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'),
                           nullable=False, index=True)
    call_date = db.Column(db.Date, default=date.today)
    issue = db.Column(db.Text, nullable=False)
    resolution = db.Column(db.Text)
    status = db.Column(db.String(20), default='open')   # open / resolved
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    project = db.relationship('Project', backref=db.backref(
        'warranty_calls', cascade='all, delete-orphan',
        order_by='WarrantyCall.call_date.desc()'))
    photos = db.relationship('WarrantyCallPhoto', back_populates='call',
                             cascade='all, delete-orphan',
                             order_by='WarrantyCallPhoto.uploaded_at')


class WarrantyCallPhoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    warranty_call_id = db.Column(db.Integer, db.ForeignKey('warranty_call.id'),
                                 nullable=False, index=True)
    filename = db.Column(db.String(300), nullable=False)   # under UPLOAD_FOLDER
    original_name = db.Column(db.String(300))
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    call = db.relationship('WarrantyCall', back_populates='photos')


# ── Cost estimate per lot (F15) ──

ESTIMATE_LINE_CATEGORIES = ['Material', 'Subcontractor', 'Labor', 'Equipment', 'Other']


def _n(x):
    return x or 0


class CostEstimate(db.Model):
    """A takeoff-based cost estimate for a lot/property (F15). Concrete yardage
    is computed from the footing/wall/slab dimensions (with waste); other
    materials, subs, labor and equipment are flexible cost lines. Compared
    against the contract price for a margin %."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False, index=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'), nullable=True)
    name = db.Column(db.String(150), default='Estimate')

    # Takeoff dimensions
    footing_lf = db.Column(db.Float)          # linear feet
    footing_width_in = db.Column(db.Float)
    footing_depth_in = db.Column(db.Float)
    wall_lf = db.Column(db.Float)
    wall_height_ft = db.Column(db.Float)
    wall_thickness_in = db.Column(db.Float)
    slab_area_sf = db.Column(db.Float)
    slab_thickness_in = db.Column(db.Float)
    waste_pct = db.Column(db.Float, default=0.0)
    concrete_per_cy = db.Column(db.Float, default=0.0)

    # Equipment rental spread across lots
    equipment_monthly = db.Column(db.Float, default=0.0)
    equipment_lots = db.Column(db.Integer, default=1)

    # Override the contract price for the margin comparison
    price_override = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    project = db.relationship('Project', backref=db.backref(
        'cost_estimates', cascade='all, delete-orphan'))
    contract = db.relationship('Contract')
    lines = db.relationship('CostEstimateLine', back_populates='estimate',
                            cascade='all, delete-orphan',
                            order_by='CostEstimateLine.id')

    @property
    def footing_cy(self):
        return _n(self.footing_lf) * (_n(self.footing_width_in) / 12) * (_n(self.footing_depth_in) / 12) / 27

    @property
    def wall_cy(self):
        return _n(self.wall_lf) * _n(self.wall_height_ft) * (_n(self.wall_thickness_in) / 12) / 27

    @property
    def slab_cy(self):
        return _n(self.slab_area_sf) * (_n(self.slab_thickness_in) / 12) / 27

    @property
    def concrete_cy(self):
        return (self.footing_cy + self.wall_cy + self.slab_cy) * (1 + _n(self.waste_pct) / 100)

    @property
    def concrete_cost(self):
        return self.concrete_cy * _n(self.concrete_per_cy)

    @property
    def equipment_cost(self):
        lots = self.equipment_lots or 1
        return _n(self.equipment_monthly) / lots if lots else 0.0

    @property
    def lines_total(self):
        return sum(ln.line_total for ln in self.lines)

    @property
    def total_cost(self):
        return self.concrete_cost + self.equipment_cost + self.lines_total

    @property
    def price(self):
        if self.price_override is not None:
            return self.price_override
        return (self.contract.contract_total or 0) if self.contract else 0.0

    @property
    def margin_amount(self):
        return self.price - self.total_cost

    @property
    def margin_pct(self):
        return (self.margin_amount / self.price * 100) if self.price else None


class CostEstimateLine(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    estimate_id = db.Column(db.Integer, db.ForeignKey('cost_estimate.id'),
                            nullable=False, index=True)
    category = db.Column(db.String(30), default='Material')
    description = db.Column(db.String(200), nullable=False)
    quantity = db.Column(db.Float, default=1.0)
    unit_cost = db.Column(db.Float, default=0.0)

    estimate = db.relationship('CostEstimate', back_populates='lines')

    @property
    def line_total(self):
        return _n(self.quantity) * _n(self.unit_cost)
