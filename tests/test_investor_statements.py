import os
import sys
import uuid
from datetime import date
from decimal import Decimal as D

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db import Base, add_missing_columns, make_engine  # noqa: E402
from app.models import Borrower, Investor, InvestorStatement  # noqa: E402
from app.services import draws, investor_statements as ist, servicing  # noqa: E402
from app.services.ach import mark_distributions_paid  # noqa: E402
from app.services.boarding import board_loan  # noqa: E402


@pytest.fixture
def db():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    yield s
    s.close()


def setup_loan(db):
    b = Borrower(name="Flip Co")
    a, z = Investor(name="Fund A", email="a@example.com"), Investor(name="Fund Z")
    db.add_all([b, a, z])
    db.flush()
    loan = board_loan(db, loan_number="S1", borrower_id=b.id, original_principal="100000", note_rate="0.12",
                      term_months=12, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
                      amort_type="interest_only", interest_method="actual/360", billing_method="adb",
                      commitment=D("150000"))
    draws.add_funding(db, loan, a.id, D("60000"), date(2026, 1, 1), "t", lender_rate=D("0.09"))
    draws.add_funding(db, loan, z.id, D("40000"), date(2026, 1, 1), "t", lender_rate=D("0.10"))
    servicing.generate_bills(db, loan, date(2026, 2, 2))
    servicing.post(db, loan, "t", type="payment", amount=loan.accrued_interest, effective_date=date(2026, 2, 1))
    draws.fund(db, loan, D("20000"), date(2026, 2, 15), "t", funding="prorata")
    servicing.post(db, loan, "t", type="payment", amount=D("10000"), effective_date=date(2026, 2, 20))  # curtail
    return loan, a, z


def test_positions_and_statement_figures(db):
    loan, a, z = setup_loan(db)
    assert ist.positions_at(db, a, date(2025, 12, 31)) == {}
    assert ist.positions_at(db, a, date(2026, 1, 31)) == {loan.id: D("60000.00")}
    # Feb: +12,000 pro-rata draw, -6,000 of the 10,000 curtailment (60% share)
    feb = ist.statement_context(db, a, date(2026, 2, 1), date(2026, 2, 28))
    assert feb["opening_total"] == D("60000.00") and feb["closing_total"] == D("66000.00")
    assert feb["funded_total"] == D("12000.00")
    assert feb["totals"]["principal"] == D("6000.00")
    assert feb["owed"] == feb["totals"]["net"] and feb["paid"] == 0
    mark_distributions_paid(db, a.id, date(2026, 3, 5), "t", "CHK 100")
    mar = ist.statement_context(db, a, date(2026, 3, 1), date(2026, 3, 31))
    assert mar["paid"] == feb["totals"]["net"] and mar["owed"] == 0
    assert mar["ytd_taxable"] == feb["totals"]["interest"] - feb["totals"]["servicing_fee"]


def test_batch_run_saves_statements(db, tmp_path, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path)
    loan, a, z = setup_loan(db)
    res = ist.run_batch(db, date(2026, 2, 1), date(2026, 2, 28), send=False)
    assert res["generated"] == 2 and not res["errors"]
    st = db.query(InvestorStatement).filter_by(investor_id=a.id).one()
    assert st.closing == D("66000.00") and open(st.pdf_path, "rb").read(4) == b"%PDF"
    ist.run_batch(db, date(2026, 2, 1), date(2026, 2, 28), send=False)  # re-run replaces, no duplicates
    assert db.query(InvestorStatement).filter_by(investor_id=a.id).count() == 1


def test_additive_migration_adds_new_columns():
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("create table investors (id integer primary key, name varchar(200))"))
        c.execute(text("insert into investors (id, name) values (1, 'Old Investor')"))
    add_missing_columns(eng, Base.metadata)
    cols = {c["name"] for c in inspect(eng).get_columns("investors")}
    assert {"portal_password_hash", "email_statements", "tin_last4"} <= cols
    with eng.connect() as c:
        row = c.execute(text("select email_statements, portal_password_hash from investors")).one()
    assert row[0] in (1, True) and row[1] == ""


def test_investor_portal_flow():
    from fastapi.testclient import TestClient

    from app.db import SystemSession, company_session
    from app.main import app
    from app.security import hash_password
    from app.system_models import Company, User

    tag = uuid.uuid4().hex[:6]
    with TestClient(app) as c:
        s = SystemSession()
        s.add(User(email=f"ip-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
        s.commit()
        s.close()
        c.post("/login", data={"email": f"ip-{tag}@example.com", "password": "pw"})
        c.post("/admin/companies", data={"name": f"IP {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"IP {tag}").one()
        db_key, slug = comp.db_key, comp.slug
        s.close()
        db = company_session(db_key, slug)
        loan, a, z = setup_loan(db)
        a.portal_password_hash = hash_password("investorpass1")
        z.portal_password_hash = hash_password("otherpass123")
        ist.generate(db, z, date(2026, 2, 1), date(2026, 2, 28))
        db.commit()
        z_stmt = db.query(InvestorStatement).filter_by(investor_id=z.id).one().id
        db.close()
    with TestClient(app) as p:
        assert p.get(f"/investor/login?c={slug}").status_code == 200
        r = p.post("/investor/login", data={"email": "a@example.com", "password": "investorpass1"})
        assert "Fund A" in r.text and "S1" in r.text and "Funded balance" in r.text
        assert p.get("/investor/statement.pdf").content[:4] == b"%PDF"
        assert p.get(f"/investor/statements/{z_stmt}.pdf").status_code == 404  # someone else's statement
        p.get("/investor/logout")
        assert p.get("/investor", follow_redirects=False).status_code == 303
