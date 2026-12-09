"""Notifications: mass emails to borrowers or investors, and investor deposit notices.

Messages are templates with merge fields ({{ name }}, {{ amount_due|usd }}, loops over {{ loans }} …),
rendered per recipient in a sandbox so a template can't reach anything but the values given to it.
Each send is stored (Notification + one NotificationRecipient per person, with the exact text sent),
delivered by email in the background, and shown in the borrower / investor portal.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from jinja2 import TemplateSyntaxError, Undefined
from jinja2.sandbox import SandboxedEnvironment

from .. import config
from ..models import (AchBatch, AchEntry, Borrower, Distribution, Investor, Loan, Notification,
                      NotificationRecipient, NotificationTemplate, Participation, now)
from ..templating import fdate, pct, usd
from . import servicing
from .common import audit, get_settings, send_email
from .investors import investor_rate

log = logging.getLogger("loanserv.notifications")
ZERO = Decimal("0.00")


class _Blank(Undefined):
    """Unknown merge fields render as nothing instead of failing the whole send."""
    def __str__(self):
        return ""


env = SandboxedEnvironment(undefined=_Blank, autoescape=False, trim_blocks=True, lstrip_blocks=True)
env.filters.update(usd=usd, d=fdate, pct=pct)


class TemplateError(ValueError):
    pass


def check(text: str):
    try:
        env.from_string(text)
    except TemplateSyntaxError as e:
        raise TemplateError(f"Template error on line {e.lineno}: {e.message}") from e


def render(text: str, ctx: dict) -> str:
    check(text)
    return env.from_string(text).render(**ctx).strip() + "\n"


# ------------------------------------------------------------------ built-in templates
DEPOSIT_BODY = """Hello {{ name }},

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
{{ company_name }}
{{ company_phone }}
"""

DEFAULT_TEMPLATES = [
    dict(key="deposit_notice", name="Deposit notice", audience="investor", system=True,
         subject="{{ company_name }}: deposit of {{ amount|usd }} on {{ effective_date|d }}", body=DEPOSIT_BODY),
    dict(key="", name="General announcement", audience="borrower",
         subject="An update from {{ company_name }}",
         body="Hello {{ name }},\n\n[Your message here]\n\nIf you have any questions, call us at {{ company_phone }}.\n\n"
              "{{ company_name }}\n"),
    dict(key="", name="Payment reminder (all loans)", audience="borrower",
         subject="Upcoming payment — {{ company_name }}",
         body="Hello {{ name }},\n\nThis is a reminder of your upcoming loan payment{{ 's' if loans|length > 1 }}:\n\n"
              "{% for l in loans %}  Loan {{ l.loan_number }}: {{ l.amount_due|usd }} due {{ l.next_due_date|d }}\n{% endfor %}\n"
              "{% if portal_link %}Pay online at {{ portal_link }}\n{% endif %}\n{{ company_name }}\n{{ company_phone }}\n"),
    dict(key="", name="Office closure", audience="borrower",
         subject="{{ company_name }} office closure",
         body="Hello {{ name }},\n\nOur office will be closed on [date]. Payments received that day will be posted the next "
              "business day with no late charge.\n\n{{ company_name }}\n"),
    dict(key="", name="Investor update", audience="investor",
         subject="Investor update from {{ company_name }}",
         body="Hello {{ name }},\n\n[Your message here]\n\nYour current funded balance is {{ funded_balance|usd }} across "
              "{{ positions|length }} loan{{ 's' if positions|length != 1 }}.\n{% if portal_link %}\nView your positions "
              "and statements at {{ portal_link }}\n{% endif %}\n{{ company_name }}\n{{ company_phone }}\n"),
]


def ensure_templates(db):
    have = {(t.key or t.name) for t in db.query(NotificationTemplate)}
    for t in DEFAULT_TEMPLATES:
        if (t["key"] or t["name"]) not in have:
            db.add(NotificationTemplate(**t))
    db.flush()


def template(db, key: str) -> NotificationTemplate:
    ensure_templates(db)
    return db.query(NotificationTemplate).filter(NotificationTemplate.key == key).first()


# ------------------------------------------------------------------ merge-field context
def investor_portal_link():
    return config.portal_url("").replace("/portal", "/investor")


def company_ctx(db) -> dict:
    s = get_settings(db)
    return {"company_name": s.get("company_name", ""), "company_phone": s.get("company_phone", ""),
            "company_email": s.get("company_email", ""), "today": date.today()}


def borrower_ctx(db, b: Borrower, loans: list[Loan], base: dict) -> dict:
    s = get_settings(db)
    rows = []
    today = date.today()
    for loan in loans:
        if not loan.frozen:
            servicing.rebuild(db, loan)
        due = servicing.statement_due_date(loan, today) if loan.status == "active" else loan.next_due_date
        ad = servicing.amount_due(loan, due) if loan.status == "active" else None
        rows.append({"loan_number": loan.loan_number, "amount_due": ad["total"] if ad else ZERO, "next_due_date": due,
                     "principal_balance": loan.principal_balance, "collateral": loan.collateral,
                     "days_late": servicing.days_delinquent(loan, today), "maturity_date": loan.maturity_date,
                     "rate": loan.note_rate})
    return {**base, "name": b.name, "email": b.email, "loans": rows,
            "loan_numbers": ", ".join(r["loan_number"] for r in rows),
            "amount_due": sum((r["amount_due"] for r in rows), ZERO),
            "next_due_date": min((r["next_due_date"] for r in rows), default=None),
            "principal_balance": sum((r["principal_balance"] for r in rows), ZERO),
            "portal_link": config.portal_url() if s.get("portal_enabled") == "1" else ""}


def investor_ctx(db, inv: Investor, base: dict) -> dict:
    s = get_settings(db)
    pos = []
    for p in inv.participations:
        loan = p.loan
        if loan.status != "active":
            continue
        bal = p.balance if p.pct is None else p.pct * loan.principal_balance
        if bal <= 0:
            continue
        pos.append({"loan_number": loan.loan_number, "balance": bal, "rate": investor_rate(loan, p),
                    "collateral": loan.collateral, "maturity_date": loan.maturity_date,
                    "days_late": servicing.days_delinquent(loan)})
    return {**base, "name": inv.name, "email": inv.email, "positions": pos,
            "funded_balance": sum((x["balance"] for x in pos), ZERO),
            "portal_link": investor_portal_link() if s.get("investor_portal_enabled") == "1" else ""}


# ------------------------------------------------------------------ audiences
BORROWER_FILTERS = {"active": "Borrowers with active loans", "delinquent": "Delinquent borrowers",
                    "maturing": "Borrowers with loans maturing soon", "loans": "Borrowers on selected loans",
                    "all": "All borrowers (including paid off)"}
INVESTOR_FILTERS = {"active": "Investors with active positions", "loans": "Investors in selected loans",
                    "selected": "Selected investors", "all": "All investors"}


def borrower_audience(db, mode: str, days: int = 30, loan_ids=None) -> list[tuple[Borrower, list[Loan]]]:
    today = date.today()
    q = db.query(Loan)
    if mode != "all":
        q = q.filter(Loan.status == "active", Loan.frozen.is_(False))
    loans = q.all()
    if mode == "delinquent":
        for loan in loans:
            servicing.rebuild(db, loan)
        loans = [l for l in loans if servicing.days_delinquent(l, today) >= max(days, 1)]
    elif mode == "maturing":
        loans = [l for l in loans if l.maturity_date <= today + timedelta(days=days)]
    elif mode == "loans":
        ids = set(loan_ids or [])
        loans = [l for l in loans if l.id in ids]
    by_b = defaultdict(list)
    for loan in loans:
        by_b[loan.borrower_id].append(loan)
    out = [(db.get(Borrower, bid), sorted(ls, key=lambda l: l.loan_number)) for bid, ls in by_b.items()]
    return sorted(out, key=lambda x: x[0].name.lower())


def investor_audience(db, mode: str, loan_ids=None, investor_ids=None) -> list[Investor]:
    if mode == "all":
        invs = db.query(Investor).all()
    elif mode == "selected":
        invs = db.query(Investor).filter(Investor.id.in_(investor_ids or [])).all()
    else:
        q = db.query(Participation.investor_id).join(Loan).filter(Loan.status == "active")
        if mode == "loans":
            q = q.filter(Loan.id.in_(loan_ids or []))
        else:
            q = q.filter((Participation.balance > 0) | Participation.pct.isnot(None))
        ids = {i for (i,) in q.distinct()}
        invs = db.query(Investor).filter(Investor.id.in_(ids)).all() if ids else []
    return sorted(invs, key=lambda i: i.name.lower())


# ------------------------------------------------------------------ create & send
def create(db, *, kind: str, audience: str, subject: str, body: str, recipients: list[dict], actor: str,
           audience_desc: str = "", attachment_path: str = "", show_in_portal: bool = True,
           ach_batch_id: int | None = None) -> Notification:
    """recipients: [{"borrower": b | "investor": i, "ctx": {...}, "amount": Decimal}]"""
    check(subject)
    check(body)
    n = Notification(kind=kind, audience=audience, subject=subject, body=body, audience_desc=audience_desc,
                     attachment_path=attachment_path, show_in_portal=show_in_portal, ach_batch_id=ach_batch_id,
                     created_by=actor)
    db.add(n)
    db.flush()
    for r in recipients:
        person = r.get("borrower") or r.get("investor")
        email = (person.email or "").strip()
        db.add(NotificationRecipient(
            notification_id=n.id, borrower_id=r["borrower"].id if r.get("borrower") else None,
            investor_id=r["investor"].id if r.get("investor") else None, name=person.name, email=email,
            subject=render(subject, r["ctx"]).strip(), body=render(body, r["ctx"]), amount=r.get("amount", ZERO),
            status="queued" if email else "no_email"))
    db.flush()
    audit(db, actor, f"notification.{kind}", "notification", n.id, f"{audience} x{len(recipients)}: {audience_desc}")
    return n


def deliver(db, n: Notification) -> dict:
    """Email every queued recipient. Safe to call again: only queued/failed ones are retried."""
    attach = []
    if n.attachment_path and Path(n.attachment_path).exists():
        p = Path(n.attachment_path)
        attach = [(p.name.split("_", 1)[-1], p.read_bytes(),
                   "application/pdf" if p.suffix.lower() == ".pdf" else "application/octet-stream")]
    sent = failed = 0
    for r in n.recipients:
        if r.status not in ("queued", "failed"):
            continue
        ok, err = send_email(db, r.email, r.subject, r.body, f"notice_{n.kind}", attachments=attach)
        if ok:
            r.status, r.sent_at, r.error = "sent", now(), ""
            sent += 1
        else:
            r.status, r.error = "failed", err
            failed += 1
        db.commit()
    n.status, n.finished_at = "done", now()
    db.commit()
    return {"sent": sent, "failed": failed}


def deliver_in_background(db_key: str, slug: str, notification_id: int):
    from ..db import company_session

    def run():
        db = company_session(db_key, slug)
        try:
            deliver(db, db.get(Notification, notification_id))
        except Exception:  # noqa: BLE001
            log.exception("notification %s failed", notification_id)
        finally:
            db.close()
    threading.Thread(target=run, daemon=True).start()


def start(db, n: Notification, background=True):
    """Commit and deliver now (in a thread for web requests, inline for jobs and tests)."""
    from ..db import current_company
    db.commit()
    comp = current_company.get()
    if background and comp:
        from ..db import SystemSession
        from ..system_models import Company
        s = SystemSession()
        try:
            c = s.query(Company).filter(Company.slug == comp).first()
            key = c.db_key if c else comp
        finally:
            s.close()
        deliver_in_background(key, comp, n.id)
    else:
        deliver(db, n)


# ------------------------------------------------------------------ deposit notices
def _dist_items(dists) -> list[dict]:
    per = defaultdict(lambda: {"interest": ZERO, "principal": ZERO, "other": ZERO, "fee": ZERO, "net": ZERO})
    for d in dists:
        k = d.loan.loan_number if d.loan else "Other"
        a = per[k]
        a["interest"] += d.interest
        a["principal"] += d.principal
        a["other"] += d.other
        a["fee"] += d.servicing_fee
        a["net"] += d.net
    items = []
    for loan_no, a in sorted(per.items()):
        parts = [f"interest {usd(a['interest'] - a['fee'])}"]
        if a["principal"]:
            parts.append(f"principal {usd(a['principal'])}")
        if a["other"]:
            parts.append(f"other {usd(a['other'])}")
        items.append({"description": f"Loan {loan_no} distribution ({', '.join(parts)})", "amount": a["net"],
                      "loan_number": loan_no, "kind": "distribution", "interest": a["interest"] - a["fee"],
                      "principal": a["principal"], "other": a["other"]})
    return items


def deposit_recipients(db, batch: AchBatch) -> list[dict]:
    base = company_ctx(db)
    by_inv = defaultdict(list)
    for e in batch.entries:
        if e.investor_id and e.status not in ("cancelled", "returned"):
            by_inv[e.investor_id].append(e)
    out = []
    for inv_id, entries in by_inv.items():
        inv = db.get(Investor, inv_id)
        items = []
        for e in entries:
            if e.source == "capital":
                items.append({"description": e.memo or (f"Return of capital — loan {e.loan.loan_number}" if e.loan_id
                                                        else "Return of capital"),
                              "amount": e.amount, "kind": "capital",
                              "loan_number": e.loan.loan_number if e.loan_id else ""})
            else:
                items += _dist_items(db.query(Distribution).filter(Distribution.ach_entry_id == e.id).all())
        total = sum((e.amount for e in entries), ZERO)
        ctx = {**investor_ctx(db, inv, base), "amount": total, "items": items, "method": "ACH",
               "effective_date": batch.effective_date, "account_last4": entries[0].account_last4,
               "account_type": entries[0].account_type, "reference": ", ".join(e.trace_number for e in entries),
               "trace_numbers": [e.trace_number for e in entries]}
        out.append({"investor": inv, "ctx": ctx, "amount": total})
    return sorted(out, key=lambda r: r["investor"].name.lower())


def send_deposit_notices(db, batch: AchBatch, actor: str, background=True) -> Notification | None:
    recips = deposit_recipients(db, batch)
    if not recips:
        return None
    t = template(db, "deposit_notice")
    n = create(db, kind="deposit", audience="investor", subject=t.subject, body=t.body, recipients=recips,
               actor=actor, audience_desc=f"ACH credit file #{batch.id}, effective {batch.effective_date:%m/%d/%Y}",
               ach_batch_id=batch.id)
    batch.notified_at = now()
    start(db, n, background)
    return n


def send_payment_notice(db, inv: Investor, dists: list[Distribution], capital: list[tuple[Loan | None, Decimal]],
                        paid_date: date, method: str, reference: str, actor: str, background=True):
    """Notice for a distribution or return of funds paid by check or wire."""
    items = _dist_items(dists) + [{"description": f"Return of capital — loan {l.loan_number}" if l else "Return of capital",
                                   "amount": amt, "kind": "capital", "loan_number": l.loan_number if l else ""}
                                  for l, amt in capital]
    total = sum((i["amount"] for i in items), ZERO)
    if total <= 0:
        return None
    ctx = {**investor_ctx(db, inv, company_ctx(db)), "amount": total, "items": items, "method": method,
           "effective_date": paid_date, "reference": reference, "account_last4": inv.account_last4,
           "account_type": inv.account_type, "trace_numbers": []}
    t = template(db, "deposit_notice")
    n = create(db, kind="deposit", audience="investor", subject=t.subject, body=t.body,
               recipients=[{"investor": inv, "ctx": ctx, "amount": total}], actor=actor,
               audience_desc=f"{method} payment to {inv.name}")
    start(db, n, background)
    return n


def queue_capital_return(db, loan: Loan, inv: Investor, amount: Decimal, eff: date, memo: str = "") -> AchEntry:
    """Queue a return of capital as an ACH credit for the next investor credit file."""
    if not (inv.routing and inv.account_enc):
        raise ValueError(f"{inv.name} has no bank account on file for ACH")
    e = AchEntry(kind="credit", investor_id=inv.id, loan_id=loan.id, name=inv.name[:100], routing=inv.routing,
                 account_enc=inv.account_enc, account_last4=inv.account_last4, account_type=inv.account_type,
                 sec_code=inv.sec_code or "CCD", amount=amount, requested_date=eff, source="capital",
                 memo=memo or f"Return of capital — loan {loan.loan_number}", status="queued")
    db.add(e)
    db.flush()
    return e


def portal_notices(db, *, borrower_id: int | None = None, investor_id: int | None = None, limit: int = 50):
    """Notices to show one borrower or investor in their portal, newest first."""
    q = db.query(NotificationRecipient).join(Notification).filter(Notification.show_in_portal.is_(True))
    q = q.filter(NotificationRecipient.borrower_id == borrower_id) if borrower_id else \
        q.filter(NotificationRecipient.investor_id == investor_id)
    return q.order_by(Notification.created_at.desc()).limit(limit).all()
