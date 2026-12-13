"""Settings, audit log and email."""
import logging
import smtplib
from email.message import EmailMessage

from .. import config
from ..models import AuditLog, EmailLog, Setting

log = logging.getLogger("loanserv")

PAYOFF_TERMS = """Payoff funds must be sent by wire transfer or certified funds. Personal and business checks are not accepted for a payoff.
Make funds payable to {{ payable_to }}.
Call {{ company_phone }} to confirm the payoff amount and the wire instructions by phone before sending funds. We will never change wire instructions by email.
This statement expires on {{ expires|d }}. After that date, request an updated statement.
We may amend this statement if a payment is returned, a charge is assessed, or any amount changes before the loan is paid off. Any overpayment will be refunded.
Payoff charges on this statement are due even if the payoff does not close.
When the loan is paid in full we will prepare the release of the mortgage, unless the lender directs otherwise."""

DEFAULTS = {
    "backup_schedule": "off",  # off | daily | weekly | monthly
    "backup_hour": "1",
    "backup_weekday": "6",  # 0 = Monday … 6 = Sunday
    "backup_monthday": "1",
    "backup_keep": "14",  # scheduled backups kept; manual ones are never removed automatically
    "backup_last_scheduled": "",
    "backup_password_enc": "",  # set in Settings → Backups; new backups are password-protected when set
    "company_name": "My Company",
    "company_address": "",
    "company_phone": "",
    "company_email": "",
    "remit_address": "",
    "company_license": "",  # e.g. "NMLS # 0000000" — shown under the company name on letters
    "company_hours": "",  # e.g. "Mon–Fri 9:00 a.m.–5:00 p.m. ET"
    "payoff_title": "Payoff Demand Statement",
    "payoff_valid_days": "15",  # the statement expires this many days after the payoff date
    "payoff_charges": "",  # one per line: "Payoff statement fee | 50.00" — added to every payoff
    "payoff_payable_to": "",  # blank = company name
    "payoff_signer": "",  # blank = "Loan Servicing Department"
    "payoff_wire_instructions": "",
    "payoff_terms": PAYOFF_TERMS,
    "payoff_disclosures": "",  # optional last page (state notices etc.)
    "statement_message": "Thank you for your business. Please contact us with any questions about your loan.",
    "statement_lead_days": "15",
    "auto_statements": "0",
    "auto_statement_day": "15",
    "payment_reminders": "1",
    "reminder_days": "5",
    "late_notices": "1",
    "payment_receipts": "1",
    "portal_enabled": "1",
    "portal_ach_enabled": "1",
    "investor_portal_enabled": "1",
    "deposit_notices": "upload",
    "distribution_frequency": "monthly",
    "investor_late_charge_share": "",  # "YYYY-MM-DD:pct;…" — share of late charges passed to investors, by date
    "portal_2fa": "0",  # borrower portal: email a sign-in code
    "investor_2fa": "1",  # investor portal: email a sign-in code (they can request money and change bank details)
    "timezone": "",  # IANA zone for showing times; blank = the server's TZ (default US Eastern)
    "logo_show_name": "0",  # show the company name next to the uploaded logo
    "logo_version": "0",  # cache-buster for logo URLs
    "default_lockup_months": "0",  # default lock-up for new investor positions (no return requests before it ends)  # default investor payout schedule (see services/schedule.py)
    "portal_bank_accounts": "1",  # borrowers can save bank accounts in the portal
    "portal_autopay": "1",  # ...and sign up for automatic monthly payments
    "investor_bank_changes": "review",  # investor portal bank changes: review|immediate|off  # when to email investors about ACH deposits: generate|upload|manual
    "auto_investor_statements": "0",
    "auto_investor_statement_day": "5",
    "nsf_fee": "25.00",
    "insurance_notices": "1",
    "insurance_lead_days": "30",
    "nacha_immediate_destination": "",
    "nacha_destination_name": "",
    "nacha_immediate_origin": "",
    "nacha_origin_name": "",
    "nacha_company_name": "",
    "nacha_company_id": "",
    "nacha_entry_description": "LOAN PMT",
    "nacha_credit_description": "DISTRIB",
    "nacha_balanced": "0",
    "nacha_offset_routing": "",
    "nacha_offset_account_enc": "",
    "nacha_offset_account_type": "checking",
    "nacha_crlf": "0",
}


def get_settings(db) -> dict:
    s = dict(DEFAULTS)
    for row in db.query(Setting).all():
        s[row.key] = row.value
    return s


def set_setting(db, key, value):
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))


def audit(db, actor, action, entity="", entity_id="", detail=""):
    db.add(AuditLog(actor=actor or "system", action=action, entity=entity, entity_id=str(entity_id or ""),
                    detail=str(detail)[:4000]))


def smtp_configured() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_FROM)


def send_email(db, to: str, subject: str, body: str, kind: str, loan_id=None, attachments=None,
               html: str | None = None) -> tuple[bool, str]:
    if not to:
        return False, "no recipient email"
    logged_subject = "(sign-in code)" if (kind or "").endswith("_login_code") else subject
    if not smtp_configured():
        db.add(EmailLog(to=to, subject=logged_subject, kind=kind, loan_id=loan_id, status="skipped",
                        error="SMTP not configured"))
        return False, "SMTP not configured"
    msg = EmailMessage()
    msg["From"] = config.SMTP_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    for name, data, mime in attachments or []:
        maintype, subtype = mime.split("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    try:
        cls = smtplib.SMTP_SSL if config.SMTP_SSL else smtplib.SMTP
        with cls(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
            if config.SMTP_STARTTLS and not config.SMTP_SSL:
                s.starttls()
            if config.SMTP_USER:
                s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)
        db.add(EmailLog(to=to, subject=logged_subject, kind=kind, loan_id=loan_id, status="sent"))
        return True, ""
    except Exception as e:  # noqa: BLE001
        log.exception("email failed")
        db.add(EmailLog(to=to, subject=logged_subject, kind=kind, loan_id=loan_id, status="error", error=str(e)))
        return False, str(e)
