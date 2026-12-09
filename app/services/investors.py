"""Investor / participation accounting.

Participations come in two flavours:
  * percentage (pct): a fixed share of every payment's principal and interest;
  * dollar funding (board_amount + FundingEvents): the investor owns `balance` dollars of the loan. Their
    share of each payment is balance / loan principal at that moment, so draws they fund, draws funded
    by the house, transfers between investors and returns of capital all move the share automatically.

Each investor earns `lender_rate` (default: note rate less the loan's servicing-fee strip). The
servicer keeps the difference ("spread") plus all late charges and fees.

Distributions are reconciled as deltas against what has already been recorded, so a reversal or a
backdated correction produces offsetting rows instead of rewriting history that may have been paid.
"""
from collections import defaultdict
from decimal import Decimal

from ..db import money
from ..models import Distribution, FundingEvent, Loan, Participation, Transaction

ZERO = Decimal("0.00")


def investor_rate(loan: Loan, p: Participation) -> Decimal:
    if p.lender_rate is not None:
        return p.lender_rate
    return loan.note_rate - (loan.servicing_fee_rate or 0)


def _split(loan: Loan, p: Participation, t: Transaction, share: Decimal):
    prin = money(t.principal * share)
    gross = money(t.interest * share)
    fee = ZERO
    if loan.note_rate:
        fee = gross - money(gross * investor_rate(loan, p) / loan.note_rate)
    return prin, gross, fee


def sync_distributions(db, loan: Loan):
    parts = list(loan.participations)
    existing_rows = (db.query(Distribution)
                     .filter(Distribution.loan_id == loan.id, Distribution.historical.is_(False)).all())
    if not parts and not existing_rows:
        return
    reversed_ids = {tid for (tid,) in db.query(Transaction.id).filter(Transaction.loan_id == loan.id,
                                                                      Transaction.reversed.is_(True))}
    events = (db.query(FundingEvent).filter(FundingEvent.loan_id == loan.id, FundingEvent.historical.is_(False))
              .all())
    pays = (db.query(Transaction).filter(Transaction.loan_id == loan.id, Transaction.type == "payment",
                                         Transaction.historical.is_(False)).all())
    timeline = [(e.effective_date, 0, e.id, "e", e) for e in events if e.transaction_id not in reversed_ids]
    timeline += [(t.effective_date, 1, t.id, "t", t) for t in pays]
    timeline.sort(key=lambda x: x[:3])

    bal = {p.id: (p.board_amount or ZERO) for p in parts}
    by_inv = {p.investor_id: p for p in parts}
    desired = {}
    for _, _, _, kind, obj in timeline:
        if kind == "e":
            p = by_inv.get(obj.investor_id)
            if p is not None and p.pct is None:
                bal[p.id] += obj.amount
            continue
        t = obj
        if t.reversed:
            continue
        before = t.principal_after + t.principal
        for p in parts:
            if p.pct is not None:
                share = p.pct
            else:
                share = (bal[p.id] / before) if before > 0 else ZERO
                share = min(max(share, Decimal(0)), Decimal(1))
            if share <= 0:
                continue
            prin, gross, fee = _split(loan, p, t, share)
            desired[(t.id, p.investor_id)] = (prin, gross, fee)
            if p.pct is None:
                bal[p.id] -= prin
    for p in parts:
        p.balance = money(p.pct * loan.principal_balance) if p.pct is not None else bal[p.id]

    have = defaultdict(lambda: [ZERO, ZERO, ZERO])
    for d in existing_rows:
        h = have[(d.transaction_id, d.investor_id)]
        h[0] += d.principal
        h[1] += d.interest
        h[2] += d.servicing_fee
    dates = {t.id: t.effective_date for t in pays}
    for key in set(desired) | set(have):
        tid, inv = key
        w = desired.get(key, (ZERO, ZERO, ZERO))
        h = have[key]
        dp, di, df = w[0] - h[0], w[1] - h[1], w[2] - h[2]
        if dp or di or df:
            db.add(Distribution(investor_id=inv, loan_id=loan.id, transaction_id=tid,
                                effective_date=dates.get(tid) or loan.next_due_date, principal=dp, interest=di,
                                servicing_fee=df, net=dp + di - df, taxable=di - df))
    db.flush()


def funded_total(loan: Loan) -> Decimal:
    return sum((p.balance for p in loan.participations), ZERO)
