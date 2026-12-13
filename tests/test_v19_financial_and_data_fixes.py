"""Regression tests for v1.9 financial logic and data integrity fixes (C3-C6, H1, H4-H9, M1-M3, M6)."""
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy.orm import sessionmaker

from app.db import Base, make_engine
from app.models import Borrower, Distribution, FundingEvent, Investor, Participation, TrustEntry
from app.services import ach, capital, documents, draws, servicing
from app.services.boarding import board_loan


@pytest.fixture
def fdb():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    yield s
    s.close()


def _mk_loan(db, **kw):
    b = Borrower(name="Fin Borrower", email="fin@example.com")
    db.add(b)
    db.flush()
    args = dict(loan_number="FIN-1", borrower_id=b.id, original_principal="100000", note_rate="0.12",
                term_months=12, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1))
    args.update(kw)
    return board_loan(db, **args)


def test_c3_adb_post_maturity_bills_do_not_duplicate_balloon_principal(fdb):
    loan = _mk_loan(fdb, billing_method="adb", amort_type="interest_only", interest_method="actual/360",
                    term_months=2, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1))
    # Maturity is 2026-03-01; generate bills through June 2026 (3 post-maturity bills)
    servicing.generate_bills(fdb, loan, date(2026, 6, 5))
    ad = servicing.amount_due(loan, date(2026, 6, 1))
    # Principal must appear only once (~$100k + 5 months interest, never $300k+)
    assert D("100000") < ad["total"] < D("110000")
    # Late fee on post-maturity bill must be based on monthly interest, not 5% of $100k principal
    fees = servicing.assess_late_fees(fdb, loan, date(2026, 6, 15))
    assert fees and all(f.amount < D("100") for f in fees)


def test_c4_curtailment_does_not_mark_paid_off_with_unbilled_adb_interest_or_penalty(fdb):
    # ADB mid-month curtailment leaves adb_accum > 0 and must stay active until final interest is settled
    adb_loan = _mk_loan(fdb, loan_number="ADB-C4", billing_method="adb", amort_type="interest_only",
                        interest_method="actual/360", prepay_penalty_pct="0.02", prepay_penalty_months=6)
    servicing.post(fdb, adb_loan, "t", type="payment", amount=D("100000"), effective_date=date(2026, 1, 20))
    assert adb_loan.status == "active"
    assert adb_loan.adb_accum > 0
    assert adb_loan.unpaid_fees == D("2000.00")


def test_h1_short_payoff_with_negative_escrow_preserves_remaining_advance(fdb):
    loan = _mk_loan(fdb, loan_number="ESC-H1")
    servicing.post(fdb, loan, "t", type="escrow_disbursement", amount=D("500"), effective_date=date(2026, 1, 10))
    assert loan.escrow_balance == D("-500.00")
    t = servicing.post(fdb, loan, "t", type="payment", amount=D("200"), effective_date=date(2026, 1, 15), is_payoff=True)
    assert t.escrow == D("200.00")
    assert loan.escrow_balance == D("-300.00")
    assert loan.status == "active"


def test_m1_jan31_early_payment_partial_waterfall_and_reopened_late_fee(fdb):
    # Jan 31 early payment for Mar 1 due date must pay Mar 1 installment, not curtail principal
    loan = _mk_loan(fdb, loan_number="JAN31-M1", note_rate="0.06", term_months=360,
                    funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1))
    servicing.post(fdb, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 1, 20))
    assert loan.next_due_date == date(2026, 3, 1)
    t2 = servicing.post(fdb, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 1, 31))
    assert t2.installments == 1 and loan.next_due_date == date(2026, 4, 1)

    # Partial payment when an installment is overdue goes to suspense, not fees first
    l2 = _mk_loan(fdb, loan_number="PART-M1", note_rate="0.06", term_months=360)
    servicing.post(fdb, l2, "t", type="fee", amount=D("50"), effective_date=date(2026, 2, 2))
    t_part = servicing.post(fdb, l2, "t", type="payment", amount=D("100"), effective_date=date(2026, 2, 5))
    assert t_part.fees == D("0.00") and l2.suspense_balance == D("100.00") and l2.unpaid_fees == D("50.00")

    # Reopened Feb 1 period after Mar 1 late fee still gets its late fee assessed
    l3 = _mk_loan(fdb, loan_number="REOPEN-M1", note_rate="0.06", term_months=360)
    t_feb = servicing.post(fdb, l3, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 2, 1))
    f_mar = servicing.assess_late_fees(fdb, l3, date(2026, 3, 20))
    assert len(f_mar) == 1 and f_mar[0].due_date == date(2026, 3, 1)
    servicing.reverse(fdb, l3, t_feb, "t", "NSF")
    f_feb = servicing.assess_late_fees(fdb, l3, date(2026, 3, 25))
    assert any(f.due_date == date(2026, 2, 1) for f in f_feb)


def test_m2_payoff_quote_before_accrual_from_never_negative_interest(fdb):
    loan = _mk_loan(fdb, loan_number="NEG-M2", note_rate="0.06", term_months=360)
    servicing.post(fdb, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 1, 15))
    assert loan.accrual_from == date(2026, 2, 1)
    q = servicing.payoff_quote(loan, date(2026, 1, 20))
    assert q["items"]["interest"] >= D("0.00")
