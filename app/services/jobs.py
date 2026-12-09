"""Daily automation: late charges, late notices, payment reminders, scheduled statements."""
import logging
from datetime import date, timedelta

from .. import config
from ..models import AchAuthorization, InsurancePolicy, Loan
from . import servicing
from .common import audit, get_settings, send_email
from .documents import run_statements

log = logging.getLogger("loanserv.jobs")


def run_daily(db, today: date | None = None) -> dict:
    today = today or date.today()
    s = get_settings(db)
    out = {"bills": 0, "late_fees": 0, "late_notices": 0, "reminders": 0, "insurance_notices": 0, "statements": None}
    for loan in db.query(Loan).filter(Loan.status == "active", Loan.frozen.is_(False)).all():
        out["bills"] += len(servicing.generate_bills(db, loan, today))
        fees = servicing.assess_late_fees(db, loan, today)
        out["late_fees"] += len(fees)
        b = loan.borrower
        if fees and s.get("late_notices") == "1" and b.email:
            total = servicing.amount_due(loan, servicing.statement_due_date(loan, today))["total"]
            send_email(db, b.email, f"Past due notice — loan {loan.loan_number}",
                       f"Hello {b.name},\n\nWe have not received your payment due "
                       f"{loan.next_due_date:%m/%d/%Y} on loan {loan.loan_number}. A late charge of "
                       f"${sum(f.amount for f in fees):,.2f} has been assessed.\n\nTotal amount now due: ${total:,.2f}\n\n"
                       f"Pay online at {config.portal_url()} or contact us at {s['company_phone']}.\n\n"
                       f"{s['company_name']}", "late_notice", loan.id)
            out["late_notices"] += 1
        if s.get("payment_reminders") == "1" and b.email:
            days = int(s.get("reminder_days") or 5)
            if loan.next_due_date == today + timedelta(days=days):
                autopay = any(a.active and a.recurring for a in
                              db.query(AchAuthorization).filter(AchAuthorization.loan_id == loan.id))
                amt = servicing.amount_due(loan, loan.next_due_date)["total"]
                if amt > 0:
                    note = ("This amount will be drafted automatically from your bank account on file."
                            if autopay else f"Pay online at {config.portal_url()}.")
                    send_email(db, b.email, f"Payment reminder — loan {loan.loan_number}",
                               f"Hello {b.name},\n\nThis is a reminder that your payment of ${amt:,.2f} on loan "
                               f"{loan.loan_number} is due {loan.next_due_date:%m/%d/%Y}.\n\n{note}\n\n"
                               f"{s['company_name']}", "reminder", loan.id)
                    out["reminders"] += 1
    out["insurance_notices"] = insurance_notices(db, today, s)
    if s.get("auto_investor_statements") == "1" and today.day == int(s.get("auto_investor_statement_day") or 5):
        from .investor_statements import previous_month, run_batch
        ps, pe = previous_month(today)
        out["investor_statements"] = run_batch(db, ps, pe, send=True)
    if s.get("auto_statements") == "1" and today.day == int(s.get("auto_statement_day") or 15):
        out["statements"] = run_statements(db, today, email=True)
    audit(db, "system", "jobs.daily", detail=str(out))
    return out


def insurance_notices(db, today: date, s: dict) -> int:
    """Email the borrower (cc agent) once per expiration date when a policy is within the lead window."""
    if s.get("insurance_notices") != "1":
        return 0
    lead = int(s.get("insurance_lead_days") or 30)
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
        verb = "expired on" if p.expiration < today else "expires on"
        ok, _ = send_email(db, to, f"Insurance renewal needed — loan {p.loan.loan_number}",
                           f"Hello {b.name},\n\nOur records show your {p.kind.lower()} insurance policy "
                           f"{p.policy_number} with {p.carrier} {verb} {p.expiration:%m/%d/%Y}.\n\nPlease have your "
                           f"agent send the renewal declarations page naming {s['company_name']} as mortgagee / "
                           f"loss payee.\n\n{s['company_name']}\n{s['company_phone']}", "insurance", p.loan_id)
        if ok:
            p.notified_for = p.expiration
            n += 1
    return n


def scheduled_job():
    """Run the nightly work for every active company, each in its own database."""
    from ..db import SystemSession, company_session
    from ..system_models import Company
    sdb = SystemSession()
    try:
        companies = [(c.db_key, c.slug, c.name) for c in sdb.query(Company).filter(Company.active.is_(True))]
    finally:
        sdb.close()
    for db_key, slug, name in companies:
        db = company_session(db_key, slug)
        try:
            res = run_daily(db)
            db.commit()
            log.info("daily job [%s]: %s", name, res)
        except Exception:  # noqa: BLE001
            db.rollback()
            log.exception("daily job failed for %s", name)
        finally:
            db.close()


def start_scheduler():
    from apscheduler.schedulers.background import BackgroundScheduler

    sched = BackgroundScheduler(timezone=config.TZ)
    sched.add_job(scheduled_job, "cron", hour=config.DAILY_JOB_HOUR, minute=5, id="daily")
    sched.start()
    return sched
