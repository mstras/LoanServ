"""Billing statements, payoff letters, investor statements, 1098 interest statements."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import re

from sqlalchemy import func

from .. import config
from ..models import Loan, Statement, Transaction
from ..templating import render_pdf
from . import servicing
from .common import get_settings

ZERO = Decimal("0.00")


def _storage(*parts) -> Path:
    p = config.company_storage().joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def ytd(db, loan_id: int, year: int) -> dict:
    q = (db.query(func.coalesce(func.sum(Transaction.interest), 0), func.coalesce(func.sum(Transaction.principal), 0),
                  func.coalesce(func.sum(Transaction.escrow), 0), func.coalesce(func.sum(Transaction.late_fee), 0) +
                  func.coalesce(func.sum(Transaction.fees), 0))
         .filter(Transaction.loan_id == loan_id, Transaction.type == "payment", Transaction.reversed.is_(False),
                 Transaction.effective_date >= date(year, 1, 1), Transaction.effective_date <= date(year, 12, 31))
         .one())
    # SUM() over Money columns already comes back converted to dollars
    return {k: Decimal(str(v or 0)).quantize(Decimal("0.01"))
            for k, v in zip(("interest", "principal", "escrow", "fees"), q)}


def statement_context(db, loan: Loan, statement_date: date) -> dict:
    s = get_settings(db)
    due = servicing.statement_due_date(loan, statement_date)
    ad = servicing.amount_due(loan, due)
    last = (db.query(Statement).filter(Statement.loan_id == loan.id, Statement.statement_date < statement_date)
            .order_by(Statement.statement_date.desc()).first())
    period_start = (last.statement_date + timedelta(days=1)) if last else servicing.add_months(statement_date, -1)
    activity = (db.query(Transaction)
                .filter(Transaction.loan_id == loan.id, Transaction.effective_date >= period_start,
                        Transaction.effective_date <= statement_date)
                .order_by(Transaction.effective_date, Transaction.id).all())
    current = ad["current"]
    late_fee_if_late = servicing.late_fee_amount(loan, current) if current else ZERO
    return {
        "s": s, "loan": loan, "b": loan.borrower, "statement_date": statement_date, "due_date": due,
        "ad": ad, "period_start": period_start, "activity": activity, "ytd": ytd(db, loan.id, statement_date.year),
        "late_after": due + timedelta(days=loan.grace_days), "late_fee_if_late": late_fee_if_late,
        "days_delinquent": servicing.days_delinquent(loan, statement_date),
    }


def generate_statement(db, loan: Loan, statement_date: date) -> Statement:
    ctx = statement_context(db, loan, statement_date)
    pdf = render_pdf("pdf/statement.html", **ctx)
    safe_num = re.sub(r"[^A-Za-z0-9._-]", "_", loan.loan_number) or str(loan.id)
    path = _storage("statements", safe_num, f"{safe_num}_{statement_date:%Y-%m-%d}.pdf")
    path.write_bytes(pdf)
    st = (db.query(Statement).filter(Statement.loan_id == loan.id, Statement.statement_date == statement_date).first())
    if not st:
        st = Statement(loan_id=loan.id, statement_date=statement_date)
        db.add(st)
    st.period_start = ctx["period_start"]
    st.due_date = ctx["due_date"]
    st.amount_due = ctx["ad"]["total"]
    st.principal_balance = loan.principal_balance
    st.pdf_path = str(path)
    db.flush()
    return st


def email_statement(db, st: Statement) -> tuple[bool, str]:
    loan = st.loan
    b = loan.borrower
    s = get_settings(db)
    from . import email_templates as et
    ok, err = et.send_system(db, "statement", b.email, {
        "name": b.name, "email": b.email, "loan_number": loan.loan_number, "statement_date": st.statement_date,
        "due_date": st.due_date, "amount_due": st.amount_due, "principal_balance": st.principal_balance,
        "portal_link": config.portal_url() if s.get("portal_enabled") == "1" else ""}, loan_id=loan.id,
        attachments=[(Path(st.pdf_path).name, Path(st.pdf_path).read_bytes(), "application/pdf")])
    if ok:
        from ..models import now
        st.emailed_at = now()
        st.email_error = ""
    else:
        st.email_error = err
    return ok, err


def run_statements(db, statement_date: date, loan_ids=None, email=True) -> dict:
    q = db.query(Loan).filter(Loan.status == "active", Loan.frozen.is_(False))
    if loan_ids:
        q = q.filter(Loan.id.in_(loan_ids))
    res = {"generated": 0, "emailed": 0, "errors": []}
    for loan in q.all():
        try:
            st = generate_statement(db, loan, statement_date)
            res["generated"] += 1
            if email and loan.borrower.email and loan.borrower.email_statements:
                ok, err = email_statement(db, st)
                if ok:
                    res["emailed"] += 1
                else:
                    res["errors"].append(f"{loan.loan_number}: {err}")
        except Exception as e:  # noqa: BLE001
            res["errors"].append(f"{loan.loan_number}: {e}")
    return res


def payoff_letter_pdf(db, loan: Loan, payoff_date: date, good_through: date) -> bytes:
    q = servicing.payoff_quote(loan, payoff_date)
    return render_pdf("pdf/payoff.html", s=get_settings(db), loan=loan, b=loan.borrower, q=q,
                      good_through=good_through, issued=date.today())


def interest_1098_rows(db, year: int) -> list[dict]:
    rows = []
    for loan in db.query(Loan).order_by(Loan.loan_number).all():
        y = ytd(db, loan.id, year)
        if y["interest"] > 0:
            rows.append({"loan": loan, "b": loan.borrower, "interest": y["interest"], "principal": y["principal"],
                         "outstanding_jan1": _balance_on(db, loan, date(year, 1, 1))})
    return rows


def _balance_on(db, loan, d: date) -> Decimal:
    t = (db.query(Transaction).filter(Transaction.loan_id == loan.id, Transaction.reversed.is_(False),
                                      Transaction.type != "reversal", Transaction.effective_date < d)
         .order_by(Transaction.effective_date.desc(), Transaction.id.desc()).first())
    if t:
        return t.principal_after
    return loan.board_principal if loan.funding_date < d else ZERO


def interest_statement_pdf(db, loan: Loan, year: int) -> bytes:
    y = ytd(db, loan.id, year)
    return render_pdf("pdf/interest_1098.html", s=get_settings(db), loan=loan, b=loan.borrower, year=year, y=y,
                      outstanding=_balance_on(db, loan, date(year, 1, 1)))
