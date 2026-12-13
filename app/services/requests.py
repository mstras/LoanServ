"""Portal requests: borrower payoff statements and investor returns of capital."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
import re

from .. import config
from ..models import Investor, Loan, Participation, ServiceRequest, now
from . import email_templates as et
from .common import audit, get_settings, send_email
from .parties import party_ctx

KINDS = {"payoff": "Payoff statement", "capital_return": "Return of funds"}
STATUSES = {"new": "New", "in_progress": "In progress", "completed": "Completed", "declined": "Declined",
            "cancelled": "Cancelled"}
PAYOFF_REASONS = ["Sale of the property", "Refinance", "Paying off with my own funds", "Just checking the balance",
                  "Other"]


def open_count(db) -> int:
    return db.query(ServiceRequest).filter(ServiceRequest.status.in_(("new", "in_progress"))).count()


def _alert_staff(db, r: ServiceRequest):
    to = get_settings(db).get("company_email")
    if not to:
        return
    if r.kind == "payoff":
        body = (f"{r.borrower.name} requested a payoff statement for loan {r.loan.loan_number}, good through "
                f"{r.requested_date:%m/%d/%Y}.\nReason: {r.reason}\n"
                + (f"Send a copy to: {r.contact_name} {r.contact_email} {r.contact_phone}\n" if r.contact_email else "")
                + (f"Notes: {r.notes}\n" if r.notes else ""))
    else:
        body = (f"{r.investor.name} requested a return of "
                f"{'their full balance' if r.amount is None else f'${r.amount:,.2f}'} "
                f"from {'loan ' + r.loan.loan_number if r.loan else 'all positions'} by {r.method or 'ACH'}"
                f"{f' on {r.requested_date:%m/%d/%Y}' if r.requested_date else ''}.\n"
                + (f"Notes: {r.notes}\n" if r.notes else ""))
    send_email(db, to, f"New portal request: {KINDS[r.kind]} — {r.who.name}", body + "\nOpen the Requests page to handle it.\n",
               "request_alert")


# ------------------------------------------------------------------ payoff
def create_payoff(db, b, loan: Loan, good_through: date, reason: str, contact_name="", contact_email="",
                  contact_phone="", notes="", ip="") -> ServiceRequest:
    if loan.borrower_id != b.id or loan.status != "active":
        raise ValueError("That loan isn't active.")
    if good_through < date.today():
        raise ValueError("Choose a payoff date today or later.")
    if any(r.is_open for r in db.query(ServiceRequest).filter_by(kind="payoff", loan_id=loan.id)):
        raise ValueError("A payoff request for this loan is already open — we'll be in touch shortly.")
    contact_email = (contact_email or "").strip()[:200]
    if contact_email and not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", contact_email):
        raise ValueError("Enter a single valid email address for the closing contact.")
    r = ServiceRequest(kind="payoff", borrower_id=b.id, loan_id=loan.id, requested_date=good_through,
                       reason=reason[:100], contact_name=contact_name[:200], contact_email=contact_email,
                       contact_phone=contact_phone[:50], notes=notes[:2000], submitted_from=ip[:100])
    db.add(r)
    db.flush()
    audit(db, f"portal:{b.email}", "request.payoff", "loan", loan.id, f"good through {good_through}")
    if b.email:
        et.send_system(db, "payoff_request_received", b.email, {
            **party_ctx(b), "loan_number": loan.loan_number, "good_through": good_through,
            "reason": r.reason}, loan_id=loan.id)
    _alert_staff(db, r)
    return r


def complete_payoff(db, r: ServiceRequest, good_through: date, actor: str, send_to_contact: bool = True,
                    message: str = "", extra: list[dict] | None = None) -> int:
    """Generate the payoff statement, email it to the borrower (and the closing agent), and close the request."""
    if not r.is_open:
        raise ValueError("This request is already closed.")
    from .documents import payoff_context, payoff_letter_pdf
    loan, b = r.loan, r.borrower
    pctx = payoff_context(db, loan, good_through, extra)
    pdf = payoff_letter_pdf(db, loan, good_through, extra=extra)
    folder = config.company_storage() / "payoffs"
    folder.mkdir(parents=True, exist_ok=True)
    safe_num = re.sub(r"[^A-Za-z0-9._-]", "_", loan.loan_number) or str(loan.id)
    path = folder / f"payoff_{safe_num}_{good_through:%Y%m%d}_{r.id}.pdf"
    path.write_bytes(pdf)
    ctx = {**party_ctx(b), "loan_number": loan.loan_number, "good_through": good_through,
           "payoff_amount": pctx["total"], "per_diem": pctx["per_diem"], "expires": pctx["expires"], "message": message}
    att = [(path.name, pdf, "application/pdf")]
    sent = 0
    extra_to = []
    if send_to_contact and r.contact_email and re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", r.contact_email.strip()):
        extra_to.append(r.contact_email.strip())
    for to in [b.email] + extra_to:
        if to:
            ok, _ = et.send_system(db, "payoff_letter", to, {**ctx, "email": to}, loan_id=loan.id, attachments=att)
            sent += bool(ok)
    r.status, r.document_path, r.result_amount = "completed", str(path), pctx["total"]
    r.requested_date, r.response = good_through, message
    r.handled_by, r.handled_at = actor, now()
    audit(db, actor, "request.payoff_sent", "loan", loan.id, f"${pctx['total']:,.2f} good through {good_through}")
    return sent


# ------------------------------------------------------------------ return of capital
def positions(inv: Investor, include_locked: bool = True) -> list[Participation]:
    """Funded dollar positions on active loans; without include_locked, only those past their lock-up."""
    return [p for p in inv.participations if p.pct is None and p.balance > 0 and p.loan.status == "active"
            and (include_locked or not p.is_locked())]


def locked_positions(inv: Investor) -> list[Participation]:
    return sorted((p for p in positions(inv) if p.is_locked()), key=lambda p: p.locked_until)


def create_capital_return(db, inv: Investor, loan: Loan | None, amount: Decimal | None, method: str,
                          requested_date: date | None, notes="", ip="") -> ServiceRequest:
    ps = positions(inv, include_locked=False)
    if loan is not None:
        locked = [p for p in positions(inv) if p.loan_id == loan.id and p.is_locked()]
        if locked:
            raise ValueError(f"Your funds in loan {loan.loan_number} can't be requested until "
                             f"{locked[0].locked_until:%m/%d/%Y}")
        ps = [p for p in ps if p.loan_id == loan.id]
        if not ps:
            raise ValueError("You don't have a funded position in that loan.")
    if not ps:
        nxt = locked_positions(inv)
        raise ValueError("None of your positions can be requested yet" +
                         (f" — the first becomes available {nxt[0].locked_until:%m/%d/%Y}" if nxt else ""))
    avail = sum(p.balance for p in ps)
    if amount is not None:
        if amount <= 0:
            raise ValueError("Enter an amount greater than zero.")
        if amount > avail:
            raise ValueError(f"That's more than the ${avail:,.2f} available to request"
                             + (" (some positions are still in their lock-up period)" if locked_positions(inv) else ""))
    method = method if method in ("ach", "check", "wire") else "ach"
    if method == "ach" and not (inv.routing and inv.account_enc):
        raise ValueError("Add a deposit account first, or choose check or wire.")
    r = ServiceRequest(kind="capital_return", investor_id=inv.id, loan_id=loan.id if loan else None, amount=amount,
                       method=method, requested_date=requested_date, notes=notes[:2000], submitted_from=ip[:100])
    db.add(r)
    db.flush()
    audit(db, f"investor portal:{inv.email}", "request.capital_return", "investor", inv.id,
          f"{'full' if amount is None else amount} {loan.loan_number if loan else 'all'} {method}")
    if inv.email:
        et.send_system(db, "return_request_received", inv.email, {
            **party_ctx(inv), "amount": amount, "full_balance": amount is None,
            "loan_number": loan.loan_number if loan else "", "method": method.upper() if method == "ach" else method,
            "requested_date": requested_date})
    _alert_staff(db, r)
    return r


def complete_capital_return(db, r: ServiceRequest, amounts: dict[int, Decimal], eff: date, pay_by: str, actor: str,
                            reference: str = "", notify: bool = True) -> list[str]:
    """Return capital on each participation id -> amount, then close the request."""
    if not r.is_open:
        raise ValueError("This request is already closed.")
    from .capital import return_capital
    msgs, total = [], Decimal("0")
    for pid, amt in amounts.items():
        if not amt:
            continue
        p = db.get(Participation, pid)
        if not p or p.investor_id != r.investor_id:
            raise ValueError("That position doesn't belong to this investor.")
        msgs.append(f"{p.loan.loan_number}: " + return_capital(db, p.loan, p, amt, eff, pay_by, actor, reference=reference,
                                                               notify=notify, memo=f"Return of capital (request #{r.id})"))
        total += amt
    if not total:
        raise ValueError("Enter an amount to return on at least one loan.")
    r.status, r.result_amount, r.handled_by, r.handled_at = "completed", total, actor, now()
    r.method = pay_by
    audit(db, actor, "request.capital_returned", "investor", r.investor_id, f"${total:,.2f} {pay_by}")
    return msgs


# ------------------------------------------------------------------ shared
def decline(db, r: ServiceRequest, reason: str, actor: str):
    r.status, r.response, r.handled_by, r.handled_at = "declined", reason, actor, now()
    who = r.who
    if who and who.email:
        key = "payoff_request_declined" if r.kind == "payoff" else "return_request_declined"
        et.send_system(db, key, who.email, {**party_ctx(who), "reason": reason,
                                            "loan_number": r.loan.loan_number if r.loan else ""})
    audit(db, actor, "request.declined", "request", r.id, reason[:200])


def cancel(db, r: ServiceRequest, actor: str):
    if not r.is_open:
        raise ValueError("This request can no longer be canceled.")
    r.status, r.handled_by, r.handled_at = "cancelled", actor, now()
    audit(db, actor, "request.cancelled", "request", r.id)


def document(r: ServiceRequest) -> Path | None:
    p = Path(r.document_path) if r.document_path else None
    return p if p and p.exists() and config.company_storage().resolve() in p.resolve().parents else None
