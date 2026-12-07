# migrate_customer_cc_emails.py
# Adds customer.cc_emails so proposals, contracts, invoices, receipts and
# reports can be CC'd to extra addresses (e.g. a second contact). Existing
# customers stay NULL and get no Cc header, exactly as before.
from sqlalchemy import text
from app import app
from extensions import db

STATEMENTS = [
    "ALTER TABLE customer ADD COLUMN IF NOT EXISTS cc_emails text",
]

with app.app_context():
    for stmt in STATEMENTS:
        db.session.execute(text(stmt))
    db.session.commit()
    print("Migration complete: customer.cc_emails ensured.")
