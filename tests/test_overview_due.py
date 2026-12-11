"""Loan overview: estimated average-daily-balance bill, interest accrued to date, property column on the list."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.db import SystemSession, company_session
from app.main import app
from app.models import Borrower, Loan, Property
from app.security import hash_password
from app.services import servicing
from app.services.boarding import board_loan
from app.system_models import Company, User


@pytest.fixture
def env():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"ov-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"ov-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Overview Co {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"Overview Co {tag}").one()
        slug, key = comp.slug, comp.db_key
        s.close()
        staff.post("/switch-company", data={"slug": slug})
        yield staff, slug, key, tag


def _adb_loan(key, slug, tag, funded):
    db = company_session(key, slug)
    b = Borrower(name=f"ADB Borrower {tag}", email=f"a-{tag}@example.com")
    db.add(b)
    db.flush()
    first = date(funded.year + (funded.month == 12), funded.month % 12 + 1, 1)
    loan = board_loan(db, loan_number=f"A-{tag}", borrower_id=b.id, original_principal="500000", note_rate="0.10",
                      term_months=12, funding_date=funded, first_payment_date=first, amort_type="interest_only",
                      interest_method="actual/360", billing_method="adb")
    db.add(Property(loan_id=loan.id, street="14 Birch Ln", city="Springfield", state="NJ", zip="07081", primary=True))
    db.commit()
    lid = loan.id
    db.close()
    return lid, first


def test_estimated_bill_and_accrued_interest(env):
    staff, slug, key, tag = env
    today = date.today()
    funded = today - timedelta(days=6) if today.day > 7 else today.replace(day=1)
    lid, first = _adb_loan(key, slug, tag, funded)
    db = company_session(key, slug)
    loan = db.get(Loan, lid)
    billed = servicing.amount_due(loan, first)
    est = servicing.amount_due(loan, first, estimate=True)
    db.close()
    assert billed["total"] == 0  # nothing issued until the month closes
    days = (servicing.month_end(funded) - funded).days + 1
    expected = (Decimal("500000") * Decimal("0.10") * days / 360).quantize(Decimal("0.01"))
    assert est["estimated"] and est["total"] == expected
    page = staff.get(f"/loans/{lid}").text
    assert f"{expected:,}" in page and "Estimate" in page and "(est.)" in page
    accrued = (Decimal("500000") * Decimal("0.10") * (today - funded).days / 360).quantize(Decimal("0.01"))
    assert "Interest accrued to date" in page and f"${accrued:,}" in page
    # the payment box isn't pre-filled with an estimate
    assert 'name="amount" value=""' in page


def test_billing_and_drafts_still_use_issued_bills_only(env):
    staff, slug, key, tag = env
    lid, first = _adb_loan(key, slug, tag, date.today().replace(day=1))
    db = company_session(key, slug)
    loan = db.get(Loan, lid)
    assert servicing.amount_due(loan, first)["total"] == 0
    assert not servicing.amount_due(loan, first)["estimated"]
    db.close()


def test_property_column_and_search(env):
    staff, slug, key, tag = env
    lid, _ = _adb_loan(key, slug, tag, date.today().replace(day=1))
    page = staff.get("/loans").text
    assert ">Property<" in page and "sort=property" in page and "14 Birch Ln, Springfield, NJ 07081" in page
    assert f"A-{tag}" in staff.get("/loans?q=Birch").text
    assert f"A-{tag}" not in staff.get("/loans?q=Nowhere Street").text


def test_borrower_portal_shows_the_estimate_but_never_prefills_it(env):
    staff, slug, key, tag = env
    from app.services import portal_auth as pa
    pa.per_email.reset(), pa.per_ip.reset()
    today = date.today()
    funded = today - timedelta(days=6) if today.day > 7 else today.replace(day=1)
    lid, first = _adb_loan(key, slug, tag, funded)
    db = company_session(key, slug)
    loan = db.get(Loan, lid)
    loan.borrower.portal_password_hash = hash_password("a-good-pass1")
    email = loan.borrower.email
    days = (servicing.month_end(funded) - funded).days + 1
    db.commit()
    db.close()
    expected = (Decimal("500000") * Decimal("0.10") * days / 360).quantize(Decimal("0.01"))
    c = TestClient(app)
    c.get(f"/portal/login?c={slug}")
    page = c.post("/portal/login", data={"email": email, "password": "a-good-pass1"}).text
    assert "Amount due (estimate)" in page and f"${expected:,}" in page and "issued after the month ends" in page
    assert 'name="amount" value=""' in page
