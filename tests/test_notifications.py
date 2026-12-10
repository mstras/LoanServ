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


def test_investor_bank_change_review_and_immediate(db):
    from app.security import decrypt
    from app.services import bank
    loans, a, z, *_ = setup(db)
    with pytest.raises(ValueError):
        bank.clean("123456789", "12345678")  # bad checksum
    with pytest.raises(ValueError):
        bank.clean("021000021", "12345678", "12345679")  # mismatch
    r, acct = bank.clean("011000015", "5550001234", "5550001234")
    assert bank.investor_portal_change(db, a, r, acct, "savings", "1.2.3.4") == "pending"
    assert a.account_last4 == "7766" and a.pending_last4 == "1234"  # old account still used
    bank.approve_pending(db, a, "staff")
    assert a.routing == "011000015" and decrypt(a.account_enc) == "5550001234" and a.account_type == "savings"
    assert not a.pending_account_enc and a.bank_updated_by == "staff"
    set_setting(db, "investor_bank_changes", "immediate")
    assert bank.investor_portal_change(db, z, r, "999988887", "checking", "ip") == "applied"
    assert z.account_last4 == "8887"
    set_setting(db, "investor_bank_changes", "off")
    with pytest.raises(ValueError):
        bank.investor_portal_change(db, z, r, acct, "checking", "ip")


def test_borrower_portal_account_and_autopay(db):
    from app.models import AchAuthorization
    from app.services import bank
    loans, a, z, b1, b2 = setup(db)
    old = AchAuthorization(loan_id=loans[0].id, account_name="x", routing="021000021", account_enc=encrypt("1"),
                           account_last4="0001", recurring=True, draft_day=1)
    db.add(old)
    db.flush()
    r, acct = bank.clean("011000015", "4440001111", "4440001111")
    new = bank.add_borrower_account(db, b1, [loans[0]], name="Flip Co", routing=r, account=acct,
                                    account_type="checking", autopay=True, draft_day=31, ip="ip")
    assert not old.active and new[0].recurring and new[0].draft_day == 28 and new[0].sec_code == "WEB"
    bank.remove_borrower_account(db, b1, new[0])
    assert not new[0].active
    with pytest.raises(ValueError):
        bank.add_borrower_account(db, b1, [], name="", routing=r, account=acct, account_type="checking",
                                  autopay=False, draft_day=1, ip="")


def test_distribution_schedules():
    from app.services.schedule import last_closed, next_payable
    d = date(2026, 12, 9)  # a Wednesday
    assert last_closed("daily", d) == d
    assert last_closed("weekly", d) == date(2026, 12, 6)
    assert last_closed("semimonthly", d) == date(2026, 11, 30)
    assert last_closed("semimonthly", date(2026, 12, 16)) == date(2026, 12, 15)
    assert last_closed("monthly", d) == date(2026, 11, 30)
    assert last_closed("monthly", date(2027, 1, 1)) == date(2026, 12, 31)
    assert last_closed("quarterly", d) == date(2026, 9, 30)
    assert last_closed("semiannual", d) == date(2026, 6, 30)
    assert last_closed("annual", d) == date(2025, 12, 31)
    assert next_payable("quarterly", d) == date(2027, 1, 1)
    assert next_payable("weekly", d) == date(2026, 12, 14)
    assert next_payable("semimonthly", d) == date(2026, 12, 16)


def test_pending_distributions_follow_schedule(db):
    loans, a, z, *_ = setup(db)  # one payment on 2026-02-01
    servicing.post(db, loans[0], "t", type="payment", amount=D("1000"), effective_date=date(2026, 3, 1))
    db.flush()
    a.distribution_frequency = "quarterly"
    z.distribution_frequency = "monthly"
    as_of = date(2026, 3, 15)
    rows = {r["investor"].name: r for r in ach.pending_distributions(db, as_of)}
    # quarterly: Q1 hasn't closed, so everything is held
    assert rows["Fund A"]["net"] == 0 and rows["Fund A"]["held_net"] > 0
    assert rows["Fund A"]["next_date"] == date(2026, 4, 1)
    # monthly: February's distribution is due, March's is held
    assert {d.effective_date for d in rows["Fund Z"]["dists"]} == {date(2026, 2, 1)}
    assert {d.effective_date for d in rows["Fund Z"]["held"]} == {date(2026, 3, 1)}
    with pytest.raises(Exception):  # nothing due for A
        ach.create_credit_batch(db, date(2026, 3, 16), [a.id], "t", as_of=as_of)
    b = ach.create_credit_batch(db, date(2026, 3, 16), [a.id], "t", as_of=as_of, pay_early=[a.id])
    assert b.total == rows["Fund A"]["held_net"]
    paid = ach.mark_distributions_paid(db, z.id, as_of, "t", "CHK", as_of=as_of)
    assert {d.effective_date for d in paid} == {date(2026, 2, 1)}
    assert all(not d.paid for d in rows["Fund Z"]["held"])


def test_payoff_request_flow(db, tmp_path, monkeypatch):
    from app import config
    from app.services import requests as rq
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path)
    monkeypatch.setattr(config, "company_storage", lambda *a, **k: tmp_path / "co")
    loans, a, z, b1, b2 = setup(db)
    good = date.today() + timedelta(days=10)
    r = rq.create_payoff(db, b1, loans[0], good, "Refinance", contact_name="Title Co", contact_email="close@title.example")
    with pytest.raises(ValueError):  # one open payoff request per loan
        rq.create_payoff(db, b1, loans[0], good, "Refinance")
    with pytest.raises(ValueError):  # not their loan
        rq.create_payoff(db, b1, loans[1], good, "Refinance")
    assert rq.open_count(db) == 1
    rq.complete_payoff(db, r, good, "staff")
    assert r.status == "completed" and r.result_amount > 0 and rq.document(r) and rq.document(r).read_bytes()[:4] == b"%PDF"
    assert rq.open_count(db) == 0


def test_capital_return_request_flow(db):
    from app.services import requests as rq
    loans, a, z, *_ = setup(db)
    with pytest.raises(ValueError):  # Fund Z has no bank for ACH
        rq.create_capital_return(db, z, None, None, "ach", None)
    with pytest.raises(ValueError):  # more than funded
        rq.create_capital_return(db, a, loans[0], D("999999"), "ach", None)
    r = rq.create_capital_return(db, a, loans[0], D("10000"), "ach", None)
    p = next(p for p in a.participations if p.loan_id == loans[0].id)
    before = p.balance
    rq.complete_capital_return(db, r, {p.id: D("10000")}, date.today(), "ach", "staff")
    assert r.status == "completed" and r.result_amount == D("10000")
    assert p.balance == before - D("10000")
    assert [e.amount for e in ach.queued_capital_returns(db)] == [D("10000")]
    r2 = rq.create_capital_return(db, z, None, None, "check", None)
    rq.decline(db, r2, "Loan is in construction", "staff")
    assert r2.status == "declined" and r2.response


def test_lockup_blocks_return_requests(db):
    from app.services import requests as rq
    loans, a, z, *_ = setup(db)
    pa = {p.loan_id: p for p in a.participations}
    pa[loans[0].id].locked_until = date.today() + timedelta(days=90)
    db.flush()
    with pytest.raises(ValueError, match="can't be requested until"):
        rq.create_capital_return(db, a, loans[0], D("1000"), "ach", None)
    assert [p.loan_id for p in rq.positions(a, include_locked=False)] == [loans[1].id]
    with pytest.raises(ValueError, match="available to request"):  # all-positions request capped at unlocked funds
        rq.create_capital_return(db, a, None, pa[loans[0].id].balance + pa[loans[1].id].balance, "ach", None)
    r = rq.create_capital_return(db, a, None, D("1000"), "ach", None)  # the unlocked loan is fine
    assert r.id
    pa[loans[1].id].locked_until = date.today() + timedelta(days=30)
    db.flush()
    with pytest.raises(ValueError, match="first becomes available"):
        rq.create_capital_return(db, a, None, None, "ach", None)
    pa[loans[0].id].locked_until = date.today()  # lock-up ends today -> allowed
    db.flush()
    assert not pa[loans[0].id].is_locked()


def test_logo_upload_rules(tmp_path, monkeypatch):
    from app import config
    from app.services import branding
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    assert branding.save("acme", "logo", png) == "png"
    assert branding.find("acme", "logo").name == "logo.png"
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
    assert branding.save("acme", "logo", svg) == "svg"
    assert branding.find("acme", "logo").name == "logo.svg"  # replaces the png
    assert not (tmp_path / "acme" / "branding" / "logo.png").exists()
    with pytest.raises(ValueError):
        branding.save("acme", "logo", b'<svg onload="alert(1)"></svg>')
    with pytest.raises(ValueError):
        branding.save("acme", "logo", b"GIF89a....")
    with pytest.raises(ValueError):
        branding.save("acme", "logo", png + b"0" * branding.MAX_BYTES)
    assert branding.find("../etc", "logo") is None and branding.find("acme", "passwd") is None
    ctx = branding.context("acme", {"logo_version": "7", "company_name": "Acme"})
    assert ctx["logo"] == "/branding/acme/logo?v=7" and ctx["logo_dark"] == "" and not ctx["show_name"]
    branding.remove("acme", "logo")
    assert branding.context("acme", {})["show_name"]


def test_party_fields(db):
    from app.models import Borrower, Investor
    from app.services.parties import apply_form, norm_state, party_ctx, split_name
    assert split_name("Smith, John A. Jr.") == ("John", "A.", "Smith", "Jr.")
    assert split_name("Robert Jones III") == ("Robert", "", "Jones", "III")
    assert norm_state("new jersey") == "NJ" and norm_state("n.j.") == "NJ"
    b = Borrower(name="")
    assert apply_form(b, {"party_type": "individual", "first_name": "Ann", "last_name": "Lee", "suffix": "Jr.",
                          "state": "ny", "zip": "10001", "email": "ANN@Example.com"}) == []
    assert (b.name, b.state, b.email) == ("Ann Lee Jr.", "NY", "ann@example.com")
    e = Investor(name="")
    assert apply_form(e, {"party_type": "entity", "entity_name": "Oak Fund LP", "entity_type": "Limited partnership",
                          "formation_state": "Delaware", "first_name": "Sam", "last_name": "Ray"}) == []
    assert (e.name, e.formation_state, e.greeting_name) == ("Oak Fund LP", "DE", "Sam")
    assert party_ctx(e)["contact_name"] == "Sam Ray"
    bad = Borrower(name="")
    assert len(apply_form(bad, {"party_type": "individual", "first_name": "X", "state": "ZZ", "zip": "12",
                                "email": "nope"})) == 4
    # records created with only a name get split on insert; a plain "name" form still works
    db.add(Borrower(name="Northgate Renovations LLC"))
    db.add(Borrower(name="Pat Q. Doe"))
    db.flush()
    rows = {x.name: x for x in db.query(Borrower)}
    assert rows["Northgate Renovations LLC"].party_type == "entity"
    assert (rows["Pat Q. Doe"].first_name, rows["Pat Q. Doe"].last_name) == ("Pat", "Doe")
    old = Borrower(name="")
    assert apply_form(old, {"name": "Lee Holdings LLC", "email": ""}) == [] and old.entity_name == "Lee Holdings LLC"


def test_greeting_upgrade_leaves_edited_templates(db):
    from app.models import NotificationTemplate
    from app.services import email_templates as et
    et.ensure_templates(db)
    stock = et.template(db, "payment_receipt")
    edited = et.template(db, "late_notice")
    stock.body = et._legacy(stock.body)  # as stored by 1.3.0
    edited.body = "Hello {{ name }},\nPay up.\n"
    db.flush()
    et.upgrade_greetings(db)
    assert "Hello {{ first_name }}," in stock.body
    assert edited.body == "Hello {{ name }},\nPay up.\n"
    assert db.query(NotificationTemplate).count() > 0


def test_late_charge_share_is_dated(db):
    from app.models import Distribution
    from app.services.investors import late_share_on, late_share_schedule, sync_distributions
    loans, a, z, *_ = setup(db)
    loan = loans[1]  # A 60% / Z 40%
    early = servicing.post(db, loan, "t", type="payment", amount=D("1000"), effective_date=date(2026, 2, 1))
    late = servicing.post(db, loan, "t", type="payment", amount=D("1000"), effective_date=date(2026, 4, 15))
    set_setting(db, "investor_late_charge_share", "2026-04-01:50")
    sched = late_share_schedule(db)
    assert late_share_on(sched, date(2026, 3, 31)) == 0 and late_share_on(sched, date(2026, 4, 1)) == D("0.5")
    early.late_fee = late.late_fee = D("100")  # as if each payment had collected a $100 late charge
    db.flush()
    sync_distributions(db, loan)
    other = {}
    for d in db.query(Distribution).filter(Distribution.loan_id == loan.id):
        k = (d.transaction_id, d.investor_id)
        other[k] = other.get(k, D(0)) + d.other
    assert other.get((early.id, a.id), D(0)) == 0  # before the share started
    assert other[(late.id, a.id)] == D("30.00") and other[(late.id, z.id)] == D("20.00")  # 50% of $100 by share


def test_payoff_statement_context(db):
    from app.services.documents import parse_charges, payoff_context, payoff_letter_pdf
    loans, *_ = setup(db)
    assert parse_charges("Payoff fee | 50\nbad line\nRecording | $1,130.00\nZero | 0") == [
        {"description": "Payoff fee", "amount": D("50.00")}, {"description": "Recording", "amount": D("1130.00")}]
    set_setting(db, "payoff_charges", "Payoff fee | 50")
    set_setting(db, "payoff_valid_days", "15")
    loan = loans[0]
    servicing.rebuild(db, loan)
    day = date(2026, 3, 20)
    pc = payoff_context(db, loan, day, extra=[{"description": "Wire fee", "amount": D("25")}])
    q = servicing.payoff_quote(loan, day)
    assert pc["total"] == q["total"] + D("75")
    assert pc["interest_new"] + pc["interest_prior"] == q["items"]["interest"]
    assert pc["expires"] == date(2026, 4, 4)
    assert any("Make funds payable to" in t for t in pc["terms"])
    assert payoff_letter_pdf(db, loan, day)[:4] == b"%PDF"
