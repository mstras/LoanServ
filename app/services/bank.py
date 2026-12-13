"""Bank accounts entered by staff or by borrowers/investors in the portals.

Investor deposit accounts changed in the portal are held for staff approval by default (setting
investor_bank_changes), because a hijacked portal login could otherwise redirect distributions.
Every change emails the account holder (and the company's email address) so an unexpected change is
noticed right away.
"""
from __future__ import annotations

from ..models import AchAuthorization, Borrower, Investor, Loan, now
from ..security import decrypt, encrypt
from . import email_templates as et
from . import nacha
from .common import audit, get_settings, send_email
from .parties import party_ctx


def clean(routing: str, account: str, account2: str | None = None) -> tuple[str, str]:
    routing = (routing or "").strip()
    account = (account or "").strip().replace(" ", "").replace("-", "")
    if not nacha.valid_routing(routing):
        raise ValueError("That routing number is not valid — it's the 9-digit number at the bottom left of a check.")
    if not account.isalnum() or not 4 <= len(account) <= 17:
        raise ValueError("Enter an account number of 4 to 17 digits.")
    if account2 is not None and account != (account2 or "").strip().replace(" ", "").replace("-", ""):
        raise ValueError("The two account numbers don't match.")
    return routing, account


def _alert_staff(db, subject: str, body: str):
    to = get_settings(db).get("company_email")
    if to:
        send_email(db, to, subject, body, "bank_change_alert")


# ------------------------------------------------------------------ investors
def set_investor_bank(db, inv: Investor, routing: str, account: str, account_type: str, actor: str):
    inv.routing, inv.account_enc, inv.account_last4 = routing, encrypt(account), account[-4:]
    inv.account_type = account_type if account_type in ("checking", "savings") else "checking"
    inv.bank_updated_at, inv.bank_updated_by = now(), actor
    clear_pending(inv)
    audit(db, actor, "investor.bank_change", "investor", inv.id, f"{routing} ****{account[-4:]}")


def clear_pending(inv: Investor):
    inv.pending_routing = inv.pending_account_enc = inv.pending_last4 = inv.pending_from = ""
    inv.pending_at = None


def investor_portal_change(db, inv: Investor, routing: str, account: str, account_type: str, ip: str) -> str:
    """Returns 'applied' or 'pending'."""
    mode = get_settings(db).get("investor_bank_changes") or "review"
    if mode == "off":
        raise ValueError("Bank changes can't be made online — please contact us.")
    actor = f"investor portal:{inv.email}"
    if mode == "immediate":
        set_investor_bank(db, inv, routing, account, account_type, actor)
        status = "applied"
    else:
        inv.pending_routing, inv.pending_account_enc, inv.pending_last4 = routing, encrypt(account), account[-4:]
        inv.pending_type = account_type if account_type in ("checking", "savings") else "checking"
        inv.pending_at, inv.pending_from = now(), ip[:100]
        audit(db, actor, "investor.bank_change_requested", "investor", inv.id, f"{routing} ****{account[-4:]} from {ip}")
        status = "pending"
    et.send_system(db, "bank_change_investor", inv.email, {
        **party_ctx(inv), "account_last4": account[-4:], "account_type": account_type,
        "pending": status == "pending"})
    _alert_staff(db, f"Investor bank account {'change requested' if status == 'pending' else 'changed'}: {inv.name}",
                 f"{inv.name} {'asked to change' if status == 'pending' else 'changed'} their deposit account in the "
                 f"investor portal to {account_type} ••••{account[-4:]} (from {ip}).\n"
                 + ("Review it on the investor's page before the next distribution file.\n" if status == "pending" else ""))
    return status


def approve_pending(db, inv: Investor, actor: str):
    if not inv.pending_account_enc:
        raise ValueError("No pending bank change.")
    set_investor_bank(db, inv, inv.pending_routing, decrypt(inv.pending_account_enc), inv.pending_type, actor)


def reject_pending(db, inv: Investor, actor: str):
    audit(db, actor, "investor.bank_change_rejected", "investor", inv.id, f"****{inv.pending_last4}")
    clear_pending(inv)


# ------------------------------------------------------------------ borrowers
def add_borrower_account(db, b: Borrower, loans: list[Loan], *, name: str, routing: str, account: str,
                         account_type: str, autopay: bool, draft_day: int, ip: str) -> list[AchAuthorization]:
    """Save a borrower's bank account on each chosen loan; with autopay it replaces any existing automatic draft."""
    if not loans:
        raise ValueError("Choose at least one loan.")
    draft_day = min(max(draft_day, 1), 28)
    out = []
    for loan in loans:
        if autopay:
            for a in loan.ach_authorizations:
                if a.active and a.recurring:
                    a.active = False
        a = AchAuthorization(loan_id=loan.id, account_name=(name or b.name)[:100], routing=routing,
                             account_enc=encrypt(account), account_last4=account[-4:],
                             account_type=account_type if account_type in ("checking", "savings") else "checking",
                             recurring=autopay, amount_mode="regular", draft_day=draft_day,
                             sec_code="WEB", authorized_via=f"portal {ip}"[:100])
        db.add(a)
        out.append(a)
    db.flush()
    audit(db, f"portal:{b.email}", "portal.bank_add", "borrower", b.id,
          f"****{account[-4:]} loans {','.join(l.loan_number for l in loans)} autopay={autopay}")
    nums = ", ".join(l.loan_number for l in loans)
    et.send_system(db, "bank_change_borrower", b.email, {
        **party_ctx(b), "account_last4": account[-4:], "account_type": account_type,
        "loan_numbers": nums, "autopay": autopay, "draft_day": draft_day, "removed": False})
    if autopay:
        _alert_staff(db, f"Autopay set up online: {b.name}",
                     f"{b.name} set up automatic payments for loan{'s' if ',' in nums else ''} {nums} from ••••{account[-4:]} on day "
                     f"{draft_day} (from {ip}).\n")
    return out


def remove_borrower_account(db, b: Borrower, a: AchAuthorization):
    a.active = False
    audit(db, f"portal:{b.email}", "portal.bank_remove", "loan", a.loan_id, f"****{a.account_last4}")
    et.send_system(db, "bank_change_borrower", b.email, {
        **party_ctx(b), "account_last4": a.account_last4, "account_type": a.account_type,
        "loan_numbers": a.loan.loan_number, "autopay": a.recurring, "draft_day": a.draft_day, "removed": True})
