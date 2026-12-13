"""Daily automation: late charges, late notices, payment reminders, scheduled statements."""
import logging
from datetime import date, datetime, time, timedelta

from .. import config
from ..models import AchAuthorization, EmailLog, InsurancePolicy, Loan
from . import servicing
from . import email_templates as et
from .common import audit, get_settings
from .documents import run_statements
from .parties import party_ctx

log = logging.getLogger("loanserv.jobs")


def _safe_int(val, default: int, lo: int = 1, hi: int = 365) -> int:
    try:
        n = int(str(val).strip())
        return min(max(n, lo), hi)
    except (TypeError, ValueError):
        return default


def _portal(s: dict) -> str:
    return config.portal_url() if s.get("portal_enabled") == "1" else ""


def _reminded_today(db, loan_id: int, today: date, s: dict | None = None) -> bool:
    from ..templating import local_day_bounds_utc
    start, end = local_day_bounds_utc(today, s)
    return db.query(EmailLog.id).filter(
        EmailLog.loan_id == loan_id, EmailLog.kind == "payment_reminder", EmailLog.status == "sent",
        EmailLog.sent_at >= start, EmailLog.sent_at < end,
    ).first() is not None


def run_daily(db, today: date | None = None, *, commit_each: bool = False) -> dict:
    from ..db import lock_company_write
    from ..templating import company_today
    s = get_settings(db)
    today = today or company_today(s)
    out = {"bills": 0, "late_fees": 0, "late_notices": 0, "reminders": 0, "insurance_notices": 0, "statements": None,
           "errors": []}
    for loan in db.query(Loan).filter(Loan.status == "active", Loan.frozen.is_(False)).all():
        try:
            ctx = db.begin_nested() if not commit_each else None
            try:
                if commit_each:
                    lock_company_write(db)
                out["bills"] += len(servicing.generate_bills(db, loan, today))
                fees = servicing.assess_late_fees(db, loan, today)
                out["late_fees"] += len(fees)
                b = loan.borrower
                if fees and s.get("late_notices") == "1" and b.email:
                    total = servicing.amount_due(loan, servicing.statement_due_date(loan, today))["total"]
                    ok, err = et.send_system(db, "late_notice", b.email, {
                        **party_ctx(b), "loan_number": loan.loan_number, "due_date": loan.next_due_date,
                        "late_charge": sum(f.amount for f in fees), "amount_due": total,
                        "days_late": servicing.days_delinquent(loan, today), "portal_link": _portal(s)}, loan_id=loan.id)
                    if not ok:
                        log.warning("late notice for loan %s was not sent: %s", loan.loan_number, err)
                    out["late_notices"] += 1
                if s.get("payment_reminders") == "1" and b.email:
                    days = _safe_int(s.get("reminder_days"), 5, lo=0, hi=90)
                    if loan.next_due_date == today + timedelta(days=days) and not _reminded_today(db, loan.id, today, s):
                        autopay = any(a.active and a.recurring for a in
                                      db.query(AchAuthorization).filter(AchAuthorization.loan_id == loan.id))
                        amt = servicing.amount_due(loan, loan.next_due_date)["total"]
                        if amt > 0:
                            ok, err = et.send_system(db, "payment_reminder", b.email, {
                                **party_ctx(b), "loan_number": loan.loan_number, "amount_due": amt,
                                "due_date": loan.next_due_date, "autopay": autopay, "portal_link": _portal(s)}, loan_id=loan.id)
                            if not ok:
                                log.warning("payment reminder for loan %s was not sent: %s", loan.loan_number, err)
                            out["reminders"] += 1
                if commit_each:
                    db.commit()
                elif ctx is not None:
                    ctx.commit()
            except Exception:
                if ctx is not None and ctx.is_active:
                    ctx.rollback()
                raise
        except Exception as e:  # noqa: BLE001
            log.exception("daily job failed for loan %s", loan.loan_number)
            out["errors"].append(f"{loan.loan_number}: {e}")
            if commit_each:
                db.rollback()
    out["insurance_notices"] = insurance_notices(db, today, s)
    if commit_each:
        db.commit()
    if s.get("auto_investor_statements") == "1" and today.day == _safe_int(s.get("auto_investor_statement_day"), 5, lo=1, hi=28):
        from .investor_statements import previous_month, run_batch
        ps, pe = previous_month(today)
        out["investor_statements"] = run_batch(db, ps, pe, send=True)
        if commit_each:
            db.commit()
    if s.get("auto_statements") == "1" and today.day == _safe_int(s.get("auto_statement_day"), 15, lo=1, hi=28):
        out["statements"] = run_statements(db, today, email=True)
        if commit_each:
            db.commit()
    audit(db, "system", "jobs.daily", detail=str(out))
    return out


def insurance_notices(db, today: date, s: dict) -> int:
    """Email the borrower (cc agent) once per expiration date when a policy is within the lead window."""
    if s.get("insurance_notices") != "1":
        return 0
    lead = _safe_int(s.get("insurance_lead_days"), 30, lo=0, hi=365)
    n = 0
    q = (db.query(InsurancePolicy).join(Loan).filter(InsurancePolicy.active.is_(True), Loan.status == "active",
                                                     Loan.frozen.is_(False), InsurancePolicy.expiration.isnot(None),
                                                     InsurancePolicy.expiration <= today + timedelta(days=lead)))
    for p in q.all():
        if p.notified_for == p.expiration:
            continue
        b = p.loan.borrower
        to = ", ".join(x for x in [b.email, p.agent_email] if x)
        if not to:
            continue
        ok, _ = et.send_system(db, "insurance_notice", to, {
            **party_ctx(b), "loan_number": p.loan.loan_number, "policy_type": p.kind,
            "policy_number": p.policy_number, "carrier": p.carrier, "expiration_date": p.expiration,
            "expired": p.expiration < today, "agent_email": p.agent_email}, loan_id=p.loan_id)
        if ok:
            p.notified_for = p.expiration
            n += 1
    return n


def scheduled_job():
    from . import ledger
    with ledger.acting_as("System (nightly job)"):
        _scheduled_job()


def _scheduled_job():
    """Run the nightly work for every active company, each in its own database."""
    from ..db import SystemSession, company_session, current_company
    from ..system_models import Company
    sdb = SystemSession()
    try:
        companies = [(c.db_key, c.slug, c.name) for c in sdb.query(Company).filter(Company.active.is_(True))]
    finally:
        sdb.close()
    prev = current_company.get()
    try:
        for db_key, slug, name in companies:
            db = company_session(db_key, slug)
            try:
                res = run_daily(db, commit_each=True)
                db.commit()
                log.info("daily job [%s]: %s", name, res)
            except Exception:  # noqa: BLE001
                db.rollback()
                log.exception("daily job failed for %s", name)
            finally:
                db.close()
    finally:
        current_company.set(prev)


def start_scheduler():
    from apscheduler.schedulers.background import BackgroundScheduler

    sched = BackgroundScheduler(timezone=config.TZ)
    sched.add_job(scheduled_job, "cron", hour=config.DAILY_JOB_HOUR, minute=5, id="daily")
    from .backups import scheduled_job as backup_job
    sched.add_job(backup_job, "cron", minute=20, id="backups", max_instances=1, coalesce=True)
    sched.start()
    return sched
