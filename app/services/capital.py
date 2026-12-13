"""Returning an investor's capital on a loan (from the loan's Investors tab or an approved portal request)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from ..db import lock_company_write, money
from ..models import Loan, Participation
from . import draws


def return_capital(db, loan: Loan, p: Participation, amount: Decimal, eff: date, pay_by: str, actor: str,
                   reference: str = "", notify: bool = True, memo: str = "") -> str:
    """Reduce the investor's position by `amount` and pay it by ACH (queued for the next credit file), check,
    wire, or record only. Returns a short description of what happened."""
    from . import notifications
    lock_company_write(db)
    if not db.is_modified(p):
        db.refresh(p)
    amount = money(amount)
    if amount <= 0:
        raise ValueError("Enter an amount to return.")
    if p.pct is not None:
        raise ValueError("Percentage participations can't return capital — change the share instead.")
    if amount > p.balance:
        raise ValueError(f"Cannot return more than {p.investor.name}'s funded balance (${p.balance:,.2f}).")
    if pay_by == "ach":
        if not (p.investor.routing and p.investor.account_enc):
            raise ValueError(f"{p.investor.name} has no bank account on file for ACH.")
        draws.add_funding(db, loan, p.investor_id, -amount, eff, actor, kind="paydown",
                          memo=memo or "Return of capital (ACH)", record_trust=False)
        notifications.queue_capital_return(db, loan, p.investor, amount, eff)
        return (f"${amount:,.2f} return of capital queued for {p.investor.name}'s next ACH credit file — the deposit "
                "notice goes out with that file")
    draws.add_funding(db, loan, p.investor_id, -amount, eff, actor, kind="paydown",
                      memo=memo or (f"Return of capital ({pay_by})" if pay_by in ("check", "wire") else ""))
    msg = f"${amount:,.2f} returned to {p.investor.name}"
    if pay_by in ("check", "wire") and notify:
        db.flush()
        notifications.send_payment_notice(db, p.investor, [], [(loan, amount)], eff, pay_by, reference, actor)
        msg += " — payment notice emailed"
    return msg
