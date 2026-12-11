"""Inline form errors (values kept, sensitive fields dropped) and the payment preview."""
import json
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.db import SystemSession, company_session
from app.main import app
from app.models import Borrower, Loan, Transaction
from app.security import hash_password
from app.services.boarding import board_loan
from app.system_models import Company, User


@pytest.fixture
def env():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"fm-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"fm-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Forms Co {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"Forms Co {tag}").one()
        slug, key = comp.slug, comp.db_key
        s.close()
        staff.post("/switch-company", data={"slug": slug})
        db = company_session(key, slug)
        b = Borrower(name="Form Borrower LLC", email=f"f-{tag}@example.com")
        db.add(b)
        db.flush()
        loan = board_loan(db, loan_number=f"F-{tag}", borrower_id=b.id, original_principal="100000",
                          note_rate="0.12", term_months=60, funding_date=date(2026, 1, 1),
                          first_payment_date=date(2026, 2, 1))
        db.commit()
        lid, bid = loan.id, b.id
        db.close()
        yield staff, slug, key, tag, lid, bid


def _state(html):
    m = re.search(r'<script type="application/json" id="form-state">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else None


def _payments(key, slug, lid):
    db = company_session(key, slug)
    try:
        return db.query(Transaction).filter(Transaction.loan_id == lid, Transaction.type == "payment").count()
    finally:
        db.close()


def test_new_loan_errors_keep_values(env):
    staff, slug, key, tag, lid, bid = env
    r = staff.post("/loans/new", data={"loan_number": "", "borrower_id": str(bid), "original_principal": "abc",
                                       "note_rate": "10", "term_months": "", "collateral": "14 Birch Ln"})
    st = _state(r.text)
    assert "Please fix the highlighted fields." in r.text
    assert set(st["errors"]) >= {"loan_number", "original_principal", "term_months", "funding_date"}
    assert st["values"]["collateral"] == ["14 Birch Ln"] and st["values"]["note_rate"] == ["10"]
    r = staff.post("/loans/new", data={"loan_number": f"F-{tag}", "borrower_id": str(bid)})
    assert "already exists" in json.dumps(_state(r.text))


def test_sensitive_values_are_never_kept(env):
    staff, slug, key, tag, lid, bid = env
    r = staff.post("/settings/backups/password", data={"password": "short", "confirm": "short"})
    st = _state(r.text)
    assert st["errors"] == {"password": "Use at least 10 characters."} and "password" not in st["values"]


def test_borrower_errors_point_at_fields(env):
    staff, slug, key, tag, lid, bid = env
    r = staff.post("/borrowers/save", data={"id": "", "party_type": "individual", "first_name": "Pat",
                                            "last_name": "", "email": "not-an-email", "zip": "123"})
    st = _state(r.text)
    assert set(st["errors"]) == {"last_name", "email", "zip"} and st["values"]["first_name"] == ["Pat"]


def test_payment_preview_saves_nothing(env):
    staff, slug, key, tag, lid, bid = env
    db = company_session(key, slug)
    pi = db.get(Loan, lid).pi_payment
    db.close()
    r = staff.post(f"/loans/{lid}/payment/preview", data={"amount": str(pi), "effective_date": "2026-02-01",
                                                          "method": "check", "reference": "1001"})
    assert r.status_code == 200 and "Review payment" in r.text and "Post payment" in r.text
    assert "Interest" in r.text and "Principal balance" in r.text and "1001" in r.text
    assert _payments(key, slug, lid) == 0  # nothing saved by a preview
    # interest on $100,000 at 12% for a month under 30/360 = $1,000.00
    assert "$1,000.00" in r.text
    # posting from the preview saves it once
    staff.post(f"/loans/{lid}/payment", data={"amount": str(pi), "effective_date": "2026-02-01", "method": "check",
                                              "reference": "1001"})
    assert _payments(key, slug, lid) == 1
    again = staff.post(f"/loans/{lid}/payment/preview", data={"amount": str(pi), "effective_date": "2026-02-01",
                                                              "method": "check"}).text
    assert "already posted" in again


def test_payment_preview_warnings_and_errors(env):
    staff, slug, key, tag, lid, bid = env
    future = (date.today() + timedelta(days=5)).isoformat()
    r = staff.post(f"/loans/{lid}/payment/preview", data={"amount": "10", "effective_date": future}).text
    assert "in the future" in r
    r = staff.post(f"/loans/{lid}/payment/preview", data={"amount": "0", "effective_date": future})
    assert _state(r.text)["errors"] == {"amount": "Enter an amount greater than zero."}
    r = staff.post(f"/loans/{lid}/payment/edit", data={"amount": "123.45", "reference": "77"})
    st = _state(r.text)
    assert st["errors"] == {} and st["values"]["amount"] == ["123.45"] and "Please fix" not in r.text
    assert _payments(key, slug, lid) == 0
    page = staff.get(f"/loans/{lid}").text
    assert "Review payment" in page and f'action="/loans/{lid}/payment/preview"' in page
    assert Decimal("0") == Decimal("0")
