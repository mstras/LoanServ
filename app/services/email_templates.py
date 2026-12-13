"""Email templates: the automatic emails LoanServ sends, plus custom templates for any message.

Every template is subject + body text with merge fields ({{ name }}, {{ amount|usd }} …), rendered in a
sandbox so a template can only see the values handed to it. Automatic emails have a built-in default;
an edited copy is stored in notification_templates (system=True, key=<kind>) and can be reset.
If an edited template fails to render, the built-in default is sent instead so automation never stops.
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from decimal import Decimal

from jinja2 import TemplateSyntaxError, Undefined
from jinja2.sandbox import ImmutableSandboxedEnvironment

from ..models import NotificationTemplate
from ..templating import fdate, pct, usd
from .common import get_settings, send_email, set_setting

log = logging.getLogger("loanserv.email")


class _Blank(Undefined):
    """Unknown merge fields render as nothing instead of failing the whole send."""
    def __str__(self):
        return ""


env = ImmutableSandboxedEnvironment(undefined=_Blank, autoescape=False, trim_blocks=True, lstrip_blocks=True)
def _tolerant(fn):
    """Filters skip blanks, so a field that doesn't apply to this email prints nothing instead of failing."""
    def wrapped(v, *a, **k):
        if v is None or isinstance(v, Undefined) or v == "":
            return ""
        try:
            return fn(v, *a, **k)
        except (TypeError, ValueError, ArithmeticError):
            return str(v)
    return wrapped


_SAFE_BUILTIN_FILTERS = ("lower", "upper", "capitalize", "title", "length", "trim", "default",
                         "string", "int", "float", "round", "join", "first", "last", "sum", "abs")
env.filters = {k: env.filters[k] for k in _SAFE_BUILTIN_FILTERS if k in env.filters}
env.filters.update(usd=_tolerant(usd), d=_tolerant(fdate), pct=_tolerant(pct))

MAX_TEMPLATE_LEN = 20_000


class TemplateError(ValueError):
    pass


def check(text: str):
    if len(text or "") > MAX_TEMPLATE_LEN:
        raise TemplateError(f"Template is too long (maximum {MAX_TEMPLATE_LEN:,} characters)")
    if re.search(r"__[A-Za-z0-9]+__", text or ""):
        raise TemplateError("Template contains disallowed attribute syntax")
    try:
        env.from_string(text)
    except TemplateSyntaxError as e:
        raise TemplateError(f"Template error on line {e.lineno}: {e.message}") from e


def render(text: str, ctx: dict) -> str:
    check(text)
    return env.from_string(text).render(**ctx).strip() + "\n"


SIGN = "{{ company_name }}\n{{ company_phone }}\n"
COMMON_FIELDS = [("name", "Recipient's full name (or the entity's legal name)"),
                 ("first_name", "First name — of the person, or of an entity's contact (falls back to the full name)"),
                 ("last_name", "Last name"), ("contact_name", "Contact person's full name (entities)"),
                 ("email", "Recipient's email"), ("company_name", "Your company name"),
                 ("company_phone", "Your company phone"), ("company_email", "Your company email"),
                 ("today", "Today's date — use |d")]

DEPOSIT_BODY = """Hello {{ first_name }},

{% if method == 'ACH' %}We have initiated an ACH deposit of {{ amount|usd }} to your {{ account_type }} account ending {{ account_last4 }}. It should settle on {{ effective_date|d }}.
{% else %}We sent you a payment of {{ amount|usd }} by {{ method }}{% if reference %} (reference {{ reference }}){% endif %} on {{ effective_date|d }}.
{% endif %}

Details:
{% for i in items %}
  - {{ i.description }}: {{ i.amount|usd }}
{% endfor %}
  Total: {{ amount|usd }}

{% if portal_link %}Your statements and full distribution history are available at {{ portal_link }}
{% endif %}

Thank you,
""" + SIGN

_D = date.today


def _sample_common(name="Maple Street Builders LLC"):
    first = "Morgan" if "Fund" in name else "Jordan"
    return {"name": name, "first_name": first, "last_name": "Reyes", "contact_name": f"{first} Reyes",
            "email": "ap@maple.example", "company_name": "Your Company LLC",
            "company_phone": "(555) 010-0000", "company_email": "servicing@example.com", "today": _D()}


# key -> definition. `setting` names the on/off switch in Settings (value "1" = on), if there is one.
SYSTEM: dict[str, dict] = {
    "statement": dict(
        name="Loan statement", audience="borrower", setting="",
        when="With each borrower statement emailed from Statements (PDF attached), and the monthly automatic run.",
        subject="{{ company_name }} — loan {{ loan_number }} statement {{ statement_date|d }}",
        body="Hello {{ first_name }},\n\nYour loan statement for loan {{ loan_number }} dated {{ statement_date|d }} is attached.\n\n"
             "Amount due: {{ amount_due|usd }}\nDue date:   {{ due_date|d }}\nPrincipal balance: {{ principal_balance|usd }}\n\n"
             "{% if portal_link %}You can also view statements and pay online at {{ portal_link }}\n{% endif %}\n" + SIGN,
        fields=[("loan_number", "Loan number"), ("statement_date", "Statement date"), ("due_date", "Payment due date"),
                ("amount_due", "Total amount due"), ("principal_balance", "Principal balance"),
                ("portal_link", "Borrower portal link (blank if the portal is off)")],
        sample=dict(loan_number="HL-2401", statement_date=_D(), due_date=_D() + timedelta(days=15),
                    amount_due=Decimal("2312.35"), principal_balance=Decimal("250000"),
                    portal_link="https://loans.example.com/portal")),
    "payment_receipt": dict(
        name="Payment receipt", audience="borrower", setting="payment_receipts",
        when="When a borrower's payment is posted (ACH settlement or manual entry).",
        subject="Payment received — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nWe received your payment of {{ amount|usd }} on {{ payment_date|d }} for loan "
             "{{ loan_number }}.\n\nPrincipal: {{ principal|usd }}\nInterest: {{ interest|usd }}\nEscrow: {{ escrow|usd }}\n"
             "Fees: {{ fees|usd }}\n\nRemaining principal balance: {{ principal_balance|usd }}\n"
             "Next payment due: {{ next_due_date|d }}\n\n" + SIGN,
        fields=[("loan_number", "Loan number"), ("amount", "Payment amount"), ("payment_date", "Payment date"),
                ("principal", "Applied to principal"), ("interest", "Applied to interest"), ("escrow", "Applied to escrow"),
                ("fees", "Applied to fees and late charges"), ("principal_balance", "Principal balance after payment"),
                ("next_due_date", "Next due date")],
        sample=dict(loan_number="HL-2401", amount=Decimal("2312.35"), payment_date=_D(), principal=Decimal("0"),
                    interest=Decimal("2312.35"), escrow=Decimal("0"), fees=Decimal("0"),
                    principal_balance=Decimal("250000"), next_due_date=_D() + timedelta(days=30))),
    "payment_reminder": dict(
        name="Payment reminder", audience="borrower", setting="payment_reminders",
        when="A set number of days before each due date (nightly job; days set in Settings).",
        subject="Payment reminder — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nThis is a reminder that your payment of {{ amount_due|usd }} on loan {{ loan_number }} "
             "is due {{ due_date|d }}.\n\n{% if autopay %}This amount will be drafted automatically from your bank account "
             "on file.{% elif portal_link %}Pay online at {{ portal_link }}.{% endif %}\n\n" + SIGN,
        fields=[("loan_number", "Loan number"), ("amount_due", "Amount due"), ("due_date", "Due date"),
                ("autopay", "True when the loan has recurring ACH"), ("portal_link", "Borrower portal link")],
        sample=dict(loan_number="HL-2401", amount_due=Decimal("2312.35"), due_date=_D() + timedelta(days=5),
                    autopay=False, portal_link="https://loans.example.com/portal")),
    "late_notice": dict(
        name="Past due notice", audience="borrower", setting="late_notices",
        when="When a late charge is assessed (nightly job).",
        subject="Past due notice — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nWe have not received your payment due {{ due_date|d }} on loan {{ loan_number }}. "
             "A late charge of {{ late_charge|usd }} has been assessed.\n\nTotal amount now due: {{ amount_due|usd }}\n\n"
             "{% if portal_link %}Pay online at {{ portal_link }} or contact us at {{ company_phone }}.{% else %}"
             "Please contact us at {{ company_phone }}.{% endif %}\n\n" + SIGN,
        fields=[("loan_number", "Loan number"), ("due_date", "Missed due date"), ("late_charge", "Late charge assessed"),
                ("amount_due", "Total now due"), ("days_late", "Days past due"), ("portal_link", "Borrower portal link")],
        sample=dict(loan_number="HL-2401", due_date=_D() - timedelta(days=11), late_charge=Decimal("115.62"),
                    amount_due=Decimal("2427.97"), days_late=11, portal_link="https://loans.example.com/portal")),
    "ach_return": dict(
        name="Returned payment", audience="borrower", setting="",
        when="When a borrower's ACH draft is returned by their bank.",
        subject="Returned payment — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nYour ACH payment of {{ amount|usd }} was returned by your bank ({{ return_code }}: "
             "{{ return_reason }}).{% if nsf_fee %} A returned payment fee of {{ nsf_fee|usd }} has been assessed.{% endif %} "
             "Please contact us to arrange payment.\n\n" + SIGN,
        fields=[("loan_number", "Loan number"), ("amount", "Returned amount"), ("return_code", "NACHA return code, e.g. R01"),
                ("return_reason", "Reason, e.g. Insufficient funds"), ("nsf_fee", "Returned payment fee charged (0 if none)")],
        sample=dict(loan_number="HL-2401", amount=Decimal("2312.35"), return_code="R01",
                    return_reason="Insufficient funds", nsf_fee=Decimal("25"))),
    "insurance_notice": dict(
        name="Insurance renewal", audience="borrower", setting="insurance_notices",
        when="When a hazard/flood policy is within the lead window of expiring (borrower, with the agent copied).",
        subject="Insurance renewal needed — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nOur records show your {{ policy_type|lower }} insurance policy {{ policy_number }} with "
             "{{ carrier }} {{ 'expired on' if expired else 'expires on' }} {{ expiration_date|d }}.\n\nPlease have your agent "
             "send the renewal declarations page naming {{ company_name }} as mortgagee / loss payee.\n\n" + SIGN,
        fields=[("loan_number", "Loan number"), ("policy_type", "Policy type, e.g. Hazard"), ("policy_number", "Policy number"),
                ("carrier", "Insurance carrier"), ("expiration_date", "Expiration date"),
                ("expired", "True if already expired"), ("agent_email", "Agent email")],
        sample=dict(loan_number="HL-2401", policy_type="Hazard", policy_number="HO-88231", carrier="Acme Mutual",
                    expiration_date=_D() + timedelta(days=21), expired=False, agent_email="agent@example.com")),
    "portal_invite": dict(
        name="Borrower portal invite", audience="borrower", setting="",
        when="When you click Invite on a borrower's portal access.",
        subject="Your {{ company_name }} borrower portal",
        body="Hello {{ first_name }},\n\nYou can now view your loan, statements and make payments online.\n"
             "Set your password here: {{ invite_link }}\n\nThis link works once and expires in {{ expires_days }} days.\n\n"
             + SIGN,
        fields=[("invite_link", "One-time link to set a password"), ("expires_days", "Days until the link expires")],
        sample=dict(invite_link="https://loans.example.com/portal/invite/abc123", expires_days=7)),
    "bank_change_borrower": dict(
        name="Bank account change (borrower)", audience="borrower", setting="",
        when="When a borrower adds or removes a bank account, or sets up or stops autopay, in the portal.",
        subject="{{ 'Bank account removed' if removed else 'Bank account added' }} — {{ company_name }}",
        body="Hello {{ first_name }},\n\n{% if removed %}The {{ account_type }} account ending {{ account_last4 }} was removed from "
             "loan {{ loan_numbers }}{% if autopay %} and automatic payments from it have stopped{% endif %}.\n"
             "{% else %}The {{ account_type }} account ending {{ account_last4 }} was added to loan {{ loan_numbers }}."
             "{% if autopay %}\nYour regular payment will be drafted automatically on day {{ draft_day }} of each month."
             "{% endif %}\n{% endif %}\nIf you did not make this change, call us right away at {{ company_phone }}.\n\n"
             "{{ company_name }}\n",
        fields=[("account_last4", "Last 4 of the account"), ("account_type", "checking / savings"),
                ("loan_numbers", "Loan numbers"), ("autopay", "True if automatic payments were set up / stopped"),
                ("draft_day", "Day of month for autopay"), ("removed", "True if the account was removed")],
        sample=dict(account_last4="4421", account_type="checking", loan_numbers="HL-2401", autopay=True, draft_day=1,
                    removed=False)),
    "bank_change_investor": dict(
        name="Deposit account change (investor)", audience="investor", setting="",
        when="When an investor changes their deposit account in the investor portal.",
        subject="Your deposit account {{ 'change request' if pending else 'was changed' }} — {{ company_name }}",
        body="Hello {{ first_name }},\n\n{% if pending %}We received a request to send your distributions to the "
             "{{ account_type }} account ending {{ account_last4 }}. We'll confirm before any payment goes there; until "
             "then, deposits continue to your current account.{% else %}Your distributions will now be deposited to the "
             "{{ account_type }} account ending {{ account_last4 }}.{% endif %}\n\nIf you did not make this change, "
             "call us right away at {{ company_phone }}.\n\n{{ company_name }}\n",
        fields=[("account_last4", "Last 4 of the new account"), ("account_type", "checking / savings"),
                ("pending", "True when the change is waiting for approval")],
        sample=dict(account_last4="7766", account_type="checking", pending=True)),
    "payoff_request_received": dict(
        name="Payoff request received", audience="borrower", setting="",
        when="When a borrower requests a payoff statement in the portal.",
        subject="We received your payoff request — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nWe received your request for a payoff statement on loan {{ loan_number }}, good through "
             "{{ good_through|d }}. We'll email it to you{% if reason %} ({{ reason|lower }}){% endif %} shortly, usually "
             "within one business day.\n\nQuestions? Call us at {{ company_phone }}.\n\n{{ company_name }}\n",
        fields=[("loan_number", "Loan number"), ("good_through", "Requested payoff date"), ("reason", "Reason they gave")],
        sample=dict(loan_number="HL-2401", good_through=_D() + timedelta(days=14), reason="Sale of the property")),
    "payoff_letter": dict(
        name="Payoff statement", audience="borrower", setting="",
        when="When staff send a payoff statement from the Requests page (PDF attached). Also sent to a closing agent "
             "if the borrower named one.",
        subject="Payoff statement — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nAttached is the payoff statement for loan {{ loan_number }}. The amount to pay the "
             "loan in full is {{ payoff_amount|usd }} through {{ good_through|d }}. After that date add "
             "{{ per_diem|usd }} per day{% if expires %} until the statement expires on {{ expires|d }}{% endif %}.\n\n{% if message %}{{ message }}\n\n{% endif %}Please call us at "
             "{{ company_phone }} to confirm wire instructions by phone before sending funds.\n\n{{ company_name }}\n",
        fields=[("loan_number", "Loan number"), ("payoff_amount", "Total payoff amount"),
                ("good_through", "Payoff date"), ("per_diem", "Daily interest after that date"),
                ("expires", "Date the statement expires"),
                ("message", "Note typed by staff when sending")],
        sample=dict(loan_number="HL-2401", payoff_amount=Decimal("367937.89"), good_through=_D() + timedelta(days=14),
                    per_diem=Decimal("117.24"), message="")),
    "payoff_request_declined": dict(
        name="Payoff request declined", audience="borrower", setting="",
        when="When staff decline a borrower's payoff request.",
        subject="Your payoff request — loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nWe weren't able to prepare the payoff statement you requested for loan "
             "{{ loan_number }}.\n\n{{ reason }}\n\nPlease call us at {{ company_phone }}.\n\n{{ company_name }}\n",
        fields=[("loan_number", "Loan number"), ("reason", "Reason entered by staff")],
        sample=dict(loan_number="HL-2401", reason="Please contact us so we can verify who is requesting it.")),
    "return_request_received": dict(
        name="Return of funds request received", audience="investor", setting="",
        when="When an investor requests a return of funds in the investor portal.",
        subject="We received your request for a return of funds",
        body="Hello {{ first_name }},\n\nWe received your request for a return of "
             "{% if full_balance %}your full funded balance{% else %}{{ amount|usd }}{% endif %}"
             "{% if loan_number %} from loan {{ loan_number }}{% endif %}, paid by {{ method }}"
             "{% if requested_date %} on or after {{ requested_date|d }}{% endif %}.\n\nWe'll review it and be in touch. "
             "Returns depend on the availability of funds under each loan; you'll get a deposit or payment notice when "
             "the money is sent.\n\n{{ company_name }}\n{{ company_phone }}\n",
        fields=[("amount", "Amount requested (blank if full balance)"), ("full_balance", "True if they asked for everything"),
                ("loan_number", "Loan (blank = all positions)"), ("method", "ACH, check or wire"),
                ("requested_date", "Date they'd like it")],
        sample=dict(amount=Decimal("50000"), full_balance=False, loan_number="HL-2401", method="ACH",
                    requested_date=_D() + timedelta(days=30))),
    "return_request_declined": dict(
        name="Return of funds request declined", audience="investor", setting="",
        when="When staff decline an investor's return of funds request.",
        subject="Your return of funds request",
        body="Hello {{ first_name }},\n\nWe weren't able to process your return of funds request"
             "{% if loan_number %} for loan {{ loan_number }}{% endif %} at this time.\n\n{{ reason }}\n\n"
             "Please call us at {{ company_phone }} to discuss.\n\n{{ company_name }}\n",
        fields=[("loan_number", "Loan (blank = all positions)"), ("reason", "Reason entered by staff")],
        sample=dict(loan_number="HL-2401", reason="The loan is in construction; capital can be returned at payoff.")),
    "deposit_notice": dict(
        name="Deposit notice", audience="investor", setting="",
        when="Investor ACH credit files (distributions and returns of capital) and check/wire payments — timing set in Settings.",
        subject="{{ company_name }}: deposit of {{ amount|usd }} on {{ effective_date|d }}", body=DEPOSIT_BODY,
        fields=[("amount", "Total deposit"), ("effective_date", "Settlement / payment date"),
                ("method", "ACH, check or wire"), ("account_type", "checking / savings"), ("account_last4", "Last 4 of account"),
                ("reference", "Check #, wire ref or ACH trace numbers"),
                ("items", "List of lines — loop: {% for i in items %}{{ i.description }} {{ i.amount|usd }}{% endfor %}"),
                ("funded_balance", "Investor's funded balance"), ("portal_link", "Investor portal link")],
        sample=dict(amount=Decimal("13743.86"), effective_date=_D() + timedelta(days=2), method="ACH",
                    account_type="checking", account_last4="7766", reference="021000020000001",
                    items=[{"description": "Loan HL-2401 distribution (interest $12,743.86)", "amount": Decimal("12743.86")},
                           {"description": "Return of capital — loan HL-2401", "amount": Decimal("1000")}],
                    funded_balance=Decimal("540000"), portal_link="https://loans.example.com/investor")),
    "investor_statement": dict(
        name="Investor statement", audience="investor", setting="",
        when="With each investor statement emailed (PDF attached), and the monthly automatic run.",
        subject="{{ company_name }} investor statement {{ period_start|d }}–{{ period_end|d }}",
        body="Hello {{ first_name }},\n\nYour investor statement for {{ period_start|d }} – {{ period_end|d }} is attached.\n\n"
             "Net distributions for the period: {{ net|usd }}\nFunded balance at period end: {{ closing_balance|usd }}\n\n"
             "{% if portal_link %}You can also view your statements and positions online: {{ portal_link }}\n\n{% endif %}"
             + SIGN,
        fields=[("period_start", "Statement period start"), ("period_end", "Statement period end"),
                ("net", "Net distributions for the period"), ("opening_balance", "Funded balance at period start"),
                ("closing_balance", "Funded balance at period end"), ("portal_link", "Investor portal link")],
        sample=dict(period_start=_D().replace(day=1), period_end=_D(), net=Decimal("4250.00"),
                    opening_balance=Decimal("540000"), closing_balance=Decimal("540000"),
                    portal_link="https://loans.example.com/investor")),
    "investor_portal_invite": dict(
        name="Investor portal invite", audience="investor", setting="",
        when="When you click Invite on an investor's portal access.",
        subject="Your {{ company_name }} investor portal",
        body="Hello {{ first_name }},\n\nYou can now view your loan positions, distributions, statements and tax documents online.\n"
             "Set your password here: {{ invite_link }}\n\nThis link works once and expires in {{ expires_days }} days.\n\n"
             + SIGN,
        fields=[("invite_link", "One-time link to set a password"), ("expires_days", "Days until the link expires")],
        sample=dict(invite_link="https://loans.example.com/investor/invite/abc123", expires_days=7)),
    "portal_password_reset": dict(
        name="Borrower password reset", audience="borrower", setting="",
        when="When someone clicks \"Forgot your password?\" on the borrower portal sign-in page, or staff send a reset link.",
        subject="Reset your {{ company_name }} borrower portal password",
        body="Hello {{ first_name }},\n\nWe received a request to reset your {{ company_name }} borrower portal password. Choose a new "
             "password here:\n{{ reset_link }}\n\nThe link works once and expires in {{ expires_minutes }} minutes."
             "{% if account_count > 1 %} The new password will sign you in to all {{ account_count }} accounts that use this "
             "email.{% endif %}\n\n\nIf you didn't ask for this, ignore this email — your password won't change.\n\n" + SIGN,
        fields=[("reset_link", "One-time link to choose a new password"), ("expires_minutes", "Minutes until it expires"),
                ("account_count", "How many accounts share this email")],
        sample=dict(reset_link="https://loans.example.com/portal/invite/abc123", expires_minutes=60,
                    account_count=1)),
    "investor_password_reset": dict(
        name="Investor password reset", audience="investor", setting="",
        when="When someone clicks \"Forgot your password?\" on the investor portal sign-in page, or staff send a reset link.",
        subject="Reset your {{ company_name }} investor portal password",
        body="Hello {{ first_name }},\n\nWe received a request to reset your {{ company_name }} investor portal password. Choose a new "
             "password here:\n{{ reset_link }}\n\nThe link works once and expires in {{ expires_minutes }} minutes."
             "{% if account_count > 1 %} The new password will sign you in to all {{ account_count }} accounts that use this "
             "email.{% endif %}\n\n\nIf you didn't ask for this, ignore this email — your password won't change.\n\n" + SIGN,
        fields=[("reset_link", "One-time link to choose a new password"), ("expires_minutes", "Minutes until it expires"),
                ("account_count", "How many accounts share this email")],
        sample=dict(reset_link="https://loans.example.com/investor/invite/abc123", expires_minutes=60,
                    account_count=1)),
    "portal_login_code": dict(
        name="Borrower sign-in code", audience="borrower", setting="portal_2fa",
        when="At sign-in to the borrower portal when two-step verification is on.",
        subject="Your {{ company_name }} sign-in code: {{ code }}",
        body="Hello {{ first_name }},\n\nYour {{ company_name }} borrower portal sign-in code is:\n\n    {{ code }}\n\n"
             "It expires in {{ expires_minutes }} minutes. If you didn't just try to sign in, change your password and "
             "call us at {{ company_phone }}.\n\n{{ company_name }}\n",
        fields=[("code", "The 6-digit code"), ("expires_minutes", "Minutes until it expires")],
        sample=dict(code="482913", expires_minutes=10)),
    "document_shared": dict(
        name="Document shared with borrower", audience="borrower", setting="",
        when="When staff share loan documents in the borrower portal and choose to email the borrower.",
        subject="{{ 'New documents' if documents|length > 1 else 'A new document' }} for loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nWe've added {{ 'these documents' if documents|length > 1 else 'a document' }} "
             "for loan {{ loan_number }}{% if property %} ({{ property }}){% endif %} to your borrower portal:\n\n"
             "{% for d in documents %}  - {{ d.description }}{{ ' (' ~ d.type ~ ')' if d.type }}\n{% endfor %}\n\n"
             "{% if portal_link %}Sign in to view or download {{ 'them' if documents|length > 1 else 'it' }}: "
             "{{ portal_link }}\n\n{% endif %}" + SIGN,
        fields=[("loan_number", "Loan number"), ("property", "Property address"),
                ("documents", "List — loop: {% for d in documents %}{{ d.description }} ({{ d.type }}){% endfor %} "
                              "(also d.date, d.file_name)"),
                ("portal_link", "Borrower portal link")],
        sample=dict(loan_number="HL-2401", property="14 Birch Ln, Springfield NJ",
                    documents=[dict(description="Recorded deed of trust", type="Deed of trust / mortgage",
                                    date=_D(), file_name="Recorded Deed of Trust.pdf")],
                    portal_link="https://loans.example.com/portal")),
    "document_shared_investor": dict(
        name="Document shared with investor", audience="investor", setting="",
        when="When staff share loan documents with a loan's investors and choose to email them.",
        subject="{{ 'New documents' if documents|length > 1 else 'A new document' }} for loan {{ loan_number }}",
        body="Hello {{ first_name }},\n\nWe've added {{ 'these documents' if documents|length > 1 else 'a document' }} "
             "for loan {{ loan_number }}{% if property %} ({{ property }}){% endif %} to your investor portal:\n\n"
             "{% for d in documents %}  - {{ d.description }}{{ ' (' ~ d.type ~ ')' if d.type }}\n{% endfor %}\n\n"
             "{% if portal_link %}Sign in to view or download {{ 'them' if documents|length > 1 else 'it' }}: "
             "{{ portal_link }}\n\n{% endif %}" + SIGN,
        fields=[("loan_number", "Loan number"), ("property", "Property address"),
                ("documents", "List — loop: {% for d in documents %}{{ d.description }} ({{ d.type }}){% endfor %} "
                              "(also d.date, d.file_name)"),
                ("portal_link", "Investor portal link")],
        sample=dict(loan_number="HL-2401", property="14 Birch Ln, Springfield NJ",
                    documents=[dict(description="Appraisal 2026", type="Appraisal & valuation", date=_D(),
                                    file_name="Appraisal 2026.pdf")],
                    portal_link="https://loans.example.com/investor")),
    "investor_login_code": dict(
        name="Investor sign-in code", audience="investor", setting="investor_2fa",
        when="At sign-in to the investor portal when two-step verification is on.",
        subject="Your {{ company_name }} sign-in code: {{ code }}",
        body="Hello {{ first_name }},\n\nYour {{ company_name }} investor portal sign-in code is:\n\n    {{ code }}\n\n"
             "It expires in {{ expires_minutes }} minutes. If you didn't just try to sign in, change your password and "
             "call us at {{ company_phone }}.\n\n{{ company_name }}\n",
        fields=[("code", "The 6-digit code"), ("expires_minutes", "Minutes until it expires")],
        sample=dict(code="482913", expires_minutes=10)),
}

# Starter custom templates, added once per company (deleting one keeps it deleted).
STARTERS = [
    dict(name="General announcement", audience="borrower", subject="An update from {{ company_name }}",
         body="Hello {{ first_name }},\n\n[Your message here]\n\nIf you have any questions, call us at {{ company_phone }}.\n\n"
              "{{ company_name }}\n"),
    dict(name="Payment reminder (all loans)", audience="borrower", subject="Upcoming payment — {{ company_name }}",
         body="Hello {{ first_name }},\n\nThis is a reminder of your upcoming loan payment{{ 's' if loans|length > 1 }}:\n\n"
              "{% for l in loans %}  Loan {{ l.loan_number }}: {{ l.amount_due|usd }} due {{ l.next_due_date|d }}\n{% endfor %}\n"
              "{% if portal_link %}Pay online at {{ portal_link }}\n{% endif %}\n" + SIGN),
    dict(name="Office closure", audience="borrower", subject="{{ company_name }} office closure",
         body="Hello {{ first_name }},\n\nOur office will be closed on [date]. Payments received that day will be posted the next "
              "business day with no late charge.\n\n{{ company_name }}\n"),
    dict(name="Investor update", audience="investor", subject="Investor update from {{ company_name }}",
         body="Hello {{ first_name }},\n\n[Your message here]\n\nYour current funded balance is {{ funded_balance|usd }} across "
              "{{ positions|length }} loan{{ 's' if positions|length != 1 }}.\n{% if portal_link %}\nView your positions "
              "and statements at {{ portal_link }}\n{% endif %}\n" + SIGN),
]

# Merge fields available to custom templates (mass notices), by audience.
CUSTOM_FIELDS = {
    "borrower": [("loan_numbers", "All of the borrower's loan numbers"), ("amount_due", "Total due across their loans"),
                 ("next_due_date", "Earliest next due date"), ("principal_balance", "Total principal balance"),
                 ("loans", "List — loop: {% for l in loans %}{{ l.loan_number }} {{ l.amount_due|usd }} due "
                           "{{ l.next_due_date|d }}{% endfor %} (also l.principal_balance, l.days_late, l.maturity_date, "
                           "l.collateral, l.rate)"),
                 ("portal_link", "Borrower portal link")],
    "investor": [("funded_balance", "Total funded balance"),
                 ("positions", "List — loop: {% for p in positions %}{{ p.loan_number }} {{ p.balance|usd }} at "
                               "{{ p.rate|pct }}{% endfor %} (also p.collateral, p.maturity_date, p.days_late)"),
                 ("portal_link", "Investor portal link")],
}
CUSTOM_SAMPLE = {
    "borrower": dict(loan_numbers="HL-2401", amount_due=Decimal("2312.35"), next_due_date=_D() + timedelta(days=15),
                     principal_balance=Decimal("250000"), portal_link="https://loans.example.com/portal",
                     loans=[dict(loan_number="HL-2401", amount_due=Decimal("2312.35"), next_due_date=_D() + timedelta(days=15),
                                 principal_balance=Decimal("250000"), days_late=0, maturity_date=_D() + timedelta(days=200),
                                 collateral="12 Elm St", rate=Decimal("0.11"))]),
    "investor": dict(funded_balance=Decimal("540000"), portal_link="https://loans.example.com/investor",
                     positions=[dict(loan_number="HL-2401", balance=Decimal("150000"), rate=Decimal("0.09"),
                                     collateral="12 Elm St", maturity_date=_D() + timedelta(days=200), days_late=0)]),
}


def ensure_templates(db):
    upgrade_greetings(db)
    have = {t.key for t in db.query(NotificationTemplate).filter(NotificationTemplate.system.is_(True))}
    for key, d in SYSTEM.items():
        if key not in have:
            db.add(NotificationTemplate(key=key, name=d["name"], audience=d["audience"], system=True,
                                        subject=d["subject"], body=d["body"]))
    if get_settings(db).get("custom_templates_seeded") != "1":
        names = {t.name for t in db.query(NotificationTemplate).filter(NotificationTemplate.system.is_(False))}
        for t in STARTERS:
            if t["name"] not in names:
                db.add(NotificationTemplate(key="", system=False, **t))
        set_setting(db, "custom_templates_seeded", "1")
    db.flush()


def _legacy(text: str) -> str:
    """The wording before emails greeted people by first name (1.3.0 and earlier)."""
    return text.replace("Hello {{ first_name }},", "Hello {{ name }},")


def upgrade_greetings(db):
    """Templates nobody edited move to the first-name greeting; edited ones are left alone."""
    defaults = {k: d["body"] for k, d in SYSTEM.items()}
    starters = {t["name"]: t["body"] for t in STARTERS}
    for t in db.query(NotificationTemplate).filter(NotificationTemplate.body.like("%Hello {{ name }},%")):
        new = defaults.get(t.key) if t.system else starters.get(t.name)
        if new and t.body == _legacy(new):
            t.body = new


def template(db, key: str) -> NotificationTemplate:
    t = db.query(NotificationTemplate).filter(NotificationTemplate.key == key,
                                              NotificationTemplate.system.is_(True)).first()
    if t and key in SYSTEM and t.body == _legacy(SYSTEM[key]["body"]) and t.body != SYSTEM[key]["body"]:
        t.body = SYSTEM[key]["body"]
    if not t:
        ensure_templates(db)
        t = db.query(NotificationTemplate).filter(NotificationTemplate.key == key).first()
    return t


def is_customized(t: NotificationTemplate) -> bool:
    d = SYSTEM.get(t.key)
    return bool(d) and (t.subject != d["subject"] or t.body != d["body"])


def sample_context(db, t: NotificationTemplate) -> dict:
    from .notifications import company_ctx
    ctx = {**_sample_common("Keystone Income Fund I" if t.audience == "investor" else "Maple Street Builders LLC"),
           **company_ctx(db)}
    ctx.update(SYSTEM[t.key]["sample"] if t.system and t.key in SYSTEM else CUSTOM_SAMPLE.get(t.audience, {}))
    return ctx


def render_system(db, key: str, ctx: dict) -> tuple[str, str]:
    """Subject and body for an automatic email; falls back to the built-in wording if the edited one is broken."""
    from .notifications import company_ctx
    full = {**company_ctx(db), **ctx}
    t = template(db, key)
    try:
        return render(t.subject, full).strip(), render(t.body, full)
    except Exception:  # noqa: BLE001
        log.exception("template %s failed to render; using the default", key)
        d = SYSTEM[key]
        return render(d["subject"], full).strip(), render(d["body"], full)


def send_system(db, key: str, to: str, ctx: dict, loan_id=None, attachments=None) -> tuple[bool, str]:
    subject, body = render_system(db, key, ctx)
    return send_email(db, to, subject, body, key, loan_id, attachments=attachments)
