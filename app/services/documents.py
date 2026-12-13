"""Billing statements, payoff letters, investor statements, 1098 interest statements."""
from datetime import date, timedelta
from decimal import Decimal
import io
from pathlib import Path
import re

from sqlalchemy import func

from .. import config
from ..db import money
from ..models import Borrower, Loan, Statement, Transaction
from ..templating import render_pdf
from . import servicing
from .common import get_settings
from .parties import party_ctx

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
    safe_num = re.sub(r"[^A-Za-z0-9._-]", "_", loan.loan_number).strip(".") or str(loan.id)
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
        **party_ctx(b), "loan_number": loan.loan_number, "statement_date": st.statement_date,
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


def parse_charges(text: str) -> list[dict]:
    """'Description | 50.00' per line -> [{'description', 'amount'}] (bad lines are skipped)."""
    out = []
    for line in (text or "").splitlines():
        if "|" not in line:
            continue
        desc, amt = line.rsplit("|", 1)
        try:
            a = money(Decimal(amt.strip().replace("$", "").replace(",", "")))
        except Exception:  # noqa: BLE001
            continue
        if desc.strip() and a:
            out.append({"description": desc.strip(), "amount": a})
    return out


def payoff_context(db, loan: Loan, payoff_date: date, extra: list[dict] | None = None) -> dict:
    """Everything a payoff demand shows, in one place so the PDF, the Requests page and the email agree."""
    from datetime import timedelta
    s = get_settings(db)
    q = servicing.payoff_quote(loan, payoff_date)
    it = q["items"]
    prior = loan.accrued_interest or ZERO  # billed / previously accrued and still unpaid
    charges = parse_charges(s.get("payoff_charges"))
    extra = [c for c in (extra or []) if c.get("description") and c.get("amount")]
    charge_total = sum((c["amount"] for c in charges + extra), ZERO)
    try:
        valid = max(1, int(s.get("payoff_valid_days") or 15))
    except ValueError:
        valid = 15
    expires = payoff_date + timedelta(days=valid)
    late_warning = None
    if loan.status == "active" and loan.next_due_date and loan.next_due_date > (loan.accrual_from or payoff_date):
        late_by = loan.next_due_date + timedelta(days=loan.grace_days or 0)
        if late_by <= expires:
            nxt = servicing.amount_due(loan, loan.next_due_date).get("current")
            amt = servicing.late_fee_amount(loan, nxt)
            if amt > 0:
                late_warning = {"amount": amt, "after": late_by}
    total = q["total"] + charge_total
    payable_to = s.get("payoff_payable_to") or s.get("company_name") or ""
    ctx = {"payable_to": payable_to, "expires": expires, "company_phone": s.get("company_phone") or "",
           "company_name": s.get("company_name") or ""}
    from .email_templates import render as render_text
    try:
        terms = [t.strip() for t in render_text(s.get("payoff_terms") or "", ctx).splitlines() if t.strip()]
    except Exception:  # noqa: BLE001 — a typo in the settings text must not stop a payoff letter
        terms = [t.strip() for t in (s.get("payoff_terms") or "").splitlines() if t.strip()]
    b = loan.borrower
    return {
        "s": s, "loan": loan, "b": b, "q": q, "issued": date.today(), "payoff_date": payoff_date, "expires": expires,
        "interest_from": loan.accrual_from, "interest_new": it["interest"] - prior, "interest_prior": prior,
        "charges": charges, "extra": extra, "charge_total": charge_total, "total": total,
        "per_diem": q["per_diem"], "late_warning": late_warning, "terms": terms, "payable_to": payable_to,
        "signer": s.get("payoff_signer") or "Loan Servicing Department",
        "properties": [p for p in loan.properties] if hasattr(loan, "properties") else [],
    }


def payoff_letter_pdf(db, loan: Loan, payoff_date: date, good_through: date | None = None,
                      extra: list[dict] | None = None) -> bytes:
    return render_pdf("pdf/payoff.html", **payoff_context(db, loan, payoff_date, extra))


def _box2_balance(db, loan: Loan, year: int) -> Decimal:
    """IRS Form 1098 Box 2: principal on Jan 1 of `year`, or original principal if originated during `year`."""
    if loan.funding_date and loan.funding_date.year == year:
        return loan.original_principal
    return _balance_on(db, loan, date(year, 1, 1))


def interest_1098_rows(db, year: int) -> list[dict]:
    rows = []
    for loan in db.query(Loan).order_by(Loan.loan_number).all():
        y = ytd(db, loan.id, year)
        if y["interest"] > 0:
            rows.append({"loan": loan, "b": loan.borrower, "interest": y["interest"], "principal": y["principal"],
                         "outstanding_jan1": _box2_balance(db, loan, year)})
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
                      outstanding=_box2_balance(db, loan, year))


def statement_batches(db, limit: int = 24) -> list[dict]:
    """Statement dates with how many statements each has and how many weren't emailed (newest first)."""
    from sqlalchemy import case, func
    rows = (db.query(Statement.statement_date, func.count(Statement.id),
                     func.sum(case((Statement.emailed_at.is_(None), 1), else_=0)))
            .group_by(Statement.statement_date).order_by(Statement.statement_date.desc()).limit(limit).all())
    return [{"date": d, "count": n, "not_emailed": int(ne or 0)} for d, n, ne in rows]


def combined_statements(db, statement_date: date, only_not_emailed: bool = False, duplex: bool = False):
    """All statements of one date merged into one PDF for printing, in borrower then loan order.

    Returns (pdf bytes, number of statements, number skipped because their file is missing). When a loan has more
    than one statement for that date, only the newest is used. `duplex` adds a blank page after any statement with
    an odd number of pages, so each one starts on a new sheet when printed double-sided."""
    from pypdf import PdfReader, PdfWriter
    sts = (db.query(Statement).join(Loan, Statement.loan_id == Loan.id).join(Borrower, Loan.borrower_id == Borrower.id)
           .filter(Statement.statement_date == statement_date)
           .order_by(Borrower.name, Loan.loan_number, Statement.created_at.desc(), Statement.id.desc()).all())
    newest, seen = [], set()
    for st in sts:
        if st.loan_id not in seen:
            seen.add(st.loan_id)
            newest.append(st)
    if only_not_emailed:
        newest = [st for st in newest if st.emailed_at is None]
    root = config.company_storage().resolve()
    writer, used, missing = PdfWriter(), 0, 0
    for st in newest:
        p = Path(st.pdf_path or "")
        if not st.pdf_path or not p.is_file() or root not in p.resolve().parents:
            missing += 1
            continue
        reader = PdfReader(str(p))
        for page in reader.pages:
            writer.add_page(page)
        if duplex and len(reader.pages) % 2:
            box = reader.pages[-1].mediabox
            writer.add_blank_page(width=float(box.width), height=float(box.height))
        used += 1
    buf = io.BytesIO()
    if used:
        writer.write(buf)
    return buf.getvalue(), used, missing
