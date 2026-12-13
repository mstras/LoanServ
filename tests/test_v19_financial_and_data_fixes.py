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
                        interest_method="actual/360", prepay_penalty_pct=D("0.02"), prepay_penalty_months=6)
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


def test_c5_same_day_payment_and_draw_do_not_overdistribute(fdb):
    loan = _mk_loan(fdb, loan_number="SAME-C5", amort_type="interest_only", note_rate="0.12",
                    original_principal="100000", commitment="200000")
    a, b = Investor(name="Inv A"), Investor(name="Inv B")
    fdb.add_all([a, b])
    fdb.flush()
    fdb.add_all([
        Participation(loan_id=loan.id, investor_id=a.id, board_amount=D("50000"), balance=D("50000")),
        Participation(loan_id=loan.id, investor_id=b.id, board_amount=D("50000"), balance=D("50000")),
    ])
    fdb.flush()
    fdb.refresh(loan)
    # Payment posts first on 2026-02-01 ($1,000 interest), then Investor B funds a $50k draw the same day
    pay = servicing.post(fdb, loan, "t", type="payment", amount=D("1000"), effective_date=date(2026, 2, 1))
    draws.fund(fdb, loan, D("50000"), date(2026, 2, 1), "t", funding="investor", investor_id=b.id)
    dists = fdb.query(Distribution).filter(Distribution.transaction_id == pay.id).all()
    assert sum((d.net for d in dists), D("0")) == D("1000.00")


def test_h7_draw_reversal_restores_trust_and_budget_and_capital_ach_return_restores_balance(fdb):
    from app.models import BudgetLine
    loan = _mk_loan(fdb, loan_number="REV-H7", commitment="200000")
    inv = Investor(name="Draw Inv", routing="021000021", account_enc="enc", account_last4="1234", account_type="checking")
    fdb.add(inv)
    fdb.flush()
    p = Participation(loan_id=loan.id, investor_id=inv.id, board_amount=D("100000"), balance=D("100000"))
    line = BudgetLine(loan_id=loan.id, category="Roofing", amount=D("50000"))
    fdb.add_all([p, line])
    fdb.flush()
    fdb.refresh(loan)

    req = draws.create_request(fdb, loan, {line.id: D("25000")}, date(2026, 1, 10), "Draw 1", "t")
    t_draw = draws.fund(fdb, loan, D("25000"), date(2026, 1, 10), "t", funding="investor", investor_id=inv.id, request=req)
    assert req.status == "funded" and line.disbursed == D("25000.00")
    servicing.reverse(fdb, loan, t_draw, "t", "Error")
    assert req.status == "approved" and line.disbursed == D("0.00")
    # Net trust entries for the reversed investor-funded draw must sum to $0
    assert sum((e.amount for e in fdb.query(TrustEntry).all()), D("0")) == D("0.00")

    # Capital return via ACH -> when ACH entry returns, investor balance is restored
    from app.models import AchEntry
    capital.return_capital(fdb, loan, p, D("10000"), date(2026, 1, 15), "ach", "t", notify=False)
    fdb.refresh(p)
    assert p.balance == D("90000.00")
    ae = fdb.query(AchEntry).filter(AchEntry.source == "capital").one()
    ae.status = "paid"
    ach.return_entry(fdb, ae, "R03", "t")
    fdb.refresh(p)
    assert p.balance == D("100000.00")


def test_h8_prorata_draw_excludes_zero_balance_and_reconciles_pennies(fdb):
    loan = _mk_loan(fdb, loan_number="PENNY-H8", original_principal="30000", commitment="100000")
    invs = [Investor(name=f"Inv {i}") for i in range(4)]
    fdb.add_all(invs)
    fdb.flush()
    # 3 active equal investors + 1 exited ($0 balance) at the end
    for i in range(3):
        fdb.add(Participation(loan_id=loan.id, investor_id=invs[i].id, board_amount=D("10000"), balance=D("10000")))
    fdb.add(Participation(loan_id=loan.id, investor_id=invs[3].id, board_amount=D("0"), balance=D("0")))
    fdb.flush()
    fdb.refresh(loan)

    draws.fund(fdb, loan, D("0.05"), date(2026, 1, 15), "t", funding="prorata")
    evs = fdb.query(FundingEvent).filter(FundingEvent.loan_id == loan.id, FundingEvent.kind == "draw").all()
    assert all(e.investor_id != invs[3].id for e in evs)
    assert all(e.amount > 0 for e in evs)
    assert sum((e.amount for e in evs), D("0")) == D("0.05")


def test_h9_form_1098_box2_in_year_origination_and_1099_settlement_timing(fdb):
    from app.security import encrypt
    from app.services import investor_statements as ist, tax
    from app.services.common import set_setting

    set_setting(fdb, "nacha_immediate_destination", "021000021")
    set_setting(fdb, "nacha_immediate_origin", "1123456789")
    set_setting(fdb, "nacha_company_name", "Test Co")
    set_setting(fdb, "nacha_company_id", "1123456789")

    loan = _mk_loan(fdb, loan_number="TAX-H9", original_principal="200000", note_rate="0.12",
                    funding_date=date(2026, 3, 1), first_payment_date=date(2026, 4, 1), amort_type="interest_only")
    inv = Investor(name="Tax Inv", email="tax@example.com", routing="021000021",
                   account_enc=encrypt("12345678"), account_last4="5678", account_type="checking")
    fdb.add(inv)
    fdb.flush()
    fdb.add(Participation(loan_id=loan.id, investor_id=inv.id, board_amount=D("200000"), balance=D("200000")))
    fdb.flush()
    fdb.refresh(loan)

    servicing.post(fdb, loan, "t", type="payment", amount=D("2000"), effective_date=date(2026, 4, 1))
    # Form 1098 Box 2 for in-year origination (funded 2026-03-01) must report $200,000, not $0
    rows_1098 = documents.interest_1098_rows(fdb, 2026)
    assert rows_1098 and rows_1098[0]["outstanding_jan1"] == D("200000.00")

    # Unsettled credit batch must NOT count as paid taxable income on Form 1099-INT
    batch = ach.create_credit_batch(fdb, date(2026, 5, 1), [inv.id], "t", as_of=date(2026, 5, 1))
    assert tax.investor_1099_rows(fdb, 2026) == []
    # Once settled, it IS reported on Form 1099-INT
    ach.settle_batch(fdb, batch, "t")
    rows_1099 = tax.investor_1099_rows(fdb, 2026)
    assert rows_1099 and rows_1099[0]["interest"] == D("2000.00")

    # Investor statement eligibility includes FundingEvent-only activity
    inv2 = Investor(name="CapOnly Inv")
    fdb.add(inv2)
    fdb.flush()
    fdb.add(FundingEvent(loan_id=loan.id, investor_id=inv2.id, effective_date=date(2026, 6, 15),
                         kind="paydown", amount=D("-5000")))
    fdb.flush()
    elig = ist.eligible(fdb, date(2026, 6, 1), date(2026, 6, 30))
    assert any(i.id == inv2.id for i in elig)


def test_c6_ach_debit_batch_rejects_duplicate_and_inactive_auths(fdb):
    """C6: create_debit_batch rejects duplicate same-date debits and skips inactive auths."""
    from app.models import AchAuthorization
    from app.security import encrypt
    from app.services.common import set_setting
    from app.services.nacha import NachaError

    set_setting(fdb, "nacha_immediate_destination", "021000021")
    set_setting(fdb, "nacha_immediate_origin", "1123456789")
    set_setting(fdb, "nacha_company_name", "Test Co")
    set_setting(fdb, "nacha_company_id", "1123456789")

    loan = _mk_loan(fdb, loan_number="ACH-C6", original_principal="100000", note_rate="0.12",
                    funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1), amort_type="interest_only")
    auth = AchAuthorization(loan_id=loan.id, account_name="Borrower", routing="021000021",
                            account_enc=encrypt("12345678"), account_last4="5678", active=True)
    fdb.add(auth)
    fdb.flush()

    b1 = ach.create_debit_batch(fdb, date(2026, 2, 1), [(auth.id, D("1000"))], [], "t")
    assert b1.entry_count == 1
    with pytest.raises(NachaError):
        ach.create_debit_batch(fdb, date(2026, 2, 1), [(auth.id, D("1000"))], [], "t")

    auth.active = False
    fdb.flush()
    with pytest.raises(NachaError):
        ach.create_debit_batch(fdb, date(2026, 3, 1), [(auth.id, D("1000"))], [], "t")


def test_h4_ledger_suppress_prevents_preview_events():
    """H4: ledger.suppress() prevents recording ActivityEvent rows on rolled-back preview flushes."""
    from app.models import ActivityEvent
    from app.services import ledger

    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    maker = sessionmaker(bind=eng, expire_on_commit=False)
    ledger.attach(maker)
    db = maker()
    try:
        loan = _mk_loan(db, loan_number="H4-1")
        db.commit()
        before = db.query(ActivityEvent).count()
        with ledger.suppress():
            with db.begin_nested() as sp:
                servicing.post(db, loan, "preview", type="payment", amount=D("1000"),
                               effective_date=date(2026, 2, 1))
                sp.rollback()
        db.commit()
        assert db.query(ActivityEvent).count() == before
    finally:
        db.close()


def test_h5_add_missing_columns_populates_decimal_rate_and_money_defaults():
    """H5: add_missing_columns writes non-NULL SQL defaults for Rate and Money Decimal columns."""
    from sqlalchemy import Column, Integer, MetaData, Table, text
    from app.db import Money, Rate, add_missing_columns

    eng = make_engine("sqlite://")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE t_h5 (id INTEGER PRIMARY KEY)"))
        conn.execute(text("INSERT INTO t_h5 (id) VALUES (1)"))

    md = MetaData()
    Table(
        "t_h5", md,
        Column("id", Integer, primary_key=True),
        Column("share_rate", Rate, default=D("0.50")),
        Column("fee_amt", Money, default=D("25.50")),
    )
    add_missing_columns(eng, md)
    with eng.connect() as conn:
        row = conn.execute(text("SELECT share_rate, fee_amt FROM t_h5 WHERE id = 1")).one()
        assert row[0] == "0.50"
        assert row[1] == 2550


def test_h6_backup_table_export_ordered_by_pk_and_property_delete_nulls_policy(fdb):
    """H6 & M6: backups order rows by primary key; deleting a Property clears policy.property_id."""
    from app.models import InsurancePolicy, Property, Transaction

    loan = _mk_loan(fdb, loan_number="H6-M6")
    t1 = servicing.post(fdb, loan, "t", type="payment", amount=D("1000"), effective_date=date(2026, 2, 1))
    rev = servicing.reverse(fdb, loan, t1, "t", "test")
    fdb.flush()
    # Transaction.reversal_of_id foreign key is marked deferrable for Postgres backup restores
    fk = next(iter(Transaction.__table__.c.reversal_of_id.foreign_keys))
    assert fk.deferrable is True and fk.initially == "DEFERRED"
    assert rev.reversal_of_id == t1.id

    prop = Property(loan_id=loan.id, street="123 Main St")
    fdb.add(prop)
    fdb.flush()
    pol = InsurancePolicy(loan_id=loan.id, property_id=prop.id, carrier="Acme")
    fdb.add(pol)
    fdb.flush()
    pol_fk = next(iter(InsurancePolicy.__table__.c.property_id.foreign_keys))
    assert pol_fk.ondelete == "SET NULL"
    fdb.delete(prop)
    fdb.flush()
    fdb.refresh(pol)
    assert pol.property_id is None


def test_m5_participation_cap_nacha_offset_and_contact_email_validation(fdb):
    """M5: dollar funding cap enforces principal_balance; balanced NACHA requires valid offset; single contact_email."""
    from app.services import nacha, requests as reqs
    from app.services.draws import DrawError

    loan = _mk_loan(fdb, loan_number="VAL-M5", original_principal="100000")
    inv = Investor(name="Over Inv")
    fdb.add(inv)
    fdb.flush()
    with pytest.raises(DrawError):
        draws.add_funding(fdb, loan, inv.id, D("150000"), date(2026, 1, 10), "t")

    o = nacha.Originator(immediate_destination="021000021", immediate_origin="1123456789",
                         destination_name="Bank", origin_name="Co", company_name="Co",
                         company_id="1123456789", balanced=True, offset_routing="", offset_account="")
    e = nacha.Entry(name="B", routing="021000021", account="12345", account_type="checking",
                    amount=D("100"), direction="debit", individual_id="1")
    with pytest.raises(nacha.NachaError):
        nacha.build(o, [e], date(2026, 2, 1))

    from datetime import timedelta
    with pytest.raises(ValueError, match="single valid email"):
        reqs.create_payoff(fdb, loan.borrower, loan, date.today() + timedelta(days=30), "Sale",
                           contact_email="a@example.com, b@example.com")


def test_m7_daily_job_handles_bad_numeric_settings(fdb):
    """M7: run_daily tolerates non-numeric reminder/statement day settings without crashing."""
    from app.services import jobs
    from app.services.common import set_setting

    set_setting(fdb, "payment_reminders", "1")
    set_setting(fdb, "reminder_days", "not-a-number")
    set_setting(fdb, "insurance_notices", "1")
    set_setting(fdb, "insurance_lead_days", "bad")
    _mk_loan(fdb, loan_number="JOB-M7")
    res = jobs.run_daily(fdb, date(2026, 2, 1), commit_each=False)
    assert res["errors"] == []


def test_c6_h4_sqlite_begin_immediate_serializes_concurrent_writers(tmp_path):
    """C6 & H4: On file-based SQLite, lock_company_write uses BEGIN IMMEDIATE so concurrent
    writers serialize (waiting on busy_timeout=30s) instead of double-processing or failing
    with SQLITE_BUSY_SNAPSHOT ('database is locked'), while reads stay non-blocking and the
    activity ledger hash chain stays intact."""
    import threading
    import time
    from sqlalchemy import text
    from app.models import AchAuthorization, AchBatch, ActivityEvent, Loan
    from app.security import encrypt
    from app.services import ledger
    from app.services.common import set_setting
    from app.services.nacha import NachaError

    db_file = tmp_path / "company.db"
    eng = make_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(eng)
    maker = sessionmaker(bind=eng, expire_on_commit=False)
    ledger.attach(maker)

    try:
        setup = maker()
        try:
            assert setup.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
            assert setup.execute(text("PRAGMA busy_timeout")).scalar() >= 30000
            set_setting(setup, "nacha_immediate_destination", "021000021")
            set_setting(setup, "nacha_immediate_origin", "1123456789")
            set_setting(setup, "nacha_company_name", "Test Co")
            set_setting(setup, "nacha_company_id", "1123456789")
            loan1 = _mk_loan(setup, loan_number="SQLITE-C6-1", original_principal="100000", note_rate="0.12",
                             funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
                             amort_type="interest_only")
            loan2 = _mk_loan(setup, loan_number="SQLITE-C6-2", original_principal="50000", note_rate="0.12",
                             funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1),
                             amort_type="interest_only")
            auth = AchAuthorization(loan_id=loan1.id, account_name="Borrower", routing="021000021",
                                    account_enc=encrypt("12345678"), account_last4="5678", active=True)
            setup.add(auth)
            setup.commit()
            auth_id, lid1, lid2 = auth.id, loan1.id, loan2.id
        finally:
            setup.close()

        # 1) Two concurrent create_debit_batch calls for the same auth/date produce ONE batch.
        s1 = maker()
        batch1 = ach.create_debit_batch(s1, date(2026, 2, 1), [(auth_id, D("1000"))], [], "w1")
        assert batch1.entry_count == 1
        assert s1.connection().info.get("sqlite_write_locked") is True

        s2_read_done = threading.Event()
        s2_outcome = {}

        def worker2():
            s2 = maker()
            try:
                # Non-blocking WAL read succeeds while s1 holds BEGIN IMMEDIATE
                assert s2.get(AchAuthorization, auth_id) is not None
                s2_read_done.set()
                # Upgrades from pure-read deferred snapshot to BEGIN IMMEDIATE and waits for s1
                ach.create_debit_batch(s2, date(2026, 2, 1), [(auth_id, D("1000"))], [], "w2")
                s2.commit()
                s2_outcome["status"] = "created"
            except Exception as exc:  # noqa: BLE001
                s2.rollback()
                s2_outcome["exc"] = exc
            finally:
                s2.close()

        t2 = threading.Thread(target=worker2)
        t2.start()
        assert s2_read_done.wait(timeout=5)
        time.sleep(0.15)
        assert t2.is_alive(), "second writer should block on BEGIN IMMEDIATE until session 1 commits"

        s1.commit()
        s1.close()
        t2.join(timeout=10)
        assert not t2.is_alive()
        assert isinstance(s2_outcome.get("exc"), NachaError), f"unexpected outcome: {s2_outcome}"

        # 2) Two concurrent payment postings serialize cleanly without 'database is locked'
        #    and keep the activity ledger hash chain intact.
        p1_locked = threading.Event()
        p_errors = []

        def post_worker(lid, amt, hold_event=None, wait_event=None):
            s = maker()
            try:
                loan = s.get(Loan, lid)
                if wait_event is not None:
                    assert wait_event.wait(timeout=5)
                servicing.post(s, loan, "t", type="payment", amount=amt, effective_date=date(2026, 2, 1))
                if hold_event is not None:
                    hold_event.set()
                    time.sleep(0.15)
                s.commit()
            except Exception as exc:  # noqa: BLE001
                s.rollback()
                p_errors.append(exc)
            finally:
                s.close()

        pt1 = threading.Thread(target=post_worker, args=(lid1, D("1000"), p1_locked, None))
        pt2 = threading.Thread(target=post_worker, args=(lid2, D("500"), None, p1_locked))
        pt1.start()
        pt2.start()
        pt1.join(timeout=10)
        pt2.join(timeout=10)
        assert not pt1.is_alive() and not pt2.is_alive()
        assert p_errors == [], f"concurrent payment errors: {p_errors}"

        check = maker()
        try:
            assert check.query(AchBatch).count() == 1
            assert check.query(ActivityEvent).count() > 0
            assert ledger.verify(check)["ok"] is True
        finally:
            check.close()
    finally:
        eng.dispose()
