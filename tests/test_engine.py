import os
import sys
from datetime import date
from decimal import Decimal as D

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ.setdefault("DATABASE_URL", "sqlite://")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from sqlalchemy.orm import sessionmaker

from app.db import Base, make_engine
from app.models import Borrower, Investor, Participation, Transaction
from app.services import nacha, servicing
from app.services.boarding import board_loan


@pytest.fixture
def db():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    yield s
    s.close()


def mk(db, **kw):
    b = Borrower(name="Jane Doe", email="j@example.com")
    db.add(b)
    db.flush()
    args = dict(loan_number="L1", borrower_id=b.id, original_principal="100000", note_rate="0.06",
                term_months=360, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1))
    args.update(kw)
    return board_loan(db, **args)


def test_level_payment():
    assert servicing.level_payment(D("100000"), D("0.06"), 360) == D("599.55")


def test_days360():
    assert servicing.days360(date(2026, 1, 1), date(2026, 2, 1)) == 30
    assert servicing.days360(date(2026, 1, 31), date(2026, 3, 1)) == 31


def test_regular_payment_allocation(db):
    loan = mk(db)
    t = servicing.post(db, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 2, 1))
    assert t.interest == D("500.00")
    assert t.principal == D("99.55")
    assert loan.principal_balance == D("99900.45")
    assert loan.next_due_date == date(2026, 3, 1)


def test_partial_goes_to_suspense_then_applies(db):
    loan = mk(db)
    servicing.post(db, loan, "t", type="payment", amount=D("300"), effective_date=date(2026, 2, 1))
    assert loan.suspense_balance == D("300.00")
    assert loan.next_due_date == date(2026, 2, 1)
    servicing.post(db, loan, "t", type="payment", amount=D("299.55"), effective_date=date(2026, 2, 3))
    assert loan.suspense_balance == 0
    assert loan.next_due_date == date(2026, 3, 1)


def test_excess_to_principal(db):
    loan = mk(db)
    t = servicing.post(db, loan, "t", type="payment", amount=D("1599.55"), effective_date=date(2026, 2, 1))
    assert t.principal == D("1099.55")
    assert loan.next_due_date == date(2026, 3, 1)


def test_late_fee_and_reversal(db):
    loan = mk(db)
    fees = servicing.assess_late_fees(db, loan, date(2026, 2, 20))
    assert len(fees) == 1 and fees[0].amount == D("29.98")
    t = servicing.post(db, loan, "t", type="payment", amount=D("629.53"), effective_date=date(2026, 2, 21))
    assert loan.unpaid_late_fees == 0 and t.late_fee == D("29.98")
    servicing.reverse(db, loan, t, "t", "NSF")
    assert loan.principal_balance == D("100000.00")
    assert loan.unpaid_late_fees == D("29.98")
    assert loan.next_due_date == date(2026, 2, 1)


def test_backdated_payment_reorders(db):
    loan = mk(db)
    servicing.post(db, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 3, 1))
    servicing.post(db, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 2, 1))
    assert loan.next_due_date == date(2026, 4, 1)


def test_payoff(db):
    loan = mk(db, interest_method="actual/365")
    q = servicing.payoff_quote(loan, date(2026, 1, 31))
    assert q["items"]["interest"] == D("493.15")
    servicing.post(db, loan, "t", type="payment", amount=q["total"], effective_date=date(2026, 1, 31), is_payoff=True)
    assert loan.status == "paid_off" and loan.principal_balance == 0 and loan.suspense_balance == 0


def test_interest_only_balloon(db):
    loan = mk(db, amort_type="interest_only", term_months=12, note_rate="0.12", original_principal="50000")
    assert loan.pi_payment == D("500.00")
    sched = servicing.project(loan)
    assert len(sched) == 12 and sched[-1].principal == D("50000.00")


def test_boarded_existing_loan(db):
    loan = mk(db, current_principal="80000", next_due_date=date(2026, 12, 1), interest_paid_to=date(2026, 11, 1))
    t = servicing.post(db, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 12, 1))
    assert t.interest == D("400.00")


def test_draw_increases_principal(db):
    loan = mk(db, interest_method="actual/365")
    servicing.post(db, loan, "t", type="draw", amount=D("10000"), effective_date=date(2026, 1, 16))
    assert loan.principal_balance == D("110000.00")
    inst = servicing.project(loan, 1)[0]
    # 15 days on 100k + 16 days on 110k
    assert inst.interest == D("246.58") + D("289.32")


def test_investor_distribution_and_reversal(db):
    loan = mk(db, servicing_fee_rate="0.01")
    inv = Investor(name="Matrix")
    db.add(inv)
    db.flush()
    db.add(Participation(loan_id=loan.id, investor_id=inv.id, pct=D("1")))
    db.flush()
    db.refresh(loan)
    t = servicing.post(db, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 2, 1))
    from app.models import Distribution
    ds = db.query(Distribution).all()
    assert len(ds) == 1 and ds[0].servicing_fee == D("83.33") and ds[0].net == D("516.22")
    servicing.reverse(db, loan, t, "t", "NSF")
    assert sum(d.net for d in db.query(Distribution)) == 0


def test_nacha_file():
    o = nacha.Originator(immediate_destination="021000021", destination_name="JPMORGAN CHASE",
                         immediate_origin="1123456789", origin_name="EXAMPLE LENDING", company_name="EXAMPLE LENDING",
                         company_id="1123456789", balanced=True, offset_routing="021000021", offset_account="999")
    es = [nacha.Entry("Jane Doe", "011000015", "12345678", "checking", D("599.55"), "debit", "L1"),
          nacha.Entry("Bob Web", "011000015", "555", "savings", D("100"), "debit", "L2", sec_code="WEB")]
    f = nacha.build(o, es, date(2026, 12, 15))
    lines = f.text.splitlines()
    assert all(len(x) == 94 for x in lines) and len(lines) % 10 == 0
    assert f.total_debits == D("699.55") and f.total_credits == D("699.55")
    assert lines[1][50:53] == "PPD"
    assert any(ln.startswith("637") for ln in lines)
    assert nacha.valid_routing("021000021") and not nacha.valid_routing("021000022")


def test_ytd_dollars(db):
    from app.services.documents import ytd
    loan = mk(db)
    servicing.post(db, loan, "t", type="payment", amount=D("599.55"), effective_date=date(2026, 2, 1))
    assert ytd(db, loan.id, 2026)["interest"] == D("500.00")
