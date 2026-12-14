"""Investor / participation accounting.

Participations come in two flavours:
  * percentage (pct): a fixed share of every payment's principal and interest;
  * dollar funding (board_amount + FundingEvents): the investor owns `balance` dollars of the loan. Their
    share of each payment is balance / loan principal at that moment, so draws they fund, draws funded
    by the house, transfers between investors and returns of capital all move the share automatically.

Each investor earns `lender_rate` (default: note rate less the loan's servicing-fee strip). The
servicer keeps the difference ("spread") plus fees, and late charges unless Settings passes a share of them
through (investor_late_charge_share, applied to payments dated on or after each change, so past
distributions are never rewritten).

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


def late_share_schedule(db) -> list[tuple]:
    """[(from_date, fraction)] from the setting "YYYY-MM-DD:pct;…" (oldest first)."""
    from datetime import date as _d
    from .common import get_settings
    out = []
    for part in (get_settings(db).get("investor_late_charge_share") or "").split(";"):
        if ":" in part:
            d, pct = part.split(":", 1)
            try:
                out.append((_d.fromisoformat(d.strip()), Decimal(pct.strip()) / 100))
            except (ValueError, ArithmeticError):
                continue
    return sorted(out)


def late_share_on(schedule, day) -> Decimal:
    frac = ZERO
    for since, f in schedule:
        if day >= since:
            frac = f
    return frac


def _split(loan: Loan, p: Participation, t: Transaction, share: Decimal, late_frac: Decimal = ZERO):
    prin = money(t.principal * share)
    gross = money(t.interest * share)
    fee = ZERO
    if loan.note_rate:
        fee = gross - money(gross * investor_rate(loan, p) / loan.note_rate)
    other = money((t.late_fee or ZERO) * share * late_frac) if late_frac else ZERO
    return prin, gross, fee, other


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
    # FundingEvents linked to a transaction (e.g., draws) sort by transaction_id alongside same-day payments;
    # standalone funding events (e.g., initial buy-ins) sort before same-day payments.
    # An investor leaving the loan ("exit") sorts after that day's payments, so they keep that day's share.
    timeline = [
        (e.effective_date, 2 if e.kind == "exit" else (1 if e.transaction_id else 0),
         e.transaction_id or e.id, 0, e.id, "e", e)
        for e in events if e.transaction_id not in reversed_ids
    ]
    timeline += [(t.effective_date, 1, t.id, 1, t.id, "t", t) for t in pays]
    timeline.sort(key=lambda x: x[:5])

    schedule = late_share_schedule(db)
    bal = {p.id: (p.board_amount or ZERO) for p in parts}
    by_inv = {p.investor_id: p for p in parts}
    desired = {}
    for _, _, _, _, _, kind, obj in timeline:
        if kind == "e":
            p = by_inv.get(obj.investor_id)
            if p is not None and p.pct is None:
                bal[p.id] += obj.amount
            continue
        t = obj
        if t.reversed:
            continue
        before = t.principal_after + t.principal
        raw_shares: list[tuple[Participation, Decimal]] = []
        for p in parts:
            if p.pct is not None:
                share = ZERO if (p.ended_on and t.effective_date >= p.ended_on) else max(p.pct, Decimal(0))
            else:
                share = (bal[p.id] / before) if before > 0 else ZERO
                share = min(max(share, Decimal(0)), Decimal(1))
            if share > 0:
                raw_shares.append((p, share))
        total_share = sum((s for _, s in raw_shares), Decimal(0))
        scale = (Decimal(1) / total_share) if total_share > Decimal(1) else Decimal(1)
        late_frac = late_share_on(schedule, t.effective_date)

        # Reconcile principal rounding pennies when 100% dollar-funded so sum(p.balance) tracks loan.principal_balance.
        dollar_only = raw_shares and all(p.pct is None for p, _ in raw_shares)
        full_dollar = dollar_only and before > 0 and sum((bal[p.id] for p, _ in raw_shares), ZERO) == before
        prin_override: dict[int, Decimal] = {}
        if full_dollar and t.principal > 0:
            exact = [(p, t.principal * (s * scale)) for p, s in raw_shares]
            floors = {p.id: (val * 100).to_integral_value(rounding="ROUND_FLOOR") / Decimal(100) for p, val in exact}
            rem_cents = int(round((t.principal - sum(floors.values(), ZERO)) * 100))
            ranked = sorted(exact, key=lambda x: (x[1] - floors[x[0].id]), reverse=True)
            for p, _ in ranked:
                if rem_cents <= 0:
                    break
                floors[p.id] += Decimal("0.01")
                rem_cents -= 1
            prin_override = floors

        for p, share in raw_shares:
            eff_share = share * scale
            prin, gross, fee, other = _split(loan, p, t, eff_share, late_frac)
            if p.id in prin_override:
                prin = prin_override[p.id]
            if p.pct is None and prin > bal[p.id]:
                prin = max(bal[p.id], ZERO)
            desired[(t.id, p.investor_id)] = (prin, gross, fee, other)
            if p.pct is None:
                bal[p.id] -= prin
    for p in parts:
        if p.pct is not None:
            p.balance = ZERO if p.ended_on else money(p.pct * loan.principal_balance)
        else:
            p.balance = bal[p.id]

    have = defaultdict(lambda: [ZERO, ZERO, ZERO, ZERO])
    for d in existing_rows:
        h = have[(d.transaction_id, d.investor_id)]
        h[0] += d.principal
        h[1] += d.interest
        h[2] += d.servicing_fee
        h[3] += d.other or ZERO
    dates = {t.id: t.effective_date for t in pays}
    for key in set(desired) | set(have):
        tid, inv = key
        w = desired.get(key, (ZERO, ZERO, ZERO, ZERO))
        h = have[key]
        dp, di, df, do = w[0] - h[0], w[1] - h[1], w[2] - h[2], w[3] - h[3]
        if dp or di or df or do:
            db.add(Distribution(investor_id=inv, loan_id=loan.id, transaction_id=tid,
                                effective_date=dates.get(tid) or loan.next_due_date, principal=dp, interest=di,
                                servicing_fee=df, other=do, net=dp + di - df + do, taxable=di - df + do))
    db.flush()


def funded_total(loan: Loan) -> Decimal:
    return sum((p.balance for p in loan.participations), ZERO)
