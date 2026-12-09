"""Trust (custodial) account ledger.

Live activity records itself here automatically: borrower payments in, draws / escrow disbursements /
suspense refunds / investor payouts out, investor funding in. Manual entries cover anything else
(bank fees, interest, transfers). Reconcile by marking entries cleared against the bank statement.
"""
from datetime import date
from decimal import Decimal

from sqlalchemy import func

from ..models import TrustAccount, TrustEntry

ZERO = Decimal("0.00")


def default_account(db) -> TrustAccount | None:
    acct = db.query(TrustAccount).filter(TrustAccount.active.is_(True), TrustAccount.is_default.is_(True)).first()
    return acct or db.query(TrustAccount).filter(TrustAccount.active.is_(True)).order_by(TrustAccount.id).first()


def record(db, amount: Decimal, entry_date: date, *, kind: str | None = None, reference: str = "", payee: str = "",
           memo: str = "", loan_id=None, investor_id=None, transaction_id=None, actor: str = "system",
           source: str = "auto") -> TrustEntry | None:
    acct = default_account(db)
    if acct is None or not amount:
        return None
    kind = kind or ("deposit" if amount > 0 else "disbursement")
    e = TrustEntry(account_id=acct.id, entry_date=entry_date, kind=kind, amount=amount, reference=reference[:100],
                   payee=payee[:200], memo=memo, loan_id=loan_id, investor_id=investor_id,
                   transaction_id=transaction_id, created_by=actor, source=source)
    db.add(e)
    return e


def balances(db, acct: TrustAccount, as_of: date | None = None) -> dict:
    q = db.query(func.coalesce(func.sum(TrustEntry.amount), 0)).filter(TrustEntry.account_id == acct.id)
    if as_of:
        q = q.filter(TrustEntry.entry_date <= as_of)
    book = Decimal(str(q.scalar() or 0))
    qc = q.filter(TrustEntry.cleared.is_(True))
    cleared = Decimal(str(qc.scalar() or 0))
    return {"book": acct.opening_balance + book, "cleared": acct.opening_balance + cleared,
            "uncleared": book - cleared}
