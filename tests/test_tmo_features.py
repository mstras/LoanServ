import os, sys
from datetime import date
from decimal import Decimal as D
os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from sqlalchemy.orm import sessionmaker
from app.db import Base, make_engine
from app.models import Borrower, Distribution, Investor, Participation, TrustAccount, TrustEntry
from app.services import draws, servicing
from app.services.boarding import board_loan


@pytest.fixture
def db():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    s.add(TrustAccount(name="Loan Servicing Trust", is_default=True))
    s.flush()
    yield s
    s.close()


def adb_loan(db, **kw):
    b = Borrower(name="Flip Co", email="f@example.com"); db.add(b); db.flush()
    args = dict(loan_number="A1", borrower_id=b.id, original_principal="100000", note_rate="0.12",
                term_months=12, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
                amort_type="interest_only", interest_method="actual/360", billing_method="adb",
                commitment=D("150000"))
    args.update(kw)
    return board_loan(db, **args)


def test_adb_bill_and_payment(db):
    loan = adb_loan(db)
    servicing.generate_bills(db, loan, date(2026, 2, 5))
    # Jan: 31 days * 100k * 12% / 360
    assert loan.accrued_interest == D("1033.33")
    assert loan.next_due_date == date(2026, 2, 1)
    servicing.post(db, loan, "t", type="draw", amount=D("20000"), effective_date=date(2026, 2, 15))
    servicing.generate_bills(db, loan, date(2026, 3, 2))
    # Feb: 14 days at 100k + 14 days at 120k
    exp = (D(100000) * 14 + D(120000) * 14) * D("0.12") / 360
    assert loan.accrued_interest == D("1033.33") + exp.quantize(D("0.01"))
    t = servicing.post(db, loan, "t", type="payment", amount=D("1033.33"), effective_date=date(2026, 2, 3))
    assert t.interest == D("1033.33") and loan.next_due_date == date(2026, 3, 1)
    fees = servicing.assess_late_fees(db, loan, date(2026, 3, 20))
    assert len(fees) == 1 and fees[0].amount == (exp * D("0.05")).quantize(D("0.01"))


def test_adb_payoff(db):
    loan = adb_loan(db)
    servicing.generate_bills(db, loan, date(2026, 2, 5))
    q = servicing.payoff_quote(loan, date(2026, 2, 10))
    assert q["items"]["interest"] == D("1033.33") + D("300.00")  # + 9 days unbilled
    servicing.post(db, loan, "t", type="payment", amount=q["total"], effective_date=date(2026, 2, 10), is_payoff=True)
    assert loan.status == "paid_off" and loan.principal_balance == 0 and loan.accrued_interest == 0


def test_dollar_participation_rates_transfer_and_draw(db):
    loan = adb_loan(db)
    a, b = Investor(name="A"), Investor(name="B"); db.add_all([a, b]); db.flush()
    db.add(Participation(loan_id=loan.id, investor_id=a.id, board_amount=D("60000"), lender_rate=D("0.09")))
    db.add(Participation(loan_id=loan.id, investor_id=b.id, board_amount=D("40000"), lender_rate=D("0.10")))
    db.flush(); db.refresh(loan)
    servicing.generate_bills(db, loan, date(2026, 2, 5))
    servicing.post(db, loan, "t", type="payment", amount=D("1033.33"), effective_date=date(2026, 2, 1))
    ds = {d.investor_id: d for d in db.query(Distribution)}
    assert ds[a.id].interest == D("620.00") and ds[a.id].net == D("465.00")  # 9/12 of 620
    assert ds[b.id].interest == D("413.33") and ds[b.id].net == D("344.44")
    draws.transfer(db, loan, a.id, b.id, D("10000"), date(2026, 2, 2), "t")
    bal = {p.investor_id: p.balance for p in loan.participations}
    assert bal == {a.id: D("50000.00"), b.id: D("50000.00")}
    draws.fund(db, loan, D("20000"), date(2026, 2, 3), "t", funding="prorata")
    bal = {p.investor_id: p.balance for p in loan.participations}
    assert bal == {a.id: D("60000.00"), b.id: D("60000.00")} and loan.principal_balance == D("120000.00")
    # trust: payment in, draw out, investor funding in
    amts = sorted(e.amount for e in db.query(TrustEntry))
    assert amts == [D("-20000.00"), D("1033.33"), D("10000.00"), D("10000.00")]
    with pytest.raises(draws.DrawError):
        draws.fund(db, loan, D("40000"), date(2026, 2, 4), "t", funding="house")  # commitment 150k


def test_draw_request_budget(db):
    loan = adb_loan(db)
    draws.add_budget_line(db, loan, "Roof", "", D("15000"))
    draws.add_budget_line(db, loan, "Kitchen", "", D("30000"))
    db.flush(); db.refresh(loan)
    roof, kit = loan.budget_lines
    req = draws.create_request(db, loan, {roof.id: D("15000"), kit.id: D("5000")}, date(2026, 2, 1), "", "t")
    assert req.amount == D("20000.00")
    with pytest.raises(draws.DrawError):
        draws.create_request(db, loan, {roof.id: D("1")}, date(2026, 2, 1), "", "t")
    draws.fund(db, loan, req.amount, date(2026, 2, 2), "t", funding="house", request=req)
    db.refresh(roof)
    assert req.status == "funded" and roof.disbursed == D("15000.00")
    assert draws.holdback(db, loan) == D("30000.00")
