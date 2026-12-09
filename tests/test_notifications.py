import os
import sys
from datetime import date, timedelta
from decimal import Decimal as D

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db import Base, make_engine  # noqa: E402
from app.models import AchEntry, Borrower, Investor, Notification, NotificationRecipient, Participation  # noqa: E402
from app.security import encrypt  # noqa: E402
from app.services import ach, draws, servicing  # noqa: E402
from app.services import notifications as nt  # noqa: E402
from app.services.boarding import board_loan  # noqa: E402
from app.services.common import set_setting  # noqa: E402


@pytest.fixture
def db():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    for k, v in {"nacha_immediate_destination": "021000021", "nacha_immediate_origin": "1234567890",
                 "nacha_company_name": "TEST LENDER", "nacha_company_id": "1234567890"}.items():
        set_setting(s, k, v)
    yield s
    s.close()


def bank(inv):
    inv.routing, inv.account_enc, inv.account_last4, inv.account_type = "021000021", encrypt("99887766"), "7766", "checking"


def setup(db):
    b1 = Borrower(name="Flip Co", email="flip@example.com")
    b2 = Borrower(name="No Email LLC")
    a, z = Investor(name="Fund A", email="a@example.com"), Investor(name="Fund Z")
    bank(a)
    db.add_all([b1, b2, a, z])
    db.flush()
    loans = []
    for n, b in (("N1", b1), ("N2", b2)):
        loan = board_loan(db, loan_number=n, borrower_id=b.id, original_principal="100000", note_rate="0.12",
                          term_months=12, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
                          amort_type="interest_only", interest_method="30/360")
        draws.add_funding(db, loan, a.id, D("60000"), date(2026, 1, 1), "t", lender_rate=D("0.10"))
        draws.add_funding(db, loan, z.id, D("40000"), date(2026, 1, 1), "t", lender_rate=D("0.10"))
        loans.append(loan)
    servicing.post(db, loans[0], "t", type="payment", amount=D("1000"), effective_date=date(2026, 2, 1))
    db.flush()
    return loans, a, z, b1, b2


def test_render_sandbox_and_unknown_fields():
    out = nt.render("Hi {{ name }} {{ missing }}{{ amount|usd }}", {"name": "Ann", "amount": D("1234.5")})
    assert out.strip() == "Hi Ann $1,234.50"
    with pytest.raises(nt.TemplateError):
        nt.check("{% for %}")
    with pytest.raises(Exception):  # sandbox blocks attribute escapes
        nt.render("{{ ''.__class__.__mro__ }}", {})


def test_audiences_and_mass_send(db):
    loans, a, z, b1, b2 = setup(db)
    rows = nt.borrower_audience(db, "active")
    assert {b.name for b, _ in rows} == {"Flip Co", "No Email LLC"}
    rows = nt.borrower_audience(db, "loans", loan_ids=[loans[1].id])
    assert [b.name for b, _ in rows] == ["No Email LLC"]
    assert {i.name for i in nt.investor_audience(db, "selected", investor_ids=[z.id])} == {"Fund Z"}
    assert {i.name for i in nt.investor_audience(db, "active")} == {"Fund A", "Fund Z"}

    base = nt.company_ctx(db)
    recips = [{"borrower": b, "ctx": nt.borrower_ctx(db, b, ls, base)} for b, ls in nt.borrower_audience(db, "active")]
    n = nt.create(db, kind="mass", audience="borrower", subject="Notice for {{ loan_numbers }}",
                  body="{% for l in loans %}{{ l.loan_number }} owes {{ l.amount_due|usd }}{% endfor %}",
                  recipients=recips, actor="t")
    nt.deliver(db, n)
    by = {r.name: r for r in n.recipients}
    assert by["Flip Co"].subject == "Notice for N1"
    assert by["No Email LLC"].status == "no_email"
    assert by["Flip Co"].status in ("sent", "failed")  # no SMTP in tests -> failed or skipped, but attempted
    assert n.status == "done"
    assert [r.subject for r in nt.portal_notices(db, borrower_id=b2.id)] == ["Notice for N2"]
    n.show_in_portal = False
    db.flush()
    assert nt.portal_notices(db, borrower_id=b2.id) == []


def test_deposit_notice_for_distribution_and_capital_return(db):
    loans, a, z, *_ = setup(db)
    # a return of capital queued for ACH on loan N2
    draws.add_funding(db, loans[1], a.id, D("-5000"), date(2026, 2, 10), "t", record_trust=False)
    cap = nt.queue_capital_return(db, loans[1], a, D("5000"), date(2026, 2, 10))
    with pytest.raises(ValueError):
        nt.queue_capital_return(db, loans[1], z, D("100"), date(2026, 2, 10))  # no bank
    assert ach.queued_capital_returns(db) == [cap]

    owed = sum(r["net"] for r in ach.pending_distributions(db) if r["investor"].id == a.id)
    assert owed > 0
    batch = ach.create_credit_batch(db, date(2026, 2, 12), [a.id, z.id], "t", capital_ids=[cap.id])
    assert {e.source for e in batch.entries} == {"distribution", "capital"}
    assert batch.total == owed + D("5000")
    assert "Fund Z" not in batch.content  # no bank info -> skipped

    recips = nt.deposit_recipients(db, batch)
    assert [r["investor"].name for r in recips] == ["Fund A"]
    ctx = recips[0]["ctx"]
    assert ctx["amount"] == batch.total and ctx["method"] == "ACH" and ctx["account_last4"] == "7766"
    kinds = [i["kind"] for i in ctx["items"]]
    assert kinds.count("capital") == 1 and "distribution" in kinds

    n = nt.send_deposit_notices(db, batch, "t", background=False)
    assert batch.notified_at is not None and n.kind == "deposit" and n.ach_batch_id == batch.id
    r = n.recipients[0]
    assert "$5,000.00" in r.body and "7766" in r.body and r.amount == batch.total
    assert nt.portal_notices(db, investor_id=a.id)[0].id == r.id

    # capital entry went into the file
    for e in batch.entries:
        if e.source == "capital":
            assert e.status == "pending"


def test_check_payment_notice(db):
    loans, a, z, *_ = setup(db)
    paid = ach.mark_distributions_paid(db, z.id, date(2026, 2, 5), "t", "CHK 1001")
    assert paid
    n = nt.send_payment_notice(db, z, paid, [(loans[0], D("2500"))], date(2026, 2, 5), "check", "CHK 1001", "t",
                               background=False)
    r = n.recipients[0]
    assert r.status == "no_email"  # Fund Z has no email: portal only
    assert "CHK 1001" in r.body and r.amount == sum(d.net for d in paid) + D("2500")
    assert db.query(NotificationRecipient).count() == 1
    assert db.query(Notification).one().audience_desc.startswith("check payment")


def test_default_templates_seeded_once(db):
    from app.models import NotificationTemplate
    from app.services import email_templates as et
    et.ensure_templates(db)
    et.ensure_templates(db)
    assert db.query(NotificationTemplate).filter_by(system=True).count() == len(et.SYSTEM)
    assert db.query(NotificationTemplate).filter_by(system=False).count() == len(et.STARTERS)
    # a deleted starter stays deleted
    db.delete(db.query(NotificationTemplate).filter_by(name="Office closure").one())
    db.flush()
    et.ensure_templates(db)
    assert db.query(NotificationTemplate).filter_by(name="Office closure").count() == 0


def test_every_automatic_email_renders_with_sample_data(db):
    from app.services import email_templates as et
    et.ensure_templates(db)
    for key in et.SYSTEM:
        t = et.template(db, key)
        ctx = et.sample_context(db, t)
        subject, body = et.render(t.subject, ctx).strip(), et.render(t.body, ctx)
        assert subject and "{{" not in subject and "{{" not in body, key
        assert "Hello " in body, key


def test_edited_system_template_is_used_and_broken_one_falls_back(db):
    from app.services import email_templates as et
    t = et.template(db, "payment_receipt")
    t.subject = "Thanks! {{ amount|usd }} received on {{ loan_number }}"
    t.body = "Got it, {{ name }}."
    ctx = {"name": "Ann", "amount": D("100"), "loan_number": "N1"}  # other fields missing on purpose
    assert et.render_system(db, "payment_receipt", ctx) == ("Thanks! $100.00 received on N1", "Got it, Ann.\n")
    assert et.is_customized(t)
    t.body = "{% if %}"  # broken -> the built-in wording goes out
    subject, body = et.render_system(db, "payment_receipt", ctx)
    assert "We received your payment of $100.00" in body


def test_selected_borrowers_audience(db):
    loans, a, z, b1, b2 = setup(db)
    rows = nt.borrower_audience(db, "selected", borrower_ids=[b2.id])
    assert [(b.name, [l.loan_number for l in ls]) for b, ls in rows] == [("No Email LLC", ["N2"])]
    _ = (Participation, AchEntry, timedelta)
