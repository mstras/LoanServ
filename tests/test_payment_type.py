"""Terms tab: payment type (fully amortizing P&I, P&I with balloon, interest only)."""
import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.db import SystemSession, company_session
from app.main import app
from app.models import AuditLog, Borrower, Loan
from app.security import hash_password
from app.services import servicing
from app.services.boarding import board_loan
from app.system_models import Company, User


@pytest.fixture
def env():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"pt-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"pt-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Terms Co {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"Terms Co {tag}").one()
        slug, key = comp.slug, comp.db_key
        s.close()
        staff.post("/switch-company", data={"slug": slug})
        db = company_session(key, slug)
        b = Borrower(name="Terms Borrower LLC", email=f"t-{tag}@example.com")
        db.add(b)
        db.flush()
        loan = board_loan(db, loan_number=f"T-{tag}", borrower_id=b.id, original_principal="100000",
                          note_rate="0.12", term_months=60, funding_date=date(2026, 1, 1),
                          first_payment_date=date(2026, 2, 1))
        db.commit()
        lid, bid = loan.id, b.id
        db.close()
        yield staff, slug, key, tag, lid, bid


def _loan(key, slug, lid):
    db = company_session(key, slug)
    try:
        return db.get(Loan, lid)
    finally:
        db.close()


def _form(loan, **kw):
    base = {"status": "active", "loan_type": loan.loan_type or "", "note_rate": "12", "interest_method": "30/360",
            "payment_type": loan.payment_type, "term_months": str(loan.term_months),
            "amort_months": str(loan.amort_months), "pi_payment": str(loan.pi_payment),
            "escrow_payment": "0", "maturity_date": loan.maturity_date.isoformat(), "grace_days": "10",
            "late_fee_type": "pct", "late_fee_value": "5", "late_fee_min": "0", "excess_to_principal": "1",
            "prepay_penalty_pct": "0", "prepay_penalty_months": "0", "servicing_fee_rate": "0",
            "billing_method": "scheduled", "commitment": "0", "collateral": "", "notes": ""}
    base.update(kw)
    return base


def test_terms_tab_shows_payment_type(env):
    staff, slug, key, tag, lid, bid = env
    page = staff.get(f"/loans/{lid}?tab=terms").text
    assert 'name="payment_type"' in page and 'value="pi" selected' in page
    assert "P&amp;I — fully amortizing" in page and "P&amp;I with balloon at maturity" in page \
        and "Interest only — balloon at maturity" in page


def test_switch_to_balloon_then_interest_only_then_back(env):
    staff, slug, key, tag, lid, bid = env
    loan = _loan(key, slug, lid)
    full_pi = loan.pi_payment  # 60-month amortization
    balloon_pi = servicing.level_payment(Decimal("100000"), Decimal("0.12"), 360)
    staff.post(f"/loans/{lid}/edit", data=_form(loan, payment_type="balloon", amort_months="360",
                                                pi_payment=str(balloon_pi)))
    loan = _loan(key, slug, lid)
    assert (loan.payment_type, loan.amort_type, loan.amort_months, loan.term_months) == ("balloon", "amortizing", 360, 60)
    page = staff.get(f"/loans/{lid}?tab=terms").text
    assert "Balloon:</b>" in page and "P&amp;I with balloon at maturity" in page
    db = company_session(key, slug)
    sched = servicing.project(db.get(Loan, lid))
    db.close()
    assert sched[-1].due_date == loan.maturity_date and sched[-1].principal > Decimal("90000")  # the balloon
    # interest only
    staff.post(f"/loans/{lid}/edit", data=_form(loan, payment_type="io", pi_payment="1000.00"))
    loan = _loan(key, slug, lid)
    assert loan.payment_type == "io" and loan.amort_type == "interest_only"
    db = company_session(key, slug)
    sched = servicing.project(db.get(Loan, lid))
    db.close()
    assert all(i.principal == 0 for i in sched[:-1]) and sched[-1].principal == Decimal("100000.00")
    # back to fully amortizing: amortization follows the term
    staff.post(f"/loans/{lid}/edit", data=_form(loan, payment_type="pi", pi_payment=str(full_pi)))
    loan = _loan(key, slug, lid)
    assert (loan.payment_type, loan.amort_months) == ("pi", 60)
    db = company_session(key, slug)
    edits = [a.detail for a in db.query(AuditLog).filter(AuditLog.action == "loan.edit")]
    db.close()
    assert any("amort_type" in (e or "") for e in edits)


def test_balloon_needs_a_longer_amortization(env):
    staff, slug, key, tag, lid, bid = env
    loan = _loan(key, slug, lid)
    r = staff.post(f"/loans/{lid}/edit", data=_form(loan, payment_type="balloon", amort_months="60"))
    assert "must be longer than the term" in r.text
    assert _loan(key, slug, lid).payment_type == "pi"
    r = staff.post(f"/loans/{lid}/edit", data=_form(loan, payment_type="nonsense"))
    assert "Choose a payment type." in r.text and "Please fix the highlighted field." in r.text


def test_new_term_moves_maturity(env):
    staff, slug, key, tag, lid, bid = env
    loan = _loan(key, slug, lid)
    staff.post(f"/loans/{lid}/edit", data=_form(loan, term_months="24"))
    loan2 = _loan(key, slug, lid)
    assert loan2.term_months == 24 and loan2.maturity_date == servicing.maturity_for(loan.first_payment_date, 24)
    # an explicit maturity date wins
    staff.post(f"/loans/{lid}/edit", data=_form(loan2, term_months="36", maturity_date="2029-06-01"))
    assert _loan(key, slug, lid).maturity_date == date(2029, 6, 1)


def test_new_loan_form_balloon(env):
    staff, slug, key, tag, lid, bid = env
    assert "P&amp;I with balloon at maturity" in staff.get("/loans/new").text
    data = {"loan_number": f"NB-{tag}", "borrower_id": str(bid), "original_principal": "250000", "note_rate": "10",
            "payment_type": "balloon", "term_months": "24", "amort_months": "300", "interest_method": "30/360",
            "funding_date": "2026-01-01", "first_payment_date": "2026-02-01", "escrow_payment": "0"}
    staff.post("/loans/new", data=data)
    db = company_session(key, slug)
    loan = db.query(Loan).filter(Loan.loan_number == f"NB-{tag}").one()
    assert (loan.payment_type, loan.amort_months, loan.term_months) == ("balloon", 300, 24)
    assert loan.pi_payment == servicing.level_payment(Decimal("250000"), Decimal("0.10"), 300)
    db.close()
    r = staff.post("/loans/new", data={**data, "loan_number": f"NB2-{tag}", "amort_months": "12"})
    assert "must be longer than the term" in r.text
