"""Returning an investor's capital on a loan (from the loan's Investors tab or an approved portal request)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from ..db import lock_company_write, money
from ..models import Loan, Participation
from . import draws


def return_capital(db, loan: Loan, p: Participation, amount: Decimal, eff: date, pay_by: str, actor: str,
                   reference: str = "", notify: bool = True, memo: str = "", kind: str = "paydown") -> str:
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
        draws.add_funding(db, loan, p.investor_id, -amount, eff, actor, kind=kind,
                          memo=memo or "Return of capital (ACH)", record_trust=False)
        notifications.queue_capital_return(db, loan, p.investor, amount, eff)
        return (f"${amount:,.2f} return of capital queued for {p.investor.name}'s next ACH credit file — the deposit "
                "notice goes out with that file")
    draws.add_funding(db, loan, p.investor_id, -amount, eff, actor, kind=kind,
                      memo=memo or (f"Return of capital ({pay_by})" if pay_by in ("check", "wire") else ""))
    msg = f"${amount:,.2f} returned to {p.investor.name}"
    if pay_by in ("check", "wire") and notify:
        db.flush()
        notifications.send_payment_notice(db, p.investor, [], [(loan, amount)], eff, pay_by, reference, actor)
        msg += " — payment notice emailed"
    return msg


END_METHODS = {"ach": "by ACH", "check": "by check", "wire": "by wire", "outside": "settled outside LoanServ"}


def end_participation(db, loan: Loan, p: Participation, eff: date, pay_by: str, actor: str, reference: str = "",
                      notify: bool = True, memo: str = "") -> str:
    """Take an investor out of a loan without moving their position to another investor; the house takes it.

    Dollar position: their remaining balance comes back to the house on `eff` — paid by ACH, check or wire
    (a return of capital), or settled outside LoanServ (no money recorded here). Percentage share: it stops
    for payments on or after `eff`. Either way the participation stays, so past distributions, statements
    and 1099s don't change."""
    from datetime import date as _date

    from ..models import Transaction
    from ..services.common import audit
    from . import servicing
    lock_company_write(db)
    if not db.is_modified(p):
        db.refresh(p)
    if p.ended_on:
        raise ValueError(f"{p.investor.name}'s participation already ended on {p.ended_on:%m/%d/%Y}.")
    if eff > _date.today():
        raise ValueError("The end date can't be in the future.")
    name = p.investor.name
    if p.pct is not None:
        p.ended_on = eff
        p.locked_until = None
        db.flush()
        if not loan.frozen:
            servicing.rebuild(db, loan)  # payments on or after the date go to the house
        share = format((p.pct * 100).normalize(), "f")
        msg = f"{name}'s {share}% share ended on {eff:%m/%d/%Y}. Payments from that date go to the house"
    else:
        if pay_by not in END_METHODS:
            raise ValueError("Choose how their balance was paid back.")
        later = (db.query(Transaction.effective_date).filter(
            Transaction.loan_id == loan.id, Transaction.type == "payment", Transaction.reversed.is_(False),
            Transaction.effective_date > eff).order_by(Transaction.effective_date.desc()).first())
        if later:
            raise ValueError(f"A payment was posted on {later[0]:%m/%d/%Y}, after that date. End the participation "
                             "on or after the last payment so their balance is final.")
        bal = money(p.balance)
        if bal > 0:
            if pay_by == "outside":
                draws.add_funding(db, loan, p.investor_id, -bal, eff, actor, kind="exit",
                                  memo=memo or "Participation ended; settled outside LoanServ", record_trust=False)
                msg = f"{name} is out of the loan as of {eff:%m/%d/%Y}. Their ${bal:,.2f} went to the house"
            else:
                msg = return_capital(db, loan, p, bal, eff, pay_by, actor, reference=reference, notify=notify,
                                     memo=memo or f"Participation ended ({pay_by})", kind="exit")
                msg = f"{name} is out of the loan as of {eff:%m/%d/%Y}: {msg[0].lower()}{msg[1:]}"
        else:
            msg = f"{name} is out of the loan as of {eff:%m/%d/%Y}"
        db.flush()
        db.refresh(p)
        p.ended_on = eff
        p.locked_until = None
    audit(db, actor, "participation.end", "loan", loan.id,
          f"{name}, {eff:%m/%d/%Y}" + (f", {END_METHODS.get(pay_by)}" if p.pct is None else ""))
    return msg
