"""Loan servicing engine.

Design: a loan's current state is never edited directly. It is always the result of
starting from the *boarding snapshot* and replaying every non-reversed transaction in
effective-date order (`rebuild`). That makes backdated payments, NSF reversals and
corrections exact, and every number on screen auditable back to the ledger.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, getcontext

from ..db import lock_company_write, money
from ..models import Loan, Transaction

getcontext().prec = 34
ZERO = Decimal("0.00")


# ---------------------------------------------------------------- date math
def add_months(d: date, n: int, anchor_day: int | None = None) -> date:
    day = anchor_day or d.day
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(day, calendar.monthrange(y, m)[1]))


def days360(a: date, b: date) -> int:
    """30/360 US (bond basis) day count. Signed."""
    if b < a:
        return -days360(b, a)
    d1, d2 = a.day, b.day
    a_eom_feb = a.month == 2 and d1 == calendar.monthrange(a.year, 2)[1]
    b_eom_feb = b.month == 2 and d2 == calendar.monthrange(b.year, 2)[1]
    if a_eom_feb and b_eom_feb:
        d2 = 30
    if d1 == 31 or a_eom_feb:
        d1 = 30
    if d2 == 31 and d1 >= 30:
        d2 = 30
    return 360 * (b.year - a.year) + 30 * (b.month - a.month) + (d2 - d1)


def year_fraction(method: str, a: date, b: date) -> Decimal:
    if method == "30/360":
        return Decimal(days360(a, b)) / Decimal(360)
    days = Decimal((b - a).days)
    return days / (Decimal(365) if method == "actual/365" else Decimal(360))


def accrue(balance: Decimal, rate: Decimal, method: str, a: date, b: date) -> Decimal:
    """Interest on `balance` from a to b (signed if b < a), rounded to cents."""
    if a == b or balance <= 0:
        return ZERO
    return money(balance * rate * year_fraction(method, a, b))


def per_diem(loan: Loan) -> Decimal:
    basis = _basis(loan)
    return (loan.principal_balance * loan.note_rate / basis).quantize(Decimal("0.0001"), ROUND_HALF_UP)


# ---------------------------------------------------------------- terms
def level_payment(principal: Decimal, annual_rate: Decimal, n: int) -> Decimal:
    if n <= 0:
        return money(principal)
    r = Decimal(annual_rate) / 12
    if r == 0:
        return money(Decimal(principal) / n)
    return money(Decimal(principal) * r / (1 - (1 + r) ** (-n)))


def default_pi_payment(principal, rate, amort_type, amort_months) -> Decimal:
    if amort_type == "interest_only":
        return money(Decimal(principal) * Decimal(rate) / 12)
    return level_payment(Decimal(principal), Decimal(rate), amort_months)


def maturity_for(first_payment: date, term_months: int) -> date:
    return add_months(first_payment, term_months - 1)


def next_due(loan: Loan, d: date) -> date:
    return add_months(d, 1, loan.first_payment_date.day)


# ---------------------------------------------------------------- installments
@dataclass
class Installment:
    due_date: date
    interest: Decimal
    principal: Decimal
    escrow: Decimal
    balance_after: Decimal = ZERO
    estimated: bool = False  # an average-daily-balance bill not issued yet (its month hasn't closed)

    @property
    def total(self) -> Decimal:
        return self.interest + self.principal + self.escrow


def scheduled_installment(loan: Loan, due: date, balance: Decimal, accrual_from: date,
                          accrued: Decimal) -> Installment:
    interest = accrued + (accrue(balance, loan.note_rate, loan.interest_method, accrual_from, due)
                          if due > accrual_from else ZERO)
    final = due >= loan.maturity_date
    if loan.amort_type == "interest_only":
        principal = balance if final else ZERO
    else:
        principal = loan.pi_payment - interest
        if final or principal >= balance:
            principal = balance
        if principal < 0:
            principal = ZERO
    inst = Installment(due, interest, principal, loan.escrow_payment)
    inst.balance_after = balance - principal
    return inst


@dataclass
class Bill:
    """An issued monthly bill on an average-daily-balance loan."""
    due_date: date
    amount: Decimal  # original amount billed (basis for the late charge)
    interest: Decimal  # remaining unpaid
    escrow: Decimal
    principal: Decimal = ZERO

    @property
    def total(self) -> Decimal:
        return self.interest + self.escrow + self.principal

    def as_installment(self) -> "Installment":
        return Installment(self.due_date, self.interest, self.principal, self.escrow)


def is_adb(loan: Loan) -> bool:
    return loan.billing_method == "adb"


def _basis(loan: Loan) -> Decimal:
    return Decimal(365) if loan.interest_method == "actual/365" else Decimal(360)


def month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def bill_due_for(loan: Loan, cycle_end: date) -> date:
    nxt = cycle_end + timedelta(days=1)
    return add_months(date(nxt.year, nxt.month, 1), 0, loan.first_payment_date.day)


def _load_adb_bills(loan: Loan) -> list[Bill]:
    """Reconstruct the unpaid ADB bill queue in memory without mutating persisted loan state."""
    from sqlalchemy.orm import object_session
    bills: list[Bill] = []
    last_bill_due = None
    if loan.frozen:
        if loan.accrued_interest and loan.accrued_interest > 0:
            bills.append(Bill(loan.next_due_date, loan.accrued_interest, loan.accrued_interest, ZERO))
        loan._bills = bills
        loan._last_bill_due = last_bill_due
        return bills
    if loan.board_unpaid_interest and loan.board_unpaid_interest > 0:
        bills.append(Bill(loan.board_next_due, loan.board_unpaid_interest, loan.board_unpaid_interest, ZERO))
    sess = object_session(loan)
    if sess is not None and loan.id is not None:
        txns = (sess.query(Transaction)
                .filter(Transaction.loan_id == loan.id, Transaction.reversed.is_(False),
                        Transaction.historical.is_(False), Transaction.type.in_(("finance_charge", "payment")))
                .order_by(Transaction.effective_date, Transaction.id).all())
        for t in txns:
            if t.type == "finance_charge":
                charge = t.interest
                due = t.due_date or bill_due_for(loan, t.effective_date)
                has_prin_bill = any(b.principal > 0 for b in bills)
                principal = t.principal_after if (due >= loan.maturity_date and not has_prin_bill) else ZERO
                amount = charge + loan.escrow_payment
                bills.append(Bill(due, amount, charge, loan.escrow_payment, principal))
                last_bill_due = due
            elif t.type == "payment":
                if t.is_payoff:
                    bills.clear()
                    continue
                rem_i, rem_e, rem_p = t.interest, t.escrow, t.principal
                while bills and (rem_i > 0 or rem_e > 0 or rem_p > 0):
                    b = bills[0]
                    di = min(rem_i, b.interest)
                    b.interest -= di
                    rem_i -= di
                    de = min(rem_e, b.escrow)
                    b.escrow -= de
                    rem_e -= de
                    dp = min(rem_p, b.principal)
                    b.principal -= dp
                    rem_p -= dp
                    if b.total <= 0:
                        bills.pop(0)
                    else:
                        break
    loan._bills = bills
    loan._last_bill_due = last_bill_due
    return bills


def _bills(loan: Loan) -> list:
    if hasattr(loan, "_bills") and loan._bills is not None:
        return loan._bills
    if is_adb(loan):
        return _load_adb_bills(loan)
    return []


@dataclass
class Projection:
    installments: list[Installment] = field(default_factory=list)


def project(loan: Loan, count: int | None = None, through: date | None = None) -> list[Installment]:
    """Future installments from the loan's current state (no mutation)."""
    if is_adb(loan):
        return _project_adb(loan, count, through)
    out: list[Installment] = []
    bal, acc_from, accrued, due = loan.principal_balance, loan.accrual_from, loan.accrued_interest, loan.next_due_date
    guard = 0
    while bal > 0 and guard < 1200:
        if count is not None and len(out) >= count:
            break
        if through is not None and due > through:
            break
        inst = scheduled_installment(loan, due, bal, acc_from, accrued)
        out.append(inst)
        bal = inst.balance_after
        acc_from, accrued = max(acc_from, due), ZERO
        due = next_due(loan, due)
        guard += 1
    return out


def _project_adb(loan: Loan, count=None, through=None) -> list[Installment]:
    out = [b.as_installment() for b in _bills(loan)]
    bal = loan.principal_balance
    start = loan.accrual_from
    pending = loan.adb_accum
    guard = 0
    while bal > 0 and guard < 600:
        end = month_end(start)
        due = bill_due_for(loan, end)
        if (count is not None and len(out) >= count) or (through is not None and due > through):
            break
        bd = pending + bal * Decimal((end - start).days + 1)
        interest = money(bd * loan.note_rate / _basis(loan))
        final = due >= loan.maturity_date
        inst = Installment(due, interest, bal if final else ZERO, loan.escrow_payment, estimated=True)
        inst.balance_after = bal - inst.principal
        out.append(inst)
        bal = inst.balance_after
        start, pending = end + timedelta(days=1), Decimal(0)
        guard += 1
    if through is not None:
        out = [i for i in out if i.due_date <= through]
    return out[:count] if count is not None else out


def original_schedule(loan: Loan) -> list[Installment]:
    """Amortization schedule from origination terms (for display / comparison)."""
    out = []
    bal, acc_from, due = loan.original_principal, loan.funding_date, loan.first_payment_date
    for _ in range(loan.term_months):
        inst = scheduled_installment(loan, due, bal, acc_from, ZERO)
        out.append(inst)
        bal = inst.balance_after
        acc_from = due
        due = next_due(loan, due)
        if bal <= 0:
            break
    return out


def statement_due_date(loan: Loan, statement_date: date) -> date:
    if is_adb(loan):
        bills = _bills(loan)
        return bills[-1].due_date if bills else loan.next_due_date
    d = loan.next_due_date
    while d < statement_date:
        d = next_due(loan, d)
    return d


def amount_due(loan: Loan, through_due: date, estimate: bool = False) -> dict:
    """What the borrower owes through a due date. Average-daily-balance loans count issued bills only, unless
    `estimate` is set: then bills whose month hasn't closed yet are estimated too (for display, never for billing,
    late charges or drafts)."""
    if is_adb(loan) and estimate:
        insts = _project_adb(loan, through=through_due)
    elif is_adb(loan):
        insts = [b.as_installment() for b in _bills(loan) if b.due_date <= through_due]
    else:
        insts = project(loan, through=through_due)
    past = [i for i in insts if i.due_date < through_due]
    current = [i for i in insts if i.due_date == through_due]
    regular = sum((i.total for i in insts), ZERO)
    total = regular + loan.unpaid_late_fees + loan.unpaid_fees - loan.suspense_balance
    return {
        "installments": insts,
        "past_due_installments": past,
        "current": current[0] if current else None,
        "past_due_amount": sum((i.total for i in past), ZERO),
        "regular": regular,
        "late_fees": loan.unpaid_late_fees,
        "fees": loan.unpaid_fees,
        "suspense": loan.suspense_balance,
        "total": max(total, ZERO),
        "estimated": any(i.estimated for i in insts),
    }


def due_for_display(loan: Loan, today: date) -> tuple[date, dict, dict]:
    """(next due date, amount due with any not-yet-issued bill estimated, amount actually billed) for screens.
    Payment boxes are filled from the billed amount, never from an estimate."""
    due = statement_due_date(loan, today)
    if is_adb(loan) and due < today:
        due = bill_due_for(loan, month_end(today))  # the next bill, not one already past
    shown = amount_due(loan, due, estimate=True)
    billed = amount_due(loan, due) if shown["estimated"] else shown
    return due, shown, billed


def days_delinquent(loan: Loan, as_of: date | None = None) -> int:
    as_of = as_of or date.today()
    if loan.status != "active" or loan.principal_balance <= 0:
        return 0
    return max(0, (as_of - loan.next_due_date).days)


def late_fee_amount(loan: Loan, installment: Installment | None = None) -> Decimal:
    if loan.late_fee_type == "flat":
        return money(loan.late_fee_value)
    base = loan.pi_payment
    if installment is not None and loan.amort_type == "interest_only":
        base = installment.interest
    return max(money(base * loan.late_fee_value), loan.late_fee_min or ZERO)


def prepayment_penalty(loan: Loan, on: date, amount: Decimal | None = None) -> Decimal:
    if not loan.prepay_penalty_pct or loan.prepay_penalty_months <= 0:
        return ZERO
    if on >= add_months(loan.funding_date, loan.prepay_penalty_months):
        return ZERO
    base = loan.principal_balance if amount is None else amount
    return money(base * loan.prepay_penalty_pct)


# ---------------------------------------------------------------- payoff
def unbilled_interest(loan: Loan, on: date) -> Decimal:
    bd = loan.adb_accum + loan.principal_balance * Decimal(max(0, (on - loan.accrual_from).days))
    return money(bd * loan.note_rate / _basis(loan))


def payoff_quote(loan: Loan, payoff_date: date) -> dict:
    if is_adb(loan):
        interest = loan.accrued_interest + unbilled_interest(loan, payoff_date)
    else:
        new_int = accrue(loan.principal_balance, loan.note_rate, loan.interest_method,
                         loan.accrual_from, payoff_date) if payoff_date > loan.accrual_from else ZERO
        interest = loan.accrued_interest + new_int
    penalty = prepayment_penalty(loan, payoff_date)
    items = {
        "principal": loan.principal_balance,
        "interest": interest,
        "late_fees": loan.unpaid_late_fees,
        "fees": loan.unpaid_fees,
        "prepayment_penalty": penalty,
        "escrow_credit": -loan.escrow_balance,
        "suspense_credit": -loan.suspense_balance,
    }
    total = sum(items.values(), ZERO)
    return {"date": payoff_date, "items": items, "total": total, "per_diem": per_diem(loan),
            "interest_through": payoff_date}


# ---------------------------------------------------------------- replay engine
def _reset(loan: Loan):
    loan.principal_balance = loan.board_principal
    loan.next_due_date = loan.board_next_due
    loan.accrual_from = loan.board_interest_from
    loan.accrued_interest = loan.board_unpaid_interest or ZERO
    loan.escrow_balance = loan.board_escrow or ZERO
    loan.suspense_balance = loan.board_suspense or ZERO
    loan.unpaid_late_fees = loan.board_unpaid_late or ZERO
    loan.unpaid_fees = loan.board_unpaid_fees or ZERO
    loan.adb_accum = Decimal(0)
    loan.reserve_balance = ZERO
    loan._bills = []
    loan._last_bill_due = None
    if is_adb(loan) and loan.accrued_interest > 0:
        loan._bills.append(Bill(loan.board_next_due, loan.accrued_interest, loan.accrued_interest, ZERO))
    loan.late_fee_through = None
    loan.last_payment_date = None
    loan.last_payment_amount = ZERO
    if loan.status == "paid_off":
        loan.status = "active"
        loan.paid_off_date = None


def _accrue_to(loan: Loan, d: date):
    if is_adb(loan):
        if d > loan.accrual_from:
            loan.adb_accum += loan.principal_balance * Decimal((d - loan.accrual_from).days)
            loan.accrual_from = d
        return
    if d > loan.accrual_from:
        loan.accrued_interest += accrue(loan.principal_balance, loan.note_rate, loan.interest_method,
                                        loan.accrual_from, d)
        loan.accrual_from = d


def _clear(t: Transaction):
    t.principal = t.interest = t.escrow = t.late_fee = t.fees = t.suspense = ZERO
    t.installments = 0


def _apply_payment(loan: Loan, t: Transaction):
    eff = t.effective_date
    start_suspense = loan.suspense_balance
    funds = t.amount + loan.suspense_balance
    loan.suspense_balance = ZERO
    _clear(t)
    t.due_date = None

    if t.is_payoff:
        q = payoff_quote(loan, eff)
        if loan.escrow_balance > 0:
            funds += loan.escrow_balance
            t.escrow = -loan.escrow_balance
            loan.escrow_balance = ZERO
            avail = max(funds, ZERO)
        else:
            avail = max(funds, ZERO)
            if loan.escrow_balance < 0:
                esc_pay = min(avail, -loan.escrow_balance)
                t.escrow = esc_pay
                loan.escrow_balance += esc_pay
                avail -= esc_pay
        for key, attr in (("late_fees", "late_fee"), ("fees", "fees")):
            amt = min(avail, q["items"][key])
            setattr(t, attr, getattr(t, attr) + amt)
            avail -= amt
        loan.unpaid_late_fees -= t.late_fee
        loan.unpaid_fees -= t.fees
        pen = min(avail, q["items"]["prepayment_penalty"])
        t.fees += pen
        avail -= pen
        interest = min(avail, q["items"]["interest"])
        t.interest = interest
        avail -= interest
        loan.accrued_interest = q["items"]["interest"] - interest
        if is_adb(loan):
            _accrue_to(loan, eff)
            loan.adb_accum = Decimal(0)
            loan._bills = []
        loan.accrual_from = max(loan.accrual_from, eff)
        prin = min(avail, loan.principal_balance)
        t.principal = prin
        loan.principal_balance -= prin
        avail -= prin
        loan.suspense_balance = avail  # overpayment held for refund
        if (loan.principal_balance <= 0 and loan.accrued_interest <= 0 and loan.unpaid_late_fees <= 0
                and loan.unpaid_fees <= 0 and loan.escrow_balance >= 0):
            loan.accrued_interest = ZERO
            loan.status = "paid_off"
            loan.paid_off_date = eff
    elif is_adb(loan):
        _apply_adb_payment(loan, t, funds)
        funds = loan.suspense_balance
    else:
        window = max(add_months(eff, 1), eff + timedelta(days=31))
        # Apply every installment already due, or — if none was due — the next upcoming one.
        while loan.principal_balance > 0 and (loan.next_due_date <= eff or
                                              (t.installments == 0 and loan.next_due_date <= window)):
            inst = scheduled_installment(loan, loan.next_due_date, loan.principal_balance,
                                         loan.accrual_from, loan.accrued_interest)
            if funds < inst.total:
                break
            funds -= inst.total
            t.interest += inst.interest
            t.principal += inst.principal
            t.escrow += inst.escrow
            t.installments += 1
            t.due_date = t.due_date or inst.due_date
            loan.principal_balance -= inst.principal
            loan.escrow_balance += inst.escrow
            loan.accrual_from = max(loan.accrual_from, inst.due_date)
            loan.accrued_interest = ZERO
            loan.next_due_date = next_due(loan, loan.next_due_date)
        if loan.next_due_date > eff or t.installments > 0:
            for unpaid_attr, split_attr in (("unpaid_late_fees", "late_fee"), ("unpaid_fees", "fees")):
                amt = min(funds, getattr(loan, unpaid_attr))
                if amt > 0:
                    setattr(loan, unpaid_attr, getattr(loan, unpaid_attr) - amt)
                    setattr(t, split_attr, getattr(t, split_attr) + amt)
                    funds -= amt
        current = loan.next_due_date > eff and (t.installments > 0 or loan.next_due_date > window)
        if funds > 0 and current and loan.excess_to_principal and loan.principal_balance > 0:
            _accrue_to(loan, eff)
            curtail = min(funds, loan.principal_balance)
            loan.principal_balance -= curtail
            t.principal += curtail
            funds -= curtail
            pen = prepayment_penalty(loan, eff, curtail)
            if pen:
                loan.unpaid_fees += pen
                pay_pen = min(funds, loan.unpaid_fees)
                if pay_pen > 0:
                    loan.unpaid_fees -= pay_pen
                    t.fees += pay_pen
                    funds -= pay_pen
        loan.suspense_balance = funds
        if (loan.principal_balance <= 0 and loan.accrued_interest <= 0 and loan.unpaid_late_fees <= 0
                and loan.unpaid_fees <= 0 and loan.escrow_balance >= 0):
            loan.principal_balance = ZERO
            loan.status = "paid_off"
            loan.paid_off_date = eff

    t.suspense = loan.suspense_balance - start_suspense
    _set_adb_next_due(loan)
    loan.last_payment_date = eff
    loan.last_payment_amount = t.amount


def _apply_adb_payment(loan: Loan, t: Transaction, funds: Decimal):
    eff = t.effective_date
    bills = _bills(loan)
    while bills and funds > 0:
        b = bills[0]
        t.due_date = t.due_date or b.due_date
        pay_i = min(funds, b.interest)
        b.interest -= pay_i
        loan.accrued_interest -= pay_i
        t.interest += pay_i
        funds -= pay_i
        pay_e = min(funds, b.escrow)
        b.escrow -= pay_e
        loan.escrow_balance += pay_e
        t.escrow += pay_e
        funds -= pay_e
        pay_p = min(funds, b.principal, loan.principal_balance)
        if pay_p:
            _accrue_to(loan, eff)
            b.principal -= pay_p
            loan.principal_balance -= pay_p
            t.principal += pay_p
            funds -= pay_p
        if b.total <= 0:
            bills.pop(0)
            t.installments += 1
        else:
            break
    for unpaid_attr, split_attr in (("unpaid_late_fees", "late_fee"), ("unpaid_fees", "fees")):
        amt = min(funds, getattr(loan, unpaid_attr))
        if amt > 0:
            setattr(loan, unpaid_attr, getattr(loan, unpaid_attr) - amt)
            setattr(t, split_attr, getattr(t, split_attr) + amt)
            funds -= amt
    if funds > 0 and not bills and loan.excess_to_principal and loan.principal_balance > 0:
        _accrue_to(loan, eff)
        curtail = min(funds, loan.principal_balance)
        loan.principal_balance -= curtail
        t.principal += curtail
        funds -= curtail
        pen = prepayment_penalty(loan, eff, curtail)
        if pen:
            loan.unpaid_fees += pen
            pay_pen = min(funds, loan.unpaid_fees)
            if pay_pen > 0:
                loan.unpaid_fees -= pay_pen
                t.fees += pay_pen
                funds -= pay_pen
    loan.suspense_balance = funds
    if (loan.principal_balance <= 0 and loan.accrued_interest <= 0 and loan.adb_accum <= 0
            and loan.unpaid_late_fees <= 0 and loan.unpaid_fees <= 0 and loan.escrow_balance >= 0):
        loan.principal_balance = ZERO
        loan.status = "paid_off"
        loan.paid_off_date = eff


def _apply_finance_charge(loan: Loan, t: Transaction):
    end = t.effective_date
    start = t.period_start or loan.accrual_from
    span_start = min(start, loan.accrual_from) if loan.accrual_from else start
    _accrue_to(loan, end + timedelta(days=1))
    days = max(1, (end - span_start).days + 1)
    charge = money(loan.adb_accum * loan.note_rate / _basis(loan))
    t.adb = money(loan.adb_accum / days)
    loan.adb_accum = Decimal(0)
    _clear(t)
    t.amount = charge
    t.interest = charge
    loan.accrued_interest += charge
    due = bill_due_for(loan, end)
    t.due_date = due
    has_prin_bill = any(b.principal > 0 for b in loan._bills)
    principal = loan.principal_balance if (due >= loan.maturity_date and not has_prin_bill) else ZERO
    amount = charge + loan.escrow_payment
    loan._bills.append(Bill(due, amount, charge, loan.escrow_payment, principal))
    loan._last_bill_due = due
    _set_adb_next_due(loan)


def _set_adb_next_due(loan: Loan):
    if not is_adb(loan):
        return
    bills = _bills(loan)
    if bills:
        loan.next_due_date = bills[0].due_date
    elif getattr(loan, "_last_bill_due", None):
        loan.next_due_date = add_months(loan._last_bill_due, 1, loan.first_payment_date.day)
    else:
        loan.next_due_date = loan.board_next_due


def _apply(loan: Loan, t: Transaction):
    typ = t.type
    if typ == "payment":
        _apply_payment(loan, t)
    elif typ == "finance_charge":
        _apply_finance_charge(loan, t)
    elif typ == "late_fee":
        loan.unpaid_late_fees += t.amount
        t.late_fee = t.amount
        if t.due_date and (loan.late_fee_through is None or t.due_date > loan.late_fee_through):
            loan.late_fee_through = t.due_date
    elif typ == "fee":
        loan.unpaid_fees += t.amount
        t.fees = t.amount
    elif typ == "waiver":
        lf = min(t.late_fee, loan.unpaid_late_fees)
        fe = min(t.fees, loan.unpaid_fees)
        loan.unpaid_late_fees -= lf
        loan.unpaid_fees -= fe
    elif typ == "draw":
        _accrue_to(loan, t.effective_date)
        loan.principal_balance += t.amount
        t.principal = t.amount
        if loan.status == "paid_off":
            loan.status = "active"
    elif typ == "escrow_disbursement":
        loan.escrow_balance -= t.amount
        t.escrow = -t.amount
    elif typ == "suspense_refund":
        amt = min(t.amount, loan.suspense_balance)
        loan.suspense_balance -= amt
        t.suspense = -amt
    elif typ == "adjustment":
        if t.principal:
            _accrue_to(loan, t.effective_date)
        loan.principal_balance += t.principal
        loan.accrued_interest += t.interest
        loan.escrow_balance += t.escrow
        loan.suspense_balance += t.suspense
        loan.unpaid_late_fees += t.late_fee
        loan.unpaid_fees += t.fees
    t.principal_after = loan.principal_balance


def rebuild(db, loan: Loan):
    """Recompute the loan's state from boarding data + ledger."""
    if loan.frozen:
        return  # archived import: balances are TMO's snapshot, history is display-only
    _reset(loan)
    _set_adb_next_due(loan)
    txns = (db.query(Transaction)
            .filter(Transaction.loan_id == loan.id, Transaction.reversed.is_(False),
                    Transaction.type != "reversal", Transaction.historical.is_(False))
            .order_by(Transaction.effective_date, Transaction.id).all())
    for t in txns:
        if loan.status == "paid_off" and t.type == "payment":
            # money received after payoff sits in suspense for refund
            _clear(t)
            loan.suspense_balance += t.amount
            t.suspense = t.amount
            t.principal_after = ZERO
            continue
        _apply(loan, t)
    from .investors import sync_distributions  # local import to avoid cycle
    sync_distributions(db, loan)


TRUST_SIGN = {"payment": 1, "escrow_disbursement": -1, "suspense_refund": -1, "draw": -1}


def _trust(db, loan: Loan, t: Transaction, sign: int, memo: str, actor: str | None = None):
    from . import trust
    amt = abs(t.suspense) if (t.type == "suspense_refund" and t.suspense) else t.amount
    if amt <= 0:
        return
    trust.record(db, sign * amt, t.effective_date if sign * TRUST_SIGN.get(t.type, 0) >= 0 else date.today(),
                 reference=t.reference or f"{loan.loan_number}", payee=loan.borrower.name if loan.borrower else "",
                 memo=memo, loan_id=loan.id, transaction_id=t.id, actor=actor or t.created_by or "system")


def post(db, loan: Loan, actor: str, *, rebuild_after: bool = True, **kw) -> Transaction:
    lock_company_write(db)
    if loan.frozen:
        raise ValueError("This loan is an archived import and is read-only.")
    t = Transaction(loan_id=loan.id, created_by=actor, **kw)
    db.add(t)
    db.flush()
    if rebuild_after:
        rebuild(db, loan)
    if t.type in TRUST_SIGN:
        _trust(db, loan, t, TRUST_SIGN[t.type], f"{t.type.replace('_', ' ').title()} — loan {loan.loan_number}",
               actor=actor)
    return t


def reverse(db, loan: Loan, t: Transaction, actor: str, reason: str) -> Transaction:
    lock_company_write(db)
    db.refresh(t)
    if loan.frozen:
        raise ValueError("This loan is an archived import and is read-only.")
    if t.loan_id != loan.id or t.reversed or t.historical or t.type == "reversal":
        raise ValueError("This transaction cannot be reversed.")
    t.reversed = True
    r = Transaction(loan_id=loan.id, type="reversal", effective_date=date.today(), amount=t.amount,
                    reversal_of_id=t.id, memo=f"Reversal of #{t.id}: {reason}", created_by=actor)
    db.add(r)
    db.flush()
    rebuild(db, loan)
    if t.type in TRUST_SIGN:
        _trust(db, loan, t, -TRUST_SIGN[t.type], f"Reversal of #{t.id}: {reason}", actor=actor)
    if t.type == "draw":
        from . import trust
        from ..models import DrawRequest, TrustEntry
        for te in (db.query(TrustEntry).filter(TrustEntry.transaction_id == t.id, TrustEntry.amount > 0,
                                               TrustEntry.investor_id.isnot(None)).all()):
            trust.record(db, -te.amount, date.today(), reference=te.reference, payee=te.payee,
                         memo=f"Reversal of draw #{t.id}: {reason}", loan_id=loan.id, investor_id=te.investor_id,
                         transaction_id=r.id, actor=actor)
        for req in db.query(DrawRequest).filter(DrawRequest.transaction_id == t.id).all():
            req.status = "approved"
            req.funded_date = None
            req.transaction_id = None
            for a in req.allocations:
                db.expire(a.line, ["allocations"])
    return r


def assess_late_fees(db, loan: Loan, as_of: date, actor: str = "system") -> list[Transaction]:
    """Assess one late fee per installment unpaid past its grace period."""
    created = []
    if loan.frozen or loan.status != "active":
        return created
    assessed_dues = {
        d for (d,) in db.query(Transaction.due_date).filter(
            Transaction.loan_id == loan.id, Transaction.type == "late_fee",
            Transaction.reversed.is_(False), Transaction.due_date.isnot(None),
        )
    }
    if is_adb(loan):
        for b in list(_bills(loan)):
            d = b.due_date
            if d + timedelta(days=loan.grace_days) < as_of and d not in assessed_dues and d >= loan.board_next_due:
                fee = (money(loan.late_fee_value) if loan.late_fee_type == "flat"
                       else max(money(b.amount * loan.late_fee_value), loan.late_fee_min or ZERO))
                if fee > 0:
                    created.append(Transaction(loan_id=loan.id, type="late_fee", amount=fee, due_date=d,
                                               effective_date=d + timedelta(days=loan.grace_days + 1),
                                               memo=f"Late charge on bill due {d:%m/%d/%Y}", created_by=actor))
                    db.add(created[-1])
                    assessed_dues.add(d)
                if loan.late_fee_through is None or d > loan.late_fee_through:
                    loan.late_fee_through = d
        if created:
            db.flush()
            rebuild(db, loan)
        return created
    if loan.principal_balance <= 0:
        return created
    insts = {i.due_date: i for i in project(loan, through=as_of)}
    d = loan.next_due_date
    while d + timedelta(days=loan.grace_days) < as_of and d <= loan.maturity_date:
        if d not in assessed_dues and d >= loan.board_next_due:
            fee = late_fee_amount(loan, insts.get(d))
            if fee > 0:
                t = Transaction(loan_id=loan.id, type="late_fee", amount=fee, due_date=d,
                                effective_date=d + timedelta(days=loan.grace_days + 1),
                                memo=f"Late charge for installment due {d:%m/%d/%Y}", created_by=actor)
                db.add(t)
                created.append(t)
                assessed_dues.add(d)
            if loan.late_fee_through is None or d > loan.late_fee_through:
                loan.late_fee_through = d
        d = next_due(loan, d)
    if created:
        db.flush()
        rebuild(db, loan)
    return created


def generate_bills(db, loan: Loan, as_of: date, actor: str = "system") -> list[Transaction]:
    """Issue monthly finance-charge bills for every complete calendar-month cycle before `as_of`."""
    if not is_adb(loan) or loan.frozen or loan.status != "active":
        return []
    last = (db.query(Transaction).filter(Transaction.loan_id == loan.id, Transaction.type == "finance_charge",
                                         Transaction.reversed.is_(False), Transaction.historical.is_(False))
            .order_by(Transaction.effective_date.desc()).first())
    start = (last.effective_date + timedelta(days=1)) if last else loan.board_interest_from
    created = []
    end = month_end(start)
    while end < as_of:
        t = Transaction(loan_id=loan.id, type="finance_charge", period_start=start, effective_date=end,
                        memo=f"Finance charge {start:%m/%d/%Y}–{end:%m/%d/%Y}", created_by=actor)
        db.add(t)
        created.append(t)
        start = end + timedelta(days=1)
        end = month_end(start)
    if created:
        db.flush()
        rebuild(db, loan)
    return created
