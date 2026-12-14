"""Construction / rehab draws: budget line items, draw requests, funding by investors, transfers."""
from datetime import date
from decimal import Decimal

from ..db import lock_company_write, money
from ..models import BudgetLine, DrawAllocation, DrawRequest, FundingEvent, Loan, Participation, Transaction
from . import servicing, trust
from .common import audit

ZERO = Decimal("0.00")


class DrawError(ValueError):
    pass


def total_drawn(db, loan: Loan) -> Decimal:
    """Principal advanced so far: the boarded principal plus every live draw."""
    draws = (db.query(Transaction).filter(Transaction.loan_id == loan.id, Transaction.type == "draw",
                                          Transaction.reversed.is_(False), Transaction.historical.is_(False)).all())
    return loan.board_principal + sum((t.amount for t in draws), ZERO)


def holdback(db, loan: Loan) -> Decimal:
    if not loan.commitment:
        return ZERO
    return max(loan.commitment - total_drawn(db, loan), ZERO)


def budget_summary(loan: Loan) -> dict:
    lines = loan.budget_lines
    total = sum((l.amount for l in lines), ZERO)
    disbursed = sum((l.disbursed for l in lines), ZERO)
    pending = sum((l.pending for l in lines), ZERO)
    return {"total": total, "disbursed": disbursed, "pending": pending, "remaining": total - disbursed - pending}


def create_request(db, loan: Loan, allocations: dict[int, Decimal], requested: date, notes: str, actor: str,
                   inspection_date=None, inspector="", pct_complete=None, fee=ZERO) -> DrawRequest:
    for l in loan.budget_lines:
        db.expire(l, ["allocations"])
    lines = {l.id: l for l in loan.budget_lines}
    allocations = {k: money(v) for k, v in allocations.items() if v and v > 0}
    if not allocations:
        raise DrawError("Enter an amount for at least one budget line")
    for lid, amt in allocations.items():
        line = lines.get(lid)
        if line is None:
            raise DrawError("Unknown budget line")
        available = line.amount - line.disbursed - line.pending
        if amt > available:
            raise DrawError(f"{line.category}: ${amt:,.2f} requested but only ${available:,.2f} remains")
    num = max((d.number for d in loan.draw_requests), default=0) + 1
    req = DrawRequest(loan_id=loan.id, number=num, requested_date=requested, notes=notes, created_by=actor,
                      inspection_date=inspection_date, inspector=inspector, pct_complete=pct_complete, fee=money(fee))
    db.add(req)
    db.flush()
    for lid, amt in allocations.items():
        db.add(DrawAllocation(draw_id=req.id, line_id=lid, amount=amt))
    db.flush()
    db.refresh(req)
    audit(db, actor, "draw.request", "loan", loan.id, f"Draw #{num} for ${req.amount:,.2f}")
    return req


def fund(db, loan: Loan, amount: Decimal, eff: date, actor: str, funding: str = "prorata",
         investor_id: int | None = None, memo: str = "", fee: Decimal = ZERO,
         request: DrawRequest | None = None) -> Transaction:
    """Advance principal. `funding`: prorata (participants fund in proportion to their current balances),
    investor (one investor funds it all) or house (our own capital)."""
    lock_company_write(db)
    if request is not None and not db.is_modified(request):
        db.refresh(request)
    amount = money(amount)
    if amount <= 0:
        raise DrawError("Draw amount must be positive")
    if request is not None and request.status not in ("requested", "approved"):
        raise DrawError(f"Draw #{request.number} is already {request.status}")
    if loan.commitment and amount > holdback(db, loan):
        raise DrawError(f"Draw exceeds the remaining commitment of ${holdback(db, loan):,.2f}")
    if funding == "investor" and investor_id:
        existing_part = next((p for p in loan.participations if p.investor_id == investor_id), None)
        if existing_part is not None and existing_part.pct is not None:
            raise DrawError("This investor holds a percentage participation; convert it to dollar funding first")
    t = servicing.post(db, loan, actor, type="draw", amount=amount, effective_date=eff,
                       memo=memo or (f"Draw #{request.number}" if request else "Draw"),
                       investor_id=investor_id if funding == "investor" else None, rebuild_after=False)
    shares: list[tuple[Participation, Decimal]] = []
    dollar_parts = [p for p in loan.participations if p.pct is None]
    if funding == "investor" and investor_id:
        p = next((p for p in dollar_parts if p.investor_id == investor_id), None)
        if p is None:
            p = Participation(loan_id=loan.id, investor_id=investor_id, board_amount=ZERO)
            db.add(p)
            db.flush()
            db.refresh(loan)
        shares = [(p, amount)]
    elif funding == "prorata":
        active_parts = [p for p in dollar_parts if p.balance > 0]
        total = sum((p.balance for p in active_parts), ZERO)
        if total > 0:
            exact = [(p, amount * p.balance / total) for p in active_parts]
            floors = {p.id: (val * 100).to_integral_value(rounding="ROUND_FLOOR") / Decimal(100) for p, val in exact}
            rem_cents = int(round((amount - sum(floors.values(), ZERO)) * 100))
            for p, _ in sorted(exact, key=lambda x: (x[1] - floors[x[0].id]), reverse=True):
                if rem_cents <= 0:
                    break
                floors[p.id] += Decimal("0.01")
                rem_cents -= 1
            shares = [(p, floors[p.id]) for p in active_parts if floors[p.id] > 0]
    for p, amt in shares:
        if amt:
            db.add(FundingEvent(loan_id=loan.id, investor_id=p.investor_id, transaction_id=t.id, effective_date=eff,
                                kind="draw", amount=amt, memo=t.memo, created_by=actor))
            trust.record(db, amt, eff, reference=f"Draw {loan.loan_number}", payee=p.investor.name if p.investor else "",
                         memo="Investor funding for draw", loan_id=loan.id, investor_id=p.investor_id,
                         transaction_id=t.id, actor=actor)
    if fee and fee > 0:
        servicing.post(db, loan, actor, type="fee", amount=money(fee), effective_date=eff,
                       memo=f"Draw fee{f' (#{request.number})' if request else ''}", rebuild_after=False)
    db.flush()
    servicing.rebuild(db, loan)
    if request is not None:
        request.status = "funded"
        request.funded_date = eff
        request.transaction_id = t.id
        for a in request.allocations:
            db.expire(a.line, ["allocations"])
    audit(db, actor, "draw.fund", "loan", loan.id, f"${amount:,.2f} via {funding}")
    return t


def transfer(db, loan: Loan, from_inv: int, to_inv: int, amount: Decimal, eff: date, actor: str, memo: str = ""):
    """Sell part of one investor's position to another (no effect on the borrower)."""
    lock_company_write(db)
    amount = money(amount)
    src = next((p for p in loan.participations if p.investor_id == from_inv and p.pct is None), None)
    if src is None or amount <= 0 or amount > src.balance:
        raise DrawError("Transfer amount must be positive and no more than the seller's funded balance")
    if from_inv == to_inv:
        raise DrawError("Choose two different investors")
    dst = next((p for p in loan.participations if p.investor_id == to_inv), None)
    if dst is None:
        dst = Participation(loan_id=loan.id, investor_id=to_inv, board_amount=ZERO, lender_rate=src.lender_rate,
                            locked_until=src.locked_until)
        db.add(dst)
        db.flush()
        db.refresh(loan)
    elif dst.pct is not None:
        raise DrawError("The buyer holds a percentage participation; convert it to dollar funding first")
    db.add(FundingEvent(loan_id=loan.id, investor_id=from_inv, effective_date=eff, kind="transfer", amount=-amount,
                        memo=memo or "Transfer out", created_by=actor))
    db.add(FundingEvent(loan_id=loan.id, investor_id=to_inv, effective_date=eff, kind="transfer", amount=amount,
                        memo=memo or "Transfer in", created_by=actor))
    db.flush()
    servicing.rebuild(db, loan)
    audit(db, actor, "participation.transfer", "loan", loan.id, f"{from_inv}->{to_inv} {amount}")


def add_funding(db, loan: Loan, investor_id: int, amount: Decimal, eff: date, actor: str, kind="fund",
                memo: str = "", lender_rate: Decimal | None = None, record_trust: bool = True):
    """Record new money from (or capital returned to, if negative) an investor without changing the
    borrower's balance — e.g. an investor buying into a house-funded loan."""
    lock_company_write(db)
    amount = money(amount)
    p = next((p for p in loan.participations if p.investor_id == investor_id), None)
    if p is None:
        p = Participation(loan_id=loan.id, investor_id=investor_id, board_amount=ZERO, lender_rate=lender_rate)
        db.add(p)
        db.flush()
        db.refresh(loan)
    elif p.pct is not None:
        raise DrawError("This investor holds a percentage participation")
    if amount > 0 and p.ended_on:
        p.ended_on = None  # back in the loan
    if amount > 0:
        pct_used = sum((x.pct for x in loan.participations if x.pct is not None and x.active), Decimal(0))
        dollar_used = sum((x.balance for x in loan.participations if x.pct is None), ZERO)
        max_dollar = money(loan.principal_balance * max(Decimal(0), Decimal(1) - pct_used))
        if dollar_used + amount > max_dollar:
            raise DrawError(
                f"Total investor funding cannot exceed the ${max_dollar:,.2f} available principal balance."
            )
    if lender_rate is not None:
        p.lender_rate = lender_rate
    db.add(FundingEvent(loan_id=loan.id, investor_id=investor_id, effective_date=eff, kind=kind, amount=amount,
                        memo=memo, created_by=actor))
    if record_trust:  # ACH returns are recorded in trust when the credit file settles
        trust.record(db, amount, eff, reference=f"Funding {loan.loan_number}", payee=p.investor.name if p.investor else "",
                     memo=memo or ("Investor funding" if amount > 0 else "Return of capital"), loan_id=loan.id,
                     investor_id=investor_id, actor=actor)
    db.flush()
    servicing.rebuild(db, loan)
    audit(db, actor, f"participation.{kind}", "loan", loan.id, f"{investor_id} {amount}")


def add_budget_line(db, loan: Loan, category: str, description: str, amount: Decimal):
    amt = money(amount)
    if amt <= 0:
        raise DrawError("Budget line amount must be positive")
    sort = max((l.sort for l in loan.budget_lines), default=0) + 1
    db.add(BudgetLine(loan_id=loan.id, category=category.strip(), description=description.strip(),
                      amount=amt, sort=sort))
