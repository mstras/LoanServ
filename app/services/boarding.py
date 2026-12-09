"""Create (board) loans — new originations or existing loans transferred in mid-life."""
from datetime import date
from decimal import Decimal

from ..db import money
from ..models import Loan
from . import servicing


def board_loan(db, *, loan_number: str, borrower_id: int, original_principal, note_rate,
               term_months: int, funding_date: date, first_payment_date: date,
               amort_months: int | None = None, amort_type: str = "amortizing",
               interest_method: str = "30/360", pi_payment=None, escrow_payment=0,
               current_principal=None, next_due_date: date | None = None,
               interest_paid_to: date | None = None, escrow_balance=0, suspense_balance=0,
               unpaid_late_fees=0, unpaid_interest=0, **extra) -> Loan:
    note_rate = Decimal(str(note_rate))
    amort_months = int(amort_months or term_months)
    principal = money(original_principal)
    pi = money(pi_payment) if pi_payment not in (None, "", 0, "0") else servicing.default_pi_payment(
        principal, note_rate, amort_type, amort_months)
    existing = current_principal not in (None, "")
    loan = Loan(
        loan_number=loan_number, borrower_id=borrower_id, original_principal=principal, note_rate=note_rate,
        term_months=int(term_months), amort_months=amort_months, amort_type=amort_type,
        interest_method=interest_method, funding_date=funding_date, first_payment_date=first_payment_date,
        maturity_date=servicing.maturity_for(first_payment_date, int(term_months)), pi_payment=pi,
        escrow_payment=money(escrow_payment),
        board_date=date.today(),
        board_principal=money(current_principal) if existing else principal,
        board_next_due=next_due_date or first_payment_date,
        board_interest_from=interest_paid_to or funding_date,
        board_escrow=money(escrow_balance), board_suspense=money(suspense_balance),
        board_unpaid_late=money(unpaid_late_fees), board_unpaid_interest=money(unpaid_interest),
        next_due_date=next_due_date or first_payment_date, accrual_from=interest_paid_to or funding_date,
        **extra,
    )
    db.add(loan)
    db.flush()
    servicing.rebuild(db, loan)
    return loan
