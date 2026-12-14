"""Ending an investor's participation without transferring it to another investor: the house takes it."""
import uuid
from datetime import date
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.db import Base, SystemSession, company_session, make_engine
from app.main import app
from app.models import Distribution, FundingEvent, Investor, Participation, TrustAccount, TrustEntry
from app.models import Borrower
from app.security import hash_password
from app.services import capital, servicing
from app.services.boarding import board_loan
from app.system_models import Company, User


@pytest.fixture
def fdb():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    s.add(TrustAccount(name="Trust", is_default=True))
    s.flush()
    yield s
    s.close()


def _loan(db, n="END-1"):
    b = Borrower(name="End Borrower", email=f"{n.lower()}@example.com")
    db.add(b)
    db.flush()
    return board_loan(db, loan_number=n, borrower_id=b.id, original_principal="100000", note_rate="0.12",
                      term_months=12, amort_type="interest_only", funding_date=date(2026, 1, 1),
                      first_payment_date=date(2026, 2, 1))


def _investor(db, loan, name, amount=None, pct=None, bank=False):
    inv = Investor(name=name, **({"routing": "021000021", "account_enc": "enc", "account_last4": "1234",
                                  "account_type": "checking"} if bank else {}))
    db.add(inv)
    db.flush()
    p = Participation(loan_id=loan.id, investor_id=inv.id, pct=pct,
                      board_amount=amount, balance=amount or D(0))
    db.add(p)
    db.flush()
    db.refresh(loan)
    return inv, p


def _pay(db, loan, day):
    return servicing.post(db, loan, "t", type="payment", amount=D("1000"), effective_date=day)


def _got(db, inv, txn):
    return sum((d.net for d in db.query(Distribution).filter_by(investor_id=inv.id, transaction_id=txn.id)), D(0))


def test_dollar_investor_settled_outside_goes_to_the_house_and_keeps_history(fdb):
    loan = _loan(fdb)
    inv, p = _investor(fdb, loan, "Leaving Investor", amount=D("40000"))
    t1 = _pay(fdb, loan, date(2026, 2, 1))
    before = _got(fdb, inv, t1)
    assert before > 0
    trust_before = fdb.query(TrustEntry).count()
    msg = capital.end_participation(fdb, loan, p, date(2026, 2, 1), "outside", "t")
    assert "went to the house" in msg and "$40,000.00" in msg
    assert p.ended_on == date(2026, 2, 1) and not p.active and p.balance == D("0.00")
    ev = fdb.query(FundingEvent).filter_by(investor_id=inv.id).order_by(FundingEvent.id.desc()).first()
    assert ev.amount == D("-40000.00") and ev.kind == "exit"
    assert fdb.query(TrustEntry).count() == trust_before  # no money moved through LoanServ
    t2 = _pay(fdb, loan, date(2026, 3, 1))
    assert _got(fdb, inv, t1) == before  # history untouched
    assert _got(fdb, inv, t2) == 0  # nothing after they left


def test_dollar_investor_paid_by_check_records_the_return_of_capital(fdb):
    loan = _loan(fdb, "END-2")
    inv, p = _investor(fdb, loan, "Check Investor", amount=D("25000"))
    msg = capital.end_participation(fdb, loan, p, date(2026, 1, 15), "check", "t", reference="1042", notify=False)
    assert "$25,000.00 returned to Check Investor" in msg and p.ended_on == date(2026, 1, 15)
    assert fdb.query(TrustEntry).filter(TrustEntry.amount == D("-25000.00")).count() == 1


def test_dollar_investor_paid_by_ach_is_queued(fdb):
    loan = _loan(fdb, "END-3")
    inv, p = _investor(fdb, loan, "ACH Investor", amount=D("10000"), bank=True)
    msg = capital.end_participation(fdb, loan, p, date(2026, 1, 15), "ach", "t", notify=False)
    assert "queued" in msg and p.ended_on and p.balance == D("0.00")
    with pytest.raises(ValueError, match="already ended"):
        capital.end_participation(fdb, loan, p, date(2026, 1, 15), "ach", "t")


def test_dollar_end_date_must_be_after_the_last_payment_and_not_in_the_future(fdb):
    loan = _loan(fdb, "END-4")
    inv, p = _investor(fdb, loan, "Dated Investor", amount=D("30000"))
    _pay(fdb, loan, date(2026, 3, 1))
    with pytest.raises(ValueError, match="after that date"):
        capital.end_participation(fdb, loan, p, date(2026, 2, 1), "outside", "t")
    with pytest.raises(ValueError, match="future"):
        capital.end_participation(fdb, loan, p, date(2999, 1, 1), "outside", "t")
    with pytest.raises(ValueError, match="how their balance"):
        capital.end_participation(fdb, loan, p, date(2026, 3, 1), "", "t")


def test_percentage_share_stops_on_the_date_even_when_backdated(fdb):
    loan = _loan(fdb, "END-5")
    inv, p = _investor(fdb, loan, "Pct Investor", pct=D("0.25"))
    t1 = _pay(fdb, loan, date(2026, 2, 1))
    t2 = _pay(fdb, loan, date(2026, 3, 1))
    first, second = _got(fdb, inv, t1), _got(fdb, inv, t2)
    assert first > 0 and second > 0
    msg = capital.end_participation(fdb, loan, p, date(2026, 2, 15), "", "t")
    assert "25% share ended on 02/15/2026" in msg
    assert p.balance == D("0.00") and not p.active
    assert _got(fdb, inv, t1) == first  # before the end date: kept
    assert _got(fdb, inv, t2) == 0  # on or after it: reversed to the house
    t3 = _pay(fdb, loan, date(2026, 4, 1))
    assert _got(fdb, inv, t3) == 0


@pytest.fixture
def web():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"ep-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as c:
        c.post("/login", data={"email": f"ep-{tag}@example.com", "password": "pw"})
        c.post("/admin/companies", data={"name": f"End Co {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"End Co {tag}").one()
        key, slug = comp.db_key, comp.slug
        s.close()
        c.post("/switch-company", data={"slug": slug})
        db = company_session(key, slug)
        loan = _loan(db, f"EW-{tag}")
        inv, p = _investor(db, loan, "Web Investor", amount=D("50000"))
        _pay(db, loan, date(2026, 2, 1))
        new_inv = Investor(name="Never Paid")  # joins after the payment, so has no history yet
        db.add(new_inv)
        db.flush()
        p2 = Participation(loan_id=loan.id, investor_id=new_inv.id, board_amount=D("10000"), balance=D("10000"))
        db.add(p2)
        db.commit()
        ids = {"loan": loan.id, "p": p.id, "p2": p2.id, "inv": inv.id}
        db.close()
        yield c, key, slug, ids


def test_end_from_the_investors_tab_then_bring_them_back(web):
    c, key, slug, ids = web
    page = c.get(f"/loans/{ids['loan']}?tab=investors").text
    assert "End participation" in page and f"/participations/{ids['p2']}/delete" in page  # no history: delete
    assert f"/participations/{ids['p']}/delete" not in page  # history: end only
    r = c.post(f"/loans/{ids['loan']}/participations/{ids['p']}/end",
               data={"effective_date": "2026-02-01", "pay_by": "outside"}, follow_redirects=True)
    assert "Web Investor is out of the loan as of 02/01/2026" in r.text
    assert "Past investors" in r.text
    db = company_session(key, slug)
    p = db.get(Participation, ids["p"])
    assert p.ended_on == date(2026, 2, 1) and p.balance == D("0.00")
    db.close()
    inv_page = c.get(f"/investors/{ids['inv']}").text
    assert "Ended 02/01/2026" in inv_page
    # deleting is refused once there's history
    r = c.post(f"/loans/{ids['loan']}/participations/{ids['p']}/delete", follow_redirects=True)
    assert "Use End instead" in r.text
    # they can come back with new dollar funding
    r = c.post(f"/loans/{ids['loan']}/participations",
               data={"investor_id": ids["inv"], "mode": "dollars", "amount": "20000", "effective_date": "2026-02-02"},
               follow_redirects=True)
    assert "Participation added" in r.text
    db = company_session(key, slug)
    p = db.get(Participation, ids["p"])
    assert p.active and p.balance == D("20000.00")
    db.close()
