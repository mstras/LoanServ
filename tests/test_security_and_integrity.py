"""Regression tests for security, multi-tenancy, and financial integrity fixes."""
import os
import sys
import uuid
from datetime import date, datetime
from decimal import Decimal as D

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import config  # noqa: E402
from app.companies import create_company  # noqa: E402
from app.db import Base, SystemBase, SystemSession, company_session, make_engine  # noqa: E402
from app.deps import safe_redirect_url  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (AuditLog, Borrower, Distribution, EmailLog, Investor, Loan, Participation, TrustAccount,
                        TrustEntry)  # noqa: E402
from app.routers.reports import _csv_cell  # noqa: E402
from app.security import encrypt, hash_password  # noqa: E402
from app.services import ach, draws, investor_statements as ist, jobs, servicing  # noqa: E402
from app.services.boarding import board_loan  # noqa: E402
from app.services.common import set_setting  # noqa: E402
from app.system_models import Company, Membership, User  # noqa: E402


@pytest.fixture
def db():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    s.add(TrustAccount(name="Trust", is_default=True))
    for k, v in {
        "nacha_immediate_destination": "021000021",
        "nacha_immediate_origin": "1234567890",
        "nacha_company_name": "TEST LENDER",
        "nacha_company_id": "1234567890",
    }.items():
        set_setting(s, k, v)
    s.flush()
    yield s
    s.close()


def _mk_adb_loan(db, **kw):
    b = Borrower(name="ADB Co", email="adb@example.com")
    db.add(b)
    db.flush()
    args = dict(
        loan_number="ADB-1", borrower_id=b.id, original_principal="100000", note_rate="0.12",
        term_months=12, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
        amort_type="interest_only", interest_method="actual/360", billing_method="adb",
        commitment=D("150000"),
    )
    args.update(kw)
    return board_loan(db, **args)


def test_days360_end_of_february():
    assert servicing.days360(date(2025, 2, 28), date(2026, 2, 28)) == 360
    assert servicing.days360(date(2024, 2, 29), date(2025, 2, 28)) == 360


def test_money_supports_large_amounts(db):
    b = Borrower(name="Big Corp")
    db.add(b)
    db.flush()
    loan = board_loan(
        db, loan_number="BIG-1", borrower_id=b.id, original_principal="50000000.00", note_rate="0.06",
        term_months=12, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
    )
    db.commit()
    db.expire_all()
    loaded = db.get(Loan, loan.id)
    assert loaded.original_principal == D("50000000.00")
    assert loaded.principal_balance == D("50000000.00")


def test_adb_amount_due_without_rebuild_on_fresh_session():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng, expire_on_commit=False)

    s1 = Session()
    loan = _mk_adb_loan(s1)
    servicing.generate_bills(s1, loan, date(2026, 2, 5))
    s1.commit()
    lid = loan.id
    s1.close()

    # Fresh session: _bills is NOT populated on the ORM object yet
    s2 = Session()
    fresh = s2.get(Loan, lid)
    assert not hasattr(fresh, "_bills")
    due = servicing.statement_due_date(fresh, date(2026, 2, 5))
    assert due == date(2026, 2, 1)
    assert servicing.amount_due(fresh, due)["total"] == D("1033.33")
    assert ach.regular_amount(fresh, date(2026, 2, 5)) == D("1033.33")
    s2.close()


def test_reverse_guards_prevent_double_reversal(db):
    loan = _mk_adb_loan(db)
    servicing.generate_bills(db, loan, date(2026, 2, 5))
    t = servicing.post(db, loan, "t", type="payment", amount=D("1033.33"), effective_date=date(2026, 2, 2))
    r = servicing.reverse(db, loan, t, "t", "NSF")
    with pytest.raises(ValueError):
        servicing.reverse(db, loan, t, "t", "duplicate")
    with pytest.raises(ValueError):
        servicing.reverse(db, loan, r, "t", "reverse reversal")
    trust_total = sum(e.amount for e in db.query(TrustEntry))
    assert trust_total == D("0.00")


def test_ach_credit_return_resets_distribution_and_reverses_trust(db):
    loan = _mk_adb_loan(db)
    inv = Investor(name="Fund A", email="a@example.com", routing="021000021",
                   account_enc=encrypt("99887766"), account_last4="7766", account_type="checking")
    db.add(inv)
    db.flush()
    draws.add_funding(db, loan, inv.id, D("100000"), date(2026, 1, 1), "t", lender_rate=D("0.10"))
    servicing.generate_bills(db, loan, date(2026, 2, 5))
    servicing.post(db, loan, "t", type="payment", amount=D("1033.33"), effective_date=date(2026, 2, 1))
    batch = ach.create_credit_batch(db, date(2026, 3, 2), [inv.id], "t", as_of=date(2026, 3, 1))
    ach.settle_batch(db, batch, "t")
    with pytest.raises(ValueError):
        ach.settle_batch(db, batch, "t")  # already settled

    entry = batch.entries[0]
    trust_before = sum(e.amount for e in db.query(TrustEntry))
    ach.return_entry(db, entry, "R02", "t")
    assert entry.status == "returned"
    assert all(not d.paid and d.ach_entry_id is None for d in db.query(Distribution))
    trust_after = sum(e.amount for e in db.query(TrustEntry))
    assert trust_after == trust_before + entry.amount


def test_draw_request_cannot_double_fund_and_no_mixed_participation(db):
    loan = _mk_adb_loan(db)
    inv = Investor(name="Pct Inv")
    db.add(inv)
    db.flush()
    db.add(Participation(loan_id=loan.id, investor_id=inv.id, pct=D("0.5")))
    db.flush()
    db.refresh(loan)
    with pytest.raises(draws.DrawError):
        draws.fund(db, loan, D("10000"), date(2026, 2, 1), "t", funding="investor", investor_id=inv.id)

    draws.add_budget_line(db, loan, "Roof", "", D("20000"))
    db.flush()
    db.refresh(loan)
    req = draws.create_request(db, loan, {loan.budget_lines[0].id: D("10000")}, date(2026, 2, 1), "", "t")
    draws.fund(db, loan, req.amount, date(2026, 2, 2), "t", funding="house", request=req)
    with pytest.raises(draws.DrawError):
        draws.fund(db, loan, req.amount, date(2026, 2, 3), "t", funding="house", request=req)


def test_investor_statement_ignores_reversed_draw_and_uses_historical_principal(db):
    loan = _mk_adb_loan(db)
    inv = Investor(name="Fund A")
    db.add(inv)
    db.flush()
    draws.add_funding(db, loan, inv.id, D("60000"), date(2026, 1, 1), "t", lender_rate=D("0.10"))
    t_draw = draws.fund(db, loan, D("20000"), date(2026, 2, 10), "t", funding="investor", investor_id=inv.id)
    servicing.reverse(db, loan, t_draw, "t", "entered in error")
    # Later borrower pays down $50k principal in March
    servicing.post(db, loan, "t", type="payment", amount=D("50000"), effective_date=date(2026, 3, 15))
    feb = ist.statement_context(db, inv, date(2026, 2, 1), date(2026, 2, 28))
    assert feb["opening_total"] == D("60000.00")
    assert feb["funded_total"] == D("0.00")
    assert feb["closing_total"] == D("60000.00")
    # At end of Feb loan principal was 100k, not 50k -> investor share was 60%
    assert feb["rows"][0]["pct"] == D("0.6")


def test_safe_redirect_and_csv_sanitization():
    assert safe_redirect_url("/loans/1") == "/loans/1"
    assert safe_redirect_url("https://evil.example/x") == "/"
    assert safe_redirect_url("//evil.example/x") == "/"
    assert safe_redirect_url("/\\evil.example") == "/"
    assert _csv_cell("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert _csv_cell("+1+1") == "'+1+1"
    assert _csv_cell("-1+1") == "'-1+1"
    assert _csv_cell("-125.50") == "-125.50"


def test_company_db_key_collision_handled(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "COMPANIES_DIR", tmp_path / "companies")
    tag = uuid.uuid4().hex[:6]
    eng = make_engine("sqlite://")
    SystemBase.metadata.create_all(eng)
    sdb = sessionmaker(bind=eng)()
    c1 = create_company(sdb, f"Foo Bar {tag}", slug=f"foo-{tag}")
    c2 = create_company(sdb, f"Foo_Bar {tag}", slug=f"foo_{tag}")
    assert c1.db_key != c2.db_key
    sdb.close()


def test_daily_reminder_deduplication(db):
    b = Borrower(name="Sched Co", email="sched@example.com")
    db.add(b)
    db.flush()
    loan = board_loan(
        db, loan_number="SCH-1", borrower_id=b.id, original_principal="100000", note_rate="0.06",
        term_months=360, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
    )
    today = date(2026, 1, 27)  # 5 days before 2026-02-01
    # First run attempts a reminder
    res1 = jobs.run_daily(db, today=today)
    assert res1["reminders"] == 1
    # Simulate that the reminder was actually sent today -> second run must skip
    db.add(EmailLog(to="sched@example.com", subject="Reminder", kind="payment_reminder", loan_id=loan.id,
                    status="sent", sent_at=datetime(2026, 1, 27, 8, 0, 0)))
    db.flush()
    res2 = jobs.run_daily(db, today=today)
    assert res2["reminders"] == 0


def test_cross_tenant_password_reset_and_portal_security():
    tag = uuid.uuid4().hex[:6]
    with TestClient(app) as c:
        s = SystemSession()
        sa_email = f"sa-{tag}@example.com"
        sa = User(email=sa_email, password_hash=hash_password("pw"), is_superadmin=True)
        s.add(sa)
        s.commit()
        s.close()

        c.post("/login", data={"email": sa_email, "password": "pw"})
        c.post("/admin/companies", data={"name": f"Acme {tag}", "then": "setup"})
        c.post("/admin/companies", data={"name": f"Beta {tag}", "then": "setup"})

        s = SystemSession()
        ca = s.query(Company).filter(Company.name == f"Acme {tag}").one()
        cb = s.query(Company).filter(Company.name == f"Beta {tag}").one()
        # Create adminA in Acme and victimB solely in Beta
        admin_a = User(email=f"admina-{tag}@example.com", password_hash=hash_password("adminpw"))
        victim_b = User(email=f"victimb-{tag}@example.com", password_hash=hash_password("secret-beta-pw"))
        ro_a = User(email=f"roa-{tag}@example.com", password_hash=hash_password("ropw"))
        s.add_all([admin_a, victim_b, ro_a])
        s.flush()
        s.add_all([
            Membership(user_id=admin_a.id, company_id=ca.id, role="admin"),
            Membership(user_id=victim_b.id, company_id=cb.id, role="admin"),
            Membership(user_id=ro_a.id, company_id=ca.id, role="readonly"),
        ])
        s.commit()
        ca_slug, ca_key = ca.slug, ca.db_key
        s.close()

    # Company A admin tries to overwrite victim B's password via /settings/users
    with TestClient(app) as ca_client:
        ca_client.post("/login", data={"email": f"admina-{tag}@example.com", "password": "adminpw"})
        ca_client.post("/settings/users", data={"email": f"victimb-{tag}@example.com",
                                                "password": "hijacked-lantern-orchid", "role": "staff"})
    # Victim B's password must NOT have changed
    with TestClient(app) as vb_client:
        r_bad = vb_client.post("/login", data={"email": f"victimb-{tag}@example.com", "password": "hijacked-lantern-orchid"})
        assert "Invalid email or password" in r_bad.text
        r_ok = vb_client.post("/login", data={"email": f"victimb-{tag}@example.com", "password": "secret-beta-pw"})
        assert "Invalid email or password" not in r_ok.text

    # Read-only user cannot download raw TIN CSV reports; admin can and it is audited
    with TestClient(app) as ro_client:
        ro_client.post("/login", data={"email": f"roa-{tag}@example.com", "password": "ropw"})
        assert ro_client.get("/reports/1098?year=2026&fmt=csv").status_code == 403
        assert ro_client.get("/reports/1099?year=2026&fmt=csv").status_code == 403

    with TestClient(app) as ad_client:
        ad_client.post("/login", data={"email": f"admina-{tag}@example.com", "password": "adminpw"})
        assert ad_client.get("/reports/1098?year=2026&fmt=csv").status_code == 200
    cdb = company_session(ca_key, ca_slug)
    assert cdb.query(AuditLog).filter(AuditLog.action == "report.1098_csv").count() == 1
    cdb.close()

    # Borrower portal wildcard login blocked & portal_enabled enforced
    cdb = company_session(ca_key, ca_slug)
    b = Borrower(name="Portal User", email=f"bor-{tag}@example.com",
                 portal_password_hash=hash_password("borrowerpass1"))
    cdb.add(b)
    cdb.commit()
    cdb.close()

    with TestClient(app) as p:
        p.get(f"/portal/login?c={ca_slug}")
        r_wild = p.post("/portal/login", data={"email": "%", "password": "borrowerpass1"})
        assert "Invalid email or password" in r_wild.text
        r_good = p.post("/portal/login", data={"email": f"bor-{tag}@example.com", "password": "borrowerpass1"})
        assert "Portal User" in r_good.text
        # Disable portal -> active session must get 404
        cdb = company_session(ca_key, ca_slug)
        set_setting(cdb, "portal_enabled", "0")
        cdb.commit()
        cdb.close()
        assert p.get("/portal").status_code == 404
