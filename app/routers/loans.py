import logging
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from ..db import get_db, money
from ..deps import confirm_identity, current_user, fdate, fdec, fint, flash, fpct, redirect, render, send_back
from ..models import (PAYMENT_TYPES, AchAuthorization, BillingCycle, Borrower, Document, DrawRequest, EscrowItem, FundingEvent,
                      InsurancePolicy, Investor, Loan, LoanNote, Participation, Property, Statement, Transaction)
from ..security import encrypt
from .. import config
from ..services import documents, draws, listing, loan_docs, nacha, servicing
from ..services.investors import investor_rate
from ..services.boarding import board_loan
from ..services.parties import norm_state
from ..services.common import get_settings, audit

class ReadOnlyLoan(Exception):
    def __init__(self, loan_id):
        self.loan_id = loan_id


log = logging.getLogger("loanserv")


def _frozen_guard(request: Request, db=Depends(get_db)):
    """Archived TMO imports are read-only except for notes and documents."""
    lid = request.path_params.get("loan_id")
    if request.method == "POST" and lid and str(lid).isdigit() and not request.url.path.endswith(("/notes", "/documents")):
        loan = db.get(Loan, int(lid))
        if loan and loan.frozen:
            raise ReadOnlyLoan(loan.id)


router = APIRouter(prefix="/loans", dependencies=[Depends(_frozen_guard)])
ZERO = Decimal("0.00")


def _loan(db, loan_id) -> Loan:
    loan = db.get(Loan, loan_id)
    if not loan:
        raise HTTPException(404)
    return loan



@router.get("")
def loan_list(request: Request, status: str = "active", q: str = "", sort: str = "loan", dir: str = "asc",
              page: int = 1, per: int = 50, db=Depends(get_db), user=Depends(current_user)):
    query = db.query(Loan).join(Borrower).options(selectinload(Loan.properties), selectinload(Loan.borrower))
    if status != "all":
        query = query.filter(Loan.status == status)
    if q:
        like = f"%{q}%"
        at_property = select(Property.loan_id).where(Property.street.ilike(like) | Property.city.ilike(like) |
                                                     Property.zip.ilike(like))
        query = query.filter((Loan.loan_number.ilike(like)) | (Borrower.name.ilike(like)) |
                             (Loan.collateral.ilike(like)) | Loan.id.in_(at_property))
    loans = query.all()
    today = date.today()
    dq = {}

    def days_late(loan):
        if loan.id not in dq:
            dq[loan.id] = servicing.days_delinquent(loan, today) if loan.status == "active" else -1
        return dq[loan.id]

    def address(loan):
        pr = next((p for p in loan.properties if p.primary), None) or (loan.properties[0] if loan.properties else None)
        return pr.address if pr else (loan.collateral or "")
    keys = {"loan": lambda l: l.loan_number, "borrower": lambda l: l.borrower.name, "property": address,
            "type": lambda l: l.loan_type, "rate": lambda l: l.note_rate, "principal": lambda l: l.principal_balance,
            "payment": lambda l: l.pi_payment + l.escrow_payment, "due": lambda l: l.next_due_date,
            "maturity": lambda l: l.maturity_date, "status": days_late}
    loans, sort, desc = listing.sort_rows(loans, sort, dir == "desc", keys, "loan")
    pg = listing.page_of(loans, page, per)
    for l in pg["rows"]:
        days_late(l)
    return render(request, "loans/list.html", pg=pg, loans=pg["rows"], status=status, q=q, dq=dq, sort=sort,
                  desc=desc, total_principal=sum((l.principal_balance for l in loans), ZERO), address=address)


@router.get("/new")
def new_loan(request: Request, borrower_id: int = 0, db=Depends(get_db), user=Depends(current_user)):
    borrowers = db.query(Borrower).order_by(Borrower.name).all()
    n = db.query(Loan).count() + 1001
    return render(request, "loans/new.html", borrowers=borrowers, borrower_id=borrower_id,
                  suggested=f"{n}", today=date.today())


@router.post("/new")
async def create_loan(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    try:
        errors = {}
        if not (f.get("loan_number") or "").strip():
            errors["loan_number"] = "Enter a loan number."
        elif db.query(Loan).filter(Loan.loan_number == f["loan_number"].strip()).first():
            errors["loan_number"] = f"Loan {f['loan_number'].strip()} already exists."
        bid = fint(f.get("borrower_id"))
        if not bid:
            from ..services.parties import apply_form, problem_fields
            b = Borrower(name="")
            problems = apply_form(b, {k[2:]: v for k, v in f.items() if k.startswith("b_")})
            errors.update(problem_fields(problems, "b_"))
        funding = fdate(f.get("funding_date"))
        first = fdate(f.get("first_payment_date"))
        if not funding:
            errors["funding_date"] = "Enter the funding date."
        if not first:
            errors["first_payment_date"] = "Enter the first payment date."
        for k, label in (("original_principal", "the original principal"), ("note_rate", "the note rate")):
            try:
                v = fdec(f.get(k))
                if k == "original_principal" and v <= 0:
                    errors[k] = "Enter an amount greater than zero."
                elif k == "note_rate" and v < 0:
                    errors[k] = "Rate cannot be negative."
            except Exception:  # noqa: BLE001
                errors[k] = f"Enter {label} as a number."
        for k, label in (("pi_payment", "P&I payment"), ("escrow_payment", "Escrow payment"),
                         ("late_fee_value", "Late fee"), ("late_fee_min", "Minimum late fee"),
                         ("prepay_penalty_pct", "Prepayment penalty"), ("servicing_fee_rate", "Servicing fee"),
                         ("commitment", "Commitment")):
            if f.get(k):
                try:
                    if fdec(f.get(k)) < 0:
                        errors[k] = f"{label} cannot be negative."
                except Exception:  # noqa: BLE001
                    errors[k] = f"Enter {label.lower()} as a number."
        if fint(f.get("term_months")) <= 0:
            errors["term_months"] = "Enter the term in months."
        if errors:
            db.rollback()
            return send_back(request, f, errors, "/loans/new")
        if not bid:
            db.add(b)
            db.flush()
            bid = b.id
        existing = f.get("boarding") == "existing"
        ptype = f.get("payment_type") or {"interest_only": "io"}.get(f.get("amort_type"), "pi")
        term = fint(f.get("term_months"))
        amort = fint(f.get("amort_months")) or None
        if ptype == "balloon" and (not amort or amort <= term):
            db.rollback()
            return send_back(request, f, {"amort_months": "For a balloon, the amortization must be longer than the term."},
                             "/loans/new")
        if ptype == "pi" and not f.get("payment_type") and amort and amort > term:
            ptype = "balloon"  # older forms: a longer amortization meant a balloon
        loan = board_loan(
            db, loan_number=f["loan_number"].strip(), borrower_id=bid,
            original_principal=fdec(f.get("original_principal")), note_rate=fpct(f.get("note_rate")),
            term_months=term, amort_months=amort if ptype == "balloon" else None,
            amort_type="interest_only" if ptype == "io" else "amortizing",
            interest_method=f.get("interest_method") or "30/360",
            funding_date=funding, first_payment_date=first,
            pi_payment=fdec(f.get("pi_payment")) if f.get("pi_payment") else None,
            escrow_payment=fdec(f.get("escrow_payment")),
            current_principal=fdec(f.get("current_principal")) if existing and f.get("current_principal") else None,
            next_due_date=fdate(f.get("next_due_date")) if existing else None,
            interest_paid_to=fdate(f.get("interest_paid_to")) if existing else None,
            escrow_balance=fdec(f.get("escrow_balance")) if existing else 0,
            suspense_balance=fdec(f.get("suspense_balance")) if existing else 0,
            unpaid_late_fees=fdec(f.get("unpaid_late_fees")) if existing else 0,
            unpaid_interest=fdec(f.get("unpaid_interest")) if existing else 0,
            loan_type=f.get("loan_type") or "Commercial", collateral=f.get("collateral") or "",
            late_fee_type=f.get("late_fee_type") or "pct",
            late_fee_value=(fpct(f.get("late_fee_value"), "5") if (f.get("late_fee_type") or "pct") == "pct"
                            else fdec(f.get("late_fee_value"))),
            late_fee_min=fdec(f.get("late_fee_min")), grace_days=fint(f.get("grace_days"), 10),
            prepay_penalty_pct=fpct(f.get("prepay_penalty_pct")), prepay_penalty_months=fint(f.get("prepay_penalty_months")),
            servicing_fee_rate=fpct(f.get("servicing_fee_rate")), excess_to_principal=f.get("excess_to_principal") == "1",
            billing_method=f.get("billing_method") or "scheduled", commitment=fdec(f.get("commitment")),
            notes=f.get("notes") or "",
        )
        audit(db, user.email, "loan.board", "loan", loan.id, loan.loan_number)
        db.commit()
        flash(request, f"Loan {loan.loan_number} boarded.")
        return redirect(f"/loans/{loan.id}")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return send_back(request, f, {"": f"The loan wasn't created: {e}"}, "/loans/new")


@router.get("/{loan_id}")
def loan_detail(request: Request, loan_id: int, tab: str = "overview", db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    today = date.today()
    if loan.status == "active":
        due, ad, billed = servicing.due_for_display(loan, today)
    else:
        due, ad, billed = loan.next_due_date, None, None
    payoff_q = servicing.payoff_quote(loan, today) if loan.status == "active" and not loan.frozen else None
    accrued = payoff_q["items"]["interest"] if payoff_q else None
    payoff_today = payoff_q["total"] if payoff_q else None
    days_to_maturity = (loan.maturity_date - today).days if loan.maturity_date else None
    ctx = dict(loan=loan, tab=tab, today=today, ad=ad, due=due, dq=servicing.days_delinquent(loan, today),
               per_diem=servicing.per_diem(loan), ytd=documents.ytd(db, loan.id, today.year), accrued=accrued,
               payoff_today=payoff_today, days_to_maturity=days_to_maturity, billed=billed)
    if tab == "overview":
        if loan.commitment and not loan.frozen:
            drawn_tot = draws.total_drawn(db, loan)
            ctx["ov_drawn"] = drawn_tot
            ctx["ov_holdback"] = draws.holdback(db, loan)
            ctx["ov_drawn_pct"] = min(100.0, round(float(drawn_tot / loan.commitment * 100), 1)) if loan.commitment > 0 else 0.0
        parts = [p for p in loan.participations
                 if p.active and ((p.pct is not None and p.pct > 0) or (p.balance and p.balance > 0))]
        if parts and loan.principal_balance > 0:
            inv_funded = sum((p.balance if p.pct is None else (p.pct * loan.principal_balance) for p in parts), ZERO)
            ctx["ov_investor_funded"] = inv_funded
            ctx["ov_investor_count"] = len(parts)
            ctx["ov_investor_pct"] = min(100.0, round(float(inv_funded / loan.principal_balance * 100), 1))
    if tab == "ledger":
        ctx["txns"] = (db.query(Transaction).filter(Transaction.loan_id == loan.id)
                       .order_by(Transaction.effective_date.desc(), Transaction.id.desc()).all())
    if tab == "schedule":
        ctx["schedule"] = servicing.project(loan) if loan.status == "active" else []
        ctx["original"] = request.query_params.get("original") == "1"
        if ctx["original"]:
            ctx["schedule"] = servicing.original_schedule(loan)
    if tab == "escrow":
        annual = sum((i.annual_amount for i in loan.escrow_items), ZERO)
        ctx["escrow_annual"] = annual
        ctx["escrow_suggested"] = money(annual / 12) if annual else ZERO
        ctx["escrow_txns"] = (db.query(Transaction).filter(Transaction.loan_id == loan.id, Transaction.escrow != 0,
                                                           Transaction.reversed.is_(False))
                              .order_by(Transaction.effective_date.desc()).limit(50).all())
    if tab == "investors":
        ctx["investors"] = db.query(Investor).order_by(Investor.name).all()
        ctx["rates"] = {p.id: investor_rate(loan, p) for p in loan.participations}
        from ..models import Distribution
        from sqlalchemy import func as _f
        got = {inv: (pr or ZERO, it or ZERO, n or ZERO) for inv, pr, it, n in db.query(
            Distribution.investor_id, _f.sum(Distribution.principal), _f.sum(Distribution.interest),
            _f.sum(Distribution.net)).filter(Distribution.loan_id == loan.id).group_by(Distribution.investor_id)}
        ctx["received"] = got  # per investor: principal, interest, net received on this loan
        ctx["active_parts"] = sorted((p for p in loan.participations if p.active), key=lambda p: -p.balance)
        ctx["ended_parts"] = sorted((p for p in loan.participations if not p.active),
                                    key=lambda p: p.ended_on, reverse=True)
        ctx["default_lockup"] = get_settings(db).get("default_lockup_months") or "0"
        ctx["events"] = (db.query(FundingEvent).filter(FundingEvent.loan_id == loan.id)
                         .order_by(FundingEvent.effective_date.desc(), FundingEvent.id.desc()).limit(300).all())
    if tab == "draws":
        ctx["budget"] = draws.budget_summary(loan)
        ctx["drawn"] = draws.total_drawn(db, loan) if not loan.frozen else None
        ctx["holdback"] = draws.holdback(db, loan) if not loan.frozen else None
        ctx["investors"] = db.query(Investor).order_by(Investor.name).all()
    if tab == "billing":
        ctx["charges"] = (db.query(Transaction).filter(Transaction.loan_id == loan.id,
                                                       Transaction.type == "finance_charge",
                                                       Transaction.historical.is_(False))
                          .order_by(Transaction.effective_date.desc()).all())
        ctx["cycles"] = (db.query(BillingCycle).filter(BillingCycle.loan_id == loan.id)
                         .order_by(BillingCycle.start.desc()).all())
        ctx["unbilled"] = servicing.unbilled_interest(loan, today) if servicing.is_adb(loan) and not loan.frozen else None
    if tab == "notes":
        ctx["notes"] = db.query(LoanNote).filter(LoanNote.loan_id == loan.id).order_by(LoanNote.at.desc()).all()
    ctx["doc_count"] = db.query(func.count(Document.id)).filter(Document.loan_id == loan.id).scalar()
    if tab == "documents":
        docs = (db.query(Document).filter(Document.loan_id == loan.id)
                .order_by(Document.doc_date.desc(), Document.id.desc()).all())
        cat = request.query_params.get("cat") or ""
        ctx["doc_cats"] = [(k, v, sum(1 for d in docs if (d.category or "") == k))
                           for k, v in loan_docs.CATEGORIES + [("", "Uncategorized")]]
        ctx["docs"] = [d for d in docs if not cat or (d.category or "") == (cat if cat != "none" else "")]
        ctx["doc_cat"], ctx["doc_total"] = cat, len(docs)
        ctx["doc_bytes"] = sum(d.size or 0 for d in docs)
        ctx["categories"], ctx["doc_label"], ctx["doc_kind"] = loan_docs.CATEGORIES, loan_docs.label, loan_docs.kind
        ctx["doc_inline"] = loan_docs.inline_type
        ctx["doc_shared"] = sum(1 for d in docs if d.share_borrower or d.share_investors)
        st = get_settings(db)
        ctx["portal_on"] = st.get("portal_enabled") == "1"
        ctx["inv_portal_on"] = st.get("investor_portal_enabled") == "1"
        ctx["has_investors"] = db.query(Participation).filter(Participation.loan_id == loan.id).count() > 0
        if cat == "shared":
            ctx["docs"] = [d for d in docs if d.share_borrower or d.share_investors]
        ctx["doc_today"] = date.today()
    if tab == "terms":
        ctx["payment_types"] = PAYMENT_TYPES
        if not loan.frozen and loan.status == "active":
            proj = servicing.project(loan)
            ctx["final"] = proj[-1] if proj else None
            ctx["regular"] = proj[0] if proj else None
    if tab == "statements":
        ctx["statements"] = (db.query(Statement).filter(Statement.loan_id == loan.id)
                             .order_by(Statement.statement_date.desc()).all())
    return render(request, "loans/detail.html", **ctx)


@router.post("/{loan_id}/edit")
async def edit_loan(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    before = {k: str(getattr(loan, k)) for k in ("note_rate", "pi_payment", "escrow_payment", "status", "grace_days",
                                                 "late_fee_type", "late_fee_value", "servicing_fee_rate", "amort_type",
                                                 "term_months", "amort_months", "maturity_date")}
    ptype = f.get("payment_type") or loan.payment_type
    term = fint(f.get("term_months"), loan.term_months) or loan.term_months
    amort = fint(f.get("amort_months"), loan.amort_months) or loan.amort_months
    back = f"/loans/{loan_id}?tab=terms"
    if ptype not in PAYMENT_TYPES:
        return send_back(request, f, {"payment_type": "Choose a payment type."}, back)
    if not 1 <= term <= 600:
        return send_back(request, f, {"term_months": "Enter a term from 1 to 600 months."}, back)
    if ptype == "balloon" and not 1 <= amort <= 600:
        return send_back(request, f, {"amort_months": "Enter an amortization from 1 to 600 months."}, back)
    if ptype == "balloon" and amort <= term:
        return send_back(request, f, {"amort_months": f"For a balloon, the amortization must be longer than the term "
                                                      f"({term} months). Choose “P&I — fully amortizing” if it pays off "
                                                      f"over the term."}, back)
    try:
        note_rate = fpct(f.get("note_rate"))
        pi_payment = fdec(f.get("pi_payment"))
        escrow_payment = fdec(f.get("escrow_payment"))
        late_fee_type = f.get("late_fee_type") or "pct"
        late_fee_value = fpct(f.get("late_fee_value")) if late_fee_type == "pct" else fdec(f.get("late_fee_value"))
        late_fee_min = fdec(f.get("late_fee_min"))
        grace_days = fint(f.get("grace_days"), 10)
        prepay_penalty_pct = fpct(f.get("prepay_penalty_pct"))
        prepay_penalty_months = fint(f.get("prepay_penalty_months"))
        servicing_fee_rate = fpct(f.get("servicing_fee_rate"))
        commitment = fdec(f.get("commitment"))
        if any(v < 0 for v in (note_rate, pi_payment, escrow_payment, late_fee_value, late_fee_min,
                               prepay_penalty_pct, servicing_fee_rate, commitment)) or grace_days < 0 or prepay_penalty_months < 0:
            raise ValueError("Rates, payments, fees, grace days, and commitment cannot be negative.")
        if term <= 0:
            raise ValueError("Term must be greater than zero.")
        loan.status = f.get("status") or loan.status
        loan.loan_type = f.get("loan_type") or loan.loan_type
        loan.collateral = f.get("collateral", loan.collateral)
        loan.note_rate = note_rate
        loan.interest_method = f.get("interest_method") or loan.interest_method
        loan.pi_payment = pi_payment
        loan.escrow_payment = escrow_payment
        loan.late_fee_type = late_fee_type
        loan.late_fee_value = late_fee_value
        loan.late_fee_min = late_fee_min
        loan.grace_days = grace_days
        loan.prepay_penalty_pct = prepay_penalty_pct
        loan.prepay_penalty_months = prepay_penalty_months
        loan.servicing_fee_rate = servicing_fee_rate
        loan.excess_to_principal = f.get("excess_to_principal") == "1"
        loan.billing_method = f.get("billing_method") or loan.billing_method
        loan.commitment = commitment
        loan.amort_type = "interest_only" if ptype == "io" else "amortizing"
        loan.amort_months = amort if ptype == "balloon" else term
        new_maturity = fdate(f.get("maturity_date")) if f.get("maturity_date") else loan.maturity_date
        if term != loan.term_months and new_maturity == loan.maturity_date:
            new_maturity = servicing.maturity_for(loan.first_payment_date, term)  # a new term moves maturity
        loan.term_months, loan.maturity_date = term, new_maturity
        loan.notes = f.get("notes", loan.notes)
        servicing.rebuild(db, loan)
        after = {k: str(getattr(loan, k)) for k in before}
        audit(db, user.email, "loan.edit", "loan", loan.id, {k: (before[k], after[k]) for k in before if before[k] != after[k]})
        db.commit()
        flash(request, "Loan terms updated (ledger re-applied with the new terms).")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The terms weren't updated: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=terms")


@router.post("/{loan_id}/payment/preview")
async def preview_payment(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    """Show how a payment would be applied before posting it: the real posting logic, then rolled back."""
    loan = _loan(db, loan_id)
    f = await request.form()
    back = f"/loans/{loan_id}"
    try:
        amt = money(fdec(f.get("amount")))
    except Exception:  # noqa: BLE001
        return send_back(request, f, {"amount": "Enter the amount received."}, back)
    if amt <= 0:
        return send_back(request, f, {"amount": "Enter an amount greater than zero."}, back)
    eff = fdate(f.get("effective_date"), None)
    if not eff:
        return send_back(request, f, {"effective_date": "Enter the date the payment was received."}, back)
    today = date.today()
    due_before = servicing.amount_due(loan, servicing.statement_due_date(loan, eff))["total"] if loan.status == "active" else None
    before = {"principal": loan.principal_balance, "next_due": loan.next_due_date, "status": loan.status}
    dupes = (db.query(Transaction).filter(Transaction.loan_id == loan.id, Transaction.type == "payment",
                                          Transaction.amount == amt, Transaction.effective_date == eff,
                                          Transaction.reversed.is_(False)).count())
    try:
        from ..services import ledger as _ledger
        with _ledger.suppress():
            t = servicing.post(db, loan, user.email, type="payment", amount=amt, effective_date=eff,
                               method=f.get("method") or "check", reference=f.get("reference") or "",
                               memo=f.get("memo") or "", is_payoff=f.get("is_payoff") == "1")
        split = {"fees": t.late_fee + t.fees, "interest": t.interest, "principal": t.principal, "escrow": t.escrow,
                 "suspense": t.suspense, "installments": t.installments, "due_date": t.due_date}
        after = {"principal": loan.principal_balance, "next_due": loan.next_due_date, "status": loan.status}
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return send_back(request, f, {"amount": f"This payment can't be posted: {e}"}, back)
    finally:
        db.rollback()  # nothing is saved until "Post payment"
    warnings = []
    if dupes:
        warnings.append(f"A payment of ${amt:,.2f} dated {eff:%m/%d/%Y} is already posted on this loan. "
                        "Make sure this isn't the same payment twice.")
    if eff > today:
        warnings.append(f"The effective date is in the future ({eff:%m/%d/%Y}).")
    elif (today - eff).days > 30:
        warnings.append(f"The effective date is {(today - eff).days} days ago. Later activity will be recalculated.")
    if due_before is not None and f.get("is_payoff") != "1" and due_before > 0 and amt != due_before:
        warnings.append(f"The amount due is ${due_before:,.2f}; this payment is "
                        f"{'more' if amt > due_before else 'less'} by ${abs(amt - due_before):,.2f}.")
    if split["suspense"] > 0:
        warnings.append(f"${split['suspense']:,.2f} can't be applied yet and will be held as unapplied funds.")
    fields = {k: v for k, v in f.items() if k in ("amount", "effective_date", "method", "reference", "memo",
                                                   "is_payoff", "send_receipt")}
    return render(request, "loans/payment_preview.html", loan=loan, amt=amt, eff=eff, split=split, before=before,
                  after=after, warnings=warnings, fields=fields, method=f.get("method") or "check",
                  is_payoff=f.get("is_payoff") == "1")


@router.post("/{loan_id}/payment/edit")
async def edit_payment(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    """Back from the preview to the payment form, with everything still filled in."""
    f = await request.form()
    return send_back(request, f, {}, f"/loans/{loan_id}")


@router.post("/{loan_id}/payment")
async def post_payment(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        amt = money(fdec(f.get("amount")))
        if amt <= 0:
            raise ValueError("Amount must be positive.")
        t = servicing.post(db, loan, user.email, type="payment", amount=amt,
                           effective_date=fdate(f.get("effective_date"), date.today()),
                           method=f.get("method") or "check", reference=f.get("reference") or "",
                           memo=f.get("memo") or "", is_payoff=f.get("is_payoff") == "1")
        audit(db, user.email, "payment.post", "loan", loan.id,
              f"${t.amount:,.2f} by {t.method or 'check'}, effective {t.effective_date:%m/%d/%Y}")
        if f.get("send_receipt") == "1":
            from ..services.ach import _receipt
            _receipt(db, loan, t)
        db.commit()
        msg = (f"Payment of ${amt:,.2f} posted: principal ${t.principal:,.2f}, interest ${t.interest:,.2f}, "
               f"escrow ${t.escrow:,.2f}, fees ${t.late_fee + t.fees:,.2f}")
        if t.suspense:
            msg += f", suspense {'+' if t.suspense > 0 else ''}{t.suspense:,.2f}"
        flash(request, msg)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The payment wasn't posted: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=ledger")


@router.post("/{loan_id}/txn")
async def post_txn(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    typ = f.get("type")
    try:
        if typ not in ("fee", "waiver", "draw", "escrow_disbursement", "adjustment", "suspense_refund", "late_fee"):
            raise ValueError("Unknown transaction type.")
        kw = dict(type=typ, effective_date=fdate(f.get("effective_date"), date.today()), memo=f.get("memo") or "",
                  reference=f.get("reference") or "", amount=money(fdec(f.get("amount"))))
        if typ in ("fee", "draw", "escrow_disbursement", "suspense_refund", "late_fee") and kw["amount"] <= 0:
            raise ValueError("Amount must be positive.")
        if typ == "waiver":
            kw["late_fee"] = money(fdec(f.get("waive_late")))
            kw["fees"] = money(fdec(f.get("waive_fees")))
            if kw["late_fee"] < 0 or kw["fees"] < 0 or (kw["late_fee"] + kw["fees"]) <= 0:
                raise ValueError("Enter a positive amount to waive.")
            kw["amount"] = kw["late_fee"] + kw["fees"]
        if typ == "adjustment":
            for k in ("principal", "interest", "escrow", "suspense", "late_fee", "fees"):
                kw[k] = money(fdec(f.get(f"adj_{k}")))
        if typ == "late_fee":
            kw["due_date"] = loan.next_due_date
        t = servicing.post(db, loan, user.email, **kw)
        audit(db, user.email, f"txn.{typ}", "loan", loan.id, f"#{t.id} {kw['amount']}")
        db.commit()
        flash(request, f"{typ.replace('_', ' ').title()} recorded.")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"That wasn't recorded: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=ledger")


@router.post("/{loan_id}/txn/{txn_id}/reverse")
async def reverse_txn(request: Request, loan_id: int, txn_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    t = db.get(Transaction, txn_id)
    if not t or t.loan_id != loan.id or t.reversed or t.type == "reversal":
        flash(request, "Cannot reverse that transaction.", "err")
        return redirect(f"/loans/{loan_id}?tab=ledger")
    servicing.reverse(db, loan, t, user.email, f.get("reason") or "reversed")
    if f.get("nsf_fee"):
        fee = money(fdec(f.get("nsf_fee")))
        if fee > 0:
            servicing.post(db, loan, user.email, type="fee", amount=fee, effective_date=date.today(),
                           memo="Returned payment fee")
    audit(db, user.email, "txn.reverse", "transaction", t.id, f.get("reason"))
    db.commit()
    flash(request, f"Transaction #{t.id} reversed.")
    return redirect(f"/loans/{loan_id}?tab=ledger")


@router.post("/{loan_id}/late-fees")
def run_late_fees(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    fees = servicing.assess_late_fees(db, loan, date.today(), user.email)
    db.commit()
    flash(request, f"{len(fees)} late charge{'s' if len(fees) != 1 else ''} assessed.")
    return redirect(f"/loans/{loan_id}?tab=ledger")


@router.get("/{loan_id}/payoff")
def payoff(request: Request, loan_id: int, on: str = "", db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    d = fdate(on, date.today() + timedelta(days=10))
    pc = documents.payoff_context(db, loan, d)
    return render(request, "loans/payoff.html", loan=loan, q=pc["q"], pc=pc, on=d)


@router.post("/{loan_id}/payoff/save")
async def save_payoff(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    """Keep this payoff demand statement on the loan's Documents tab, optionally shared with the borrower."""
    loan = _loan(db, loan_id)
    f = await request.form()
    d = fdate(f.get("on"), date.today() + timedelta(days=10))
    pdf = documents.payoff_letter_pdf(db, loan, d)
    name = loan_docs.safe_name(f"Payoff statement {loan.loan_number} {d:%Y-%m-%d}.pdf")
    dest = loan_docs.new_path(loan.id, name)
    dest.write_bytes(pdf)
    doc = Document(loan_id=loan.id, description=f"Payoff statement — payoff date {d:%m/%d/%Y}", file_name=name,
                   path=str(dest), doc_date=date.today(), category="payoff", size=len(pdf), uploaded_by=user.email)
    loan_docs.set_sharing(doc, f.get("share_borrower") == "1", f.get("share_investors") == "1")
    db.add(doc)
    audit(db, user.email, "document.upload", "loan", loan.id, f"{name} (payoff statement; {loan_docs.sharing_text(doc)})")
    note = ""
    if (doc.share_borrower or doc.share_investors) and f.get("notify") == "1":
        res = loan_docs.notify(db, loan, [doc], doc.share_borrower, doc.share_investors)
        audit(db, user.email, "document.notify", "loan", loan.id, loan_docs.notify_text(res) or "nobody to email")
        note = loan_docs.notify_text(res)
    db.commit()
    flash(request, "Payoff statement saved to the loan's documents"
                   + (f" and {loan_docs.sharing_text(doc)}" if doc.share_borrower or doc.share_investors else "")
                   + (f" — {note}" if note else ""))
    return redirect(f"/loans/{loan.id}?tab=documents")


@router.get("/{loan_id}/payoff.pdf")
def payoff_pdf(loan_id: int, on: str = "", good: str = "", db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    d = fdate(on, date.today() + timedelta(days=10))
    pdf = documents.payoff_letter_pdf(db, loan, d, fdate(good, d))
    safe_num = re.sub(r"[^A-Za-z0-9_-]", "_", loan.loan_number or str(loan.id))
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="payoff_{safe_num}_{d}.pdf"'})


# --- escrow
@router.post("/{loan_id}/escrow")
async def add_escrow_item(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        amt = money(fdec(f.get("amount")))
        if amt < 0:
            raise ValueError("Escrow item amount cannot be negative.")
        next_due = fdate(f.get("next_due"))
    except Exception as e:  # noqa: BLE001
        flash(request, f"Escrow item not added: {e}", "err")
        return redirect(f"/loans/{loan_id}?tab=escrow")
    db.add(EscrowItem(loan_id=loan.id, kind=f.get("kind") or "Property tax", payee=f.get("payee") or "",
                      amount=amt, frequency=f.get("frequency") or "annual",
                      next_due=next_due, policy_number=f.get("policy_number") or "",
                      notes=f.get("notes") or ""))
    audit(db, user.email, "escrow.item_add", "loan", loan.id, f.get("payee"))
    db.commit()
    return redirect(f"/loans/{loan_id}?tab=escrow")


@router.post("/{loan_id}/escrow/{item_id}/delete")
def del_escrow_item(loan_id: int, item_id: int, db=Depends(get_db), user=Depends(current_user)):
    it = db.get(EscrowItem, item_id)
    if it and it.loan_id == loan_id:
        db.delete(it)
        audit(db, user.email, "escrow.item_delete", "loan", loan_id, it.payee)
        db.commit()
    return redirect(f"/loans/{loan_id}?tab=escrow")


@router.post("/{loan_id}/escrow/{item_id}/disburse")
async def disburse_escrow(request: Request, loan_id: int, item_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    it = db.get(EscrowItem, item_id)
    if not it or it.loan_id != loan.id:
        raise HTTPException(404)
    f = await request.form()
    amt = money(fdec(f.get("amount"))) if f.get("amount") else it.amount
    if amt <= 0:
        flash(request, "Disbursement amount must be positive.", "err")
        return redirect(f"/loans/{loan_id}?tab=escrow")
    d = fdate(f.get("effective_date"), date.today())
    servicing.post(db, loan, user.email, type="escrow_disbursement", amount=amt, effective_date=d,
                   reference=f.get("reference") or "", memo=f"{it.kind} — {it.payee}")
    step = {"annual": 12, "semiannual": 6, "quarterly": 3, "monthly": 1}.get(it.frequency, 12)
    if it.next_due:
        it.next_due = servicing.add_months(it.next_due, step)
    audit(db, user.email, "escrow.disburse", "loan", loan.id, f"${money(amt):,.2f} to {it.payee}")
    db.commit()
    flash(request, f"Disbursed ${amt:,.2f} to {it.payee}" + (" — escrow is now negative (advance)" if loan.escrow_balance < 0 else ""))
    return redirect(f"/loans/{loan_id}?tab=escrow")


# --- ACH authorizations
@router.post("/{loan_id}/ach")
async def add_ach(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    routing = (f.get("routing") or "").strip()
    acct = (f.get("account") or "").strip().replace(" ", "")
    if not nacha.valid_routing(routing):
        flash(request, "Routing number failed the ABA checksum.", "err")
        return redirect(f"/loans/{loan_id}?tab=ach")
    if not acct.isalnum() or not 4 <= len(acct) <= 17:
        flash(request, "Account number must be 4–17 letters/digits.", "err")
        return redirect(f"/loans/{loan_id}?tab=ach")
    atype = f.get("account_type") if f.get("account_type") in ("checking", "savings") else "checking"
    sec = f.get("sec_code") if f.get("sec_code") in ("PPD", "CCD", "WEB") else "PPD"
    day = min(max(fint(f.get("draft_day"), 1), 1), 28)
    a = AchAuthorization(loan_id=loan.id, account_name=(f.get("account_name") or loan.borrower.name)[:100], routing=routing,
                         account_enc=encrypt(acct), account_last4=acct[-4:], account_type=atype,
                         recurring=True, amount_mode=f.get("amount_mode") or "regular",
                         fixed_amount=money(fdec(f.get("fixed_amount"))), draft_day=day,
                         sec_code=sec, authorized_via=(f.get("authorized_via") or "signed form")[:100])
    db.add(a)
    audit(db, user.email, "ach.auth_add", "loan", loan.id, f"{routing} ****{acct[-4:]}")
    db.commit()
    flash(request, "ACH authorization saved.")
    return redirect(f"/loans/{loan_id}?tab=ach")


@router.post("/{loan_id}/ach/{auth_id}/toggle")
def toggle_ach(request: Request, loan_id: int, auth_id: int, db=Depends(get_db), user=Depends(current_user)):
    a = db.get(AchAuthorization, auth_id)
    if a and a.loan_id == loan_id:
        a.active = not a.active
        audit(db, user.email, "ach.auth_toggle", "loan", loan_id, f"{a.id} active={a.active}")
        db.commit()
    return redirect(f"/loans/{loan_id}?tab=ach")


# --- participations
def _lockup(f, start: date):
    """Lock-up from the add-investor form: a number of months from the effective date, or an explicit date."""
    if f.get("lockup_until"):
        return fdate(f.get("lockup_until"))
    months = int(f.get("lockup_months") or 0)
    return servicing.add_months(start, months) if months > 0 else None


@router.post("/{loan_id}/participations/{pid}/lockup")
async def set_lockup(request: Request, loan_id: int, pid: int, db=Depends(get_db), user=Depends(current_user)):
    p = db.get(Participation, pid)
    if not p or p.loan_id != loan_id:
        raise HTTPException(404)
    f = await request.form()
    p.locked_until = fdate(f.get("locked_until"), None) if f.get("locked_until") else None
    audit(db, user.email, "participation.lockup", "loan", loan_id, f"{p.investor.name}: {p.locked_until or 'none'}")
    db.commit()
    flash(request, f"{p.investor.name} can request a return of funds "
          + (f"from {p.locked_until:%m/%d/%Y}" if p.locked_until else "at any time"))
    return redirect(f"/loans/{loan_id}?tab=investors")


@router.post("/{loan_id}/participations")
async def add_participation(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        inv_id = fint(f.get("investor_id"))
        rate = fpct(f.get("lender_rate")) if f.get("lender_rate") else None
        prior = next((p for p in loan.participations if p.investor_id == inv_id), None)
        if prior is not None and prior.active:
            raise ValueError("That investor already participates. Use funding or transfer instead.")
        if prior is not None and (f.get("mode") == "pct" or prior.pct is not None):
            raise ValueError(f"{prior.investor.name} held a {'percentage' if prior.pct is not None else 'dollar'} "
                             "share in this loan before. They can come back with dollar funding only "
                             "if they had a dollar position.")
        if f.get("mode") == "pct":
            pct = fpct(f.get("amount"))
            dollar_pct = (sum((p.balance for p in loan.participations if p.pct is None), Decimal(0))
                          / loan.principal_balance) if loan.principal_balance > 0 else Decimal(0)
            total = sum((p.pct or 0 for p in loan.participations if p.active), Decimal(0)) + pct + dollar_pct
            if pct <= 0 or total > Decimal("1.000001"):
                raise ValueError("Percentage must be > 0 and total participation cannot exceed 100%.")
            db.add(Participation(loan_id=loan.id, investor_id=inv_id, pct=pct, lender_rate=rate))
            db.flush()
            db.refresh(loan)
            servicing.rebuild(db, loan)
        else:
            amt = money(fdec(f.get("amount")))
            pct_used = sum((p.pct for p in loan.participations if p.pct is not None and p.active), Decimal(0))
            max_dollar = money(loan.principal_balance * max(Decimal(0), Decimal(1) - pct_used))
            funded = sum((p.balance for p in loan.participations if p.pct is None), Decimal(0))
            if amt <= 0 or funded + amt > max_dollar:
                raise ValueError(f"Dollar amount must be > 0 and total funding cannot exceed the "
                                 f"${max_dollar:,.2f} available principal balance.")
            draws.add_funding(db, loan, inv_id, amt, fdate(f.get("effective_date"), date.today()), user.email,
                              kind="fund", memo=f.get("memo") or "Buy-in", lender_rate=rate)
        db.flush()
        p_new = db.query(Participation).filter_by(loan_id=loan.id, investor_id=inv_id).first()
        if p_new:
            p_new.locked_until = _lockup(f, fdate(f.get("effective_date"), date.today()))
        audit(db, user.email, "participation.add", "loan", loan.id, f"{inv_id} {f.get('mode')} {f.get('amount')}")
        db.commit()
        flash(request, "Participation added. It applies to payments posted from now on.")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The participation wasn't added: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=investors")


@router.post("/{loan_id}/participations/transfer")
async def transfer_participation(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        draws.transfer(db, loan, fint(f.get("from_id")), fint(f.get("to_id")), fdec(f.get("amount")),
                       fdate(f.get("effective_date"), date.today()), user.email, f.get("memo") or "")
        db.commit()
        flash(request, "Transfer recorded.")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The transfer wasn't recorded: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=investors")


@router.post("/{loan_id}/participations/{pid}/funding")
async def participation_funding(request: Request, loan_id: int, pid: int, db=Depends(get_db),
                                user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    p = db.get(Participation, pid)
    if not p or p.loan_id != loan.id:
        raise HTTPException(404)
    try:
        amt = money(fdec(f.get("amount")))
        if f.get("direction") == "return":
            amt = -amt
        if p.balance + amt < 0:
            raise ValueError("Cannot return more than the investor's funded balance.")
        if f.get("lender_rate"):
            p.lender_rate = fpct(f.get("lender_rate"))
        eff = fdate(f.get("effective_date"), date.today())
        msg = "Participation updated"
        if amt < 0:
            from ..services.capital import return_capital
            msg = return_capital(db, loan, p, -amt, eff, f.get("pay_by") or "record", user.email,
                                 reference=f.get("reference") or "", notify=f.get("notify") == "1",
                                 memo=f.get("memo") or "")
        elif amt:
            draws.add_funding(db, loan, p.investor_id, amt, eff, user.email, kind="fund", memo=f.get("memo") or "")
        else:
            servicing.rebuild(db, loan)
        db.commit()
        flash(request, msg)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The participation wasn't changed: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=investors")


@router.post("/{loan_id}/participations/{pid}/end")
async def end_participation(request: Request, loan_id: int, pid: int, db=Depends(get_db),
                            user=Depends(current_user)):
    """Take an investor out of the loan without transferring their position to another investor."""
    from ..services.capital import end_participation as end
    loan = _loan(db, loan_id)
    p = db.get(Participation, pid)
    if not p or p.loan_id != loan.id:
        raise HTTPException(404)
    f = await request.form()
    try:
        msg = end(db, loan, p, fdate(f.get("effective_date"), date.today()), f.get("pay_by") or "",
                  user.email, reference=f.get("reference") or "", notify=f.get("notify") == "1",
                  memo=f.get("memo") or "")
        db.commit()
        flash(request, msg)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The participation wasn't ended: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=investors")


@router.post("/{loan_id}/participations/{pid}/delete")
def del_participation(request: Request, loan_id: int, pid: int, db=Depends(get_db), user=Depends(current_user)):
    from ..models import Distribution
    p = db.get(Participation, pid)
    if p and p.loan_id == loan_id:
        has_dists = db.query(Distribution).filter(
            Distribution.loan_id == loan_id, Distribution.investor_id == p.investor_id
        ).first()
        if has_dists:
            flash(request, "This investor has distribution history, so the participation can't be deleted. "
                           "Use End instead: it takes them out of the loan and keeps their history.", "err")
            return redirect(f"/loans/{loan_id}?tab=investors")
        loan = p.loan
        db.delete(p)
        db.flush()
        db.refresh(loan)
        if not loan.frozen:
            servicing.rebuild(db, loan)
        audit(db, user.email, "participation.delete", "loan", loan_id, pid)
        db.commit()
    return redirect(f"/loans/{loan_id}?tab=investors")


# --- statements & documents
@router.post("/{loan_id}/statements")
async def make_statement(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        st = documents.generate_statement(db, loan, fdate(f.get("statement_date"), date.today()))
        msg = "Statement generated"
        if f.get("email") == "1":
            ok, err = documents.email_statement(db, st)
            msg += " and emailed" if ok else f" (email failed: {err})"
        audit(db, user.email, "statement.generate", "loan", loan.id, st.statement_date)
        db.commit()
        flash(request, msg)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The statement wasn't created: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=statements")


@router.get("/{loan_id}/statement-preview.pdf")
def statement_preview(loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    from ..templating import render_pdf
    loan = _loan(db, loan_id)
    pdf = render_pdf("pdf/statement.html", **documents.statement_context(db, loan, date.today()))
    return Response(pdf, media_type="application/pdf")


@router.get("/statements/{sid}.pdf")
def statement_pdf(sid: int, db=Depends(get_db), user=Depends(current_user)):
    st = db.get(Statement, sid)
    if not st or not st.pdf_path:
        raise HTTPException(404)
    p = Path(st.pdf_path).resolve()
    if not p.exists() or config.company_storage().resolve() not in p.parents:
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{p.name}"'})


@router.post("/statements/{sid}/email")
def statement_email(request: Request, sid: int, db=Depends(get_db), user=Depends(current_user)):
    st = db.get(Statement, sid)
    if not st:
        raise HTTPException(404)
    ok, err = documents.email_statement(db, st)
    db.commit()
    flash(request, "Statement emailed" if ok else f"Email failed: {err}", "ok" if ok else "err")
    return redirect(f"/loans/{st.loan_id}?tab=statements")


@router.get("/{loan_id}/interest-{year}.pdf")
def interest_pdf(loan_id: int, year: int, db=Depends(get_db), user=Depends(confirm_identity)):
    loan = _loan(db, loan_id)
    return Response(documents.interest_statement_pdf(db, loan, year), media_type="application/pdf")


# --- draws
@router.post("/{loan_id}/budget")
async def add_budget(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        draws.add_budget_line(db, loan, f.get("category") or "General", f.get("description") or "", fdec(f.get("amount")))
        audit(db, user.email, "budget.add", "loan", loan.id, f.get("category"))
        db.commit()
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The budget line wasn't added: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=draws")


@router.post("/{loan_id}/budget/{line_id}/delete")
def del_budget(request: Request, loan_id: int, line_id: int, db=Depends(get_db), user=Depends(current_user)):
    from ..models import BudgetLine
    line = db.get(BudgetLine, line_id)
    if line and line.loan_id == loan_id:
        if line.allocations:
            flash(request, "This line has draws against it and cannot be deleted.", "err")
        else:
            db.delete(line)
            db.commit()
    return redirect(f"/loans/{loan_id}?tab=draws")


@router.post("/{loan_id}/draws")
async def request_draw(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        allocs = {int(k[5:]): fdec(v) for k, v in f.items() if k.startswith("line_") and v}
        pct = fpct(f.get("pct_complete")) if f.get("pct_complete") else None
        req = draws.create_request(db, loan, allocs, fdate(f.get("requested_date"), date.today()), f.get("notes") or "",
                                   user.email, inspection_date=fdate(f.get("inspection_date")),
                                   inspector=f.get("inspector") or "", pct_complete=pct, fee=fdec(f.get("fee")))
        db.commit()
        flash(request, f"Draw #{req.number} for ${req.amount:,.2f} requested.")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The draw request wasn't created: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=draws")


@router.post("/{loan_id}/draws/{rid}/decide")
async def decide_draw(request: Request, loan_id: int, rid: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    req = db.get(DrawRequest, rid)
    f = await request.form()
    action = f.get("action")
    try:
        if not req or req.loan_id != loan.id:
            raise ValueError("Draw not found.")
        if action == "approve" and req.status == "requested":
            req.status, req.decided_by = "approved", user.email
        elif action == "reject" and req.status in ("requested", "approved"):
            req.status, req.decided_by = "rejected", user.email
        elif action == "fund" and req.status in ("requested", "approved"):
            draws.fund(db, loan, req.amount, fdate(f.get("effective_date"), date.today()), user.email,
                       funding=f.get("funding") or "prorata", investor_id=fint(f.get("investor_id")) or None,
                       fee=req.fee, request=req)
        else:
            raise ValueError(f"Cannot {action} a {req.status} draw.")
        audit(db, user.email, f"draw.{action}", "loan", loan.id, f"#{req.number}")
        db.commit()
        flash(request, f"Draw #{req.number} {dict(approve='approved', reject='rejected', fund='funded')[action]}")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The draw wasn't updated: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=draws")


@router.post("/{loan_id}/draws/direct")
async def direct_draw(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    try:
        draws.fund(db, loan, fdec(f.get("amount")), fdate(f.get("effective_date"), date.today()), user.email,
                   funding=f.get("funding") or "prorata", investor_id=fint(f.get("investor_id")) or None,
                   memo=f.get("memo") or "", fee=fdec(f.get("fee")))
        db.commit()
        flash(request, "Draw funded.")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The draw wasn't funded: {e}", "err")
    return redirect(f"/loans/{loan_id}?tab=draws")


# --- properties & insurance
@router.post("/{loan_id}/properties")
async def add_property(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    db.add(Property(loan_id=loan.id, description=f.get("description") or "", street=f.get("street") or "",
                    city=f.get("city") or "", state=norm_state(f.get("state") or ""), zip=f.get("zip") or "",
                    county=f.get("county") or "", apn=f.get("apn") or "", property_type=f.get("property_type") or "",
                    occupancy=f.get("occupancy") or "", value=fdec(f.get("value")),
                    appraisal_date=fdate(f.get("appraisal_date")), primary=not loan.properties))
    audit(db, user.email, "property.add", "loan", loan.id, f.get("street"))
    db.commit()
    return redirect(f"/loans/{loan_id}?tab=collateral")


@router.post("/{loan_id}/properties/{pid}/delete")
def del_property(loan_id: int, pid: int, db=Depends(get_db), user=Depends(current_user)):
    p = db.get(Property, pid)
    if p and p.loan_id == loan_id:
        db.query(InsurancePolicy).filter(InsurancePolicy.property_id == p.id).update({"property_id": None})
        db.delete(p)
        audit(db, user.email, "property.delete", "loan", loan_id, pid)
        db.commit()
    return redirect(f"/loans/{loan_id}?tab=collateral")


@router.post("/{loan_id}/insurance")
async def add_policy(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    pid = fint(f.get("policy_id"))
    if pid:
        pol = db.get(InsurancePolicy, pid)
        if not pol or pol.loan_id != loan.id:
            raise HTTPException(404)
    else:
        pol = InsurancePolicy(loan_id=loan.id)
    for k in ("kind", "carrier", "policy_number", "insured_name", "agent_name", "agent_phone", "agent_email"):
        setattr(pol, k, (f.get(k) or "").strip())
    prop_id = fint(f.get("property_id")) or None
    if prop_id is not None:
        prop = db.get(Property, prop_id)
        if not prop or prop.loan_id != loan.id:
            raise HTTPException(400, "Property does not belong to this loan.")
    try:
        coverage = money(fdec(f.get("coverage")))
        if coverage < 0:
            raise ValueError("Coverage cannot be negative.")
        exp = fdate(f.get("expiration"))
    except Exception as e:  # noqa: BLE001
        flash(request, f"Policy not saved: {e}", "err")
        return redirect(f"/loans/{loan_id}?tab=collateral")
    pol.coverage = coverage
    pol.expiration = exp
    pol.property_id = prop_id
    pol.active = True
    if not pid:
        db.add(pol)
    audit(db, user.email, "insurance.save", "loan", loan.id, pol.policy_number)
    db.commit()
    flash(request, "Policy saved.")
    return redirect(f"/loans/{loan_id}?tab=collateral")


@router.post("/{loan_id}/insurance/{pid}/toggle")
def toggle_policy(loan_id: int, pid: int, db=Depends(get_db), user=Depends(current_user)):
    p = db.get(InsurancePolicy, pid)
    if p and p.loan_id == loan_id:
        p.active = not p.active
        db.commit()
    return redirect(f"/loans/{loan_id}?tab=collateral")


# --- notes & documents (allowed on archived loans too)
@router.post("/{loan_id}/notes")
async def add_note(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    if (f.get("text") or "").strip():
        db.add(LoanNote(loan_id=loan.id, author=user.email, text=f["text"].strip()))
        db.commit()
    return redirect(f"/loans/{loan.id}?tab=notes")


@router.post("/{loan_id}/documents")
async def upload_docs(request: Request, loan_id: int, db=Depends(get_db), user=Depends(current_user)):
    loan = _loan(db, loan_id)
    f = await request.form()
    files = [u for u in f.getlist("files") + f.getlist("file") if getattr(u, "filename", "")]
    back = f"/loans/{loan.id}?tab=documents"
    if not files:
        flash(request, "Choose one or more files to upload.", "err")
        return redirect(back)
    if len(files) > loan_docs.MAX_FILES:
        flash(request, f"Upload up to {loan_docs.MAX_FILES} files at a time.", "err")
        return redirect(back)
    chosen = f.get("category") or "auto"
    auto = chosen not in loan_docs.LABELS
    when = fdate(f.get("doc_date"), date.today())
    typed = (f.get("description") or "").strip()[:300]
    share_b, share_i = f.get("share_borrower") == "1", f.get("share_investors") == "1"
    saved, too_big, cats, new_docs = [], [], set(), []
    for up in files:
        name = loan_docs.safe_name(up.filename)
        dest = loan_docs.new_path(loan.id, name)
        written = 0
        with open(dest, "wb") as out:
            while chunk := await up.read(1 << 20):
                written += len(chunk)
                if written > loan_docs.MAX_BYTES:
                    break
                out.write(chunk)
        if written > loan_docs.MAX_BYTES:
            dest.unlink(missing_ok=True)
            too_big.append(name)
            continue
        desc = typed if typed and len(files) == 1 else (f"{typed} — {loan_docs.describe(name)}" if typed
                                                       else loan_docs.describe(name))
        category = loan_docs.guess(name) if auto else chosen
        doc = Document(loan_id=loan.id, description=desc[:300], file_name=name, path=str(dest), doc_date=when,
                       category=category, size=written, uploaded_by=user.email)
        loan_docs.set_sharing(doc, share_b, share_i)
        db.add(doc)
        new_docs.append(doc)
        audit(db, user.email, "document.upload", "loan", loan.id,
              f"{name} ({loan_docs.label(category)}; {loan_docs.sharing_text(doc)})")
        saved.append(name)
        cats.add(category)
    note = ""
    if new_docs and (share_b or share_i) and f.get("notify") == "1":
        res = loan_docs.notify(db, loan, new_docs, share_b, share_i)
        audit(db, user.email, "document.notify", "loan", loan.id, loan_docs.notify_text(res) or "nobody to email")
        note = loan_docs.notify_text(res)
    db.commit()
    if saved:
        where = f" to {loan_docs.label(next(iter(cats)))}" if len(cats) == 1 and cats != {"other"} else ""
        shared = " and ".join(w for w, on in (("the borrower", share_b), ("investors", share_i)) if on)
        flash(request, f"Uploaded {len(saved)} file{'s' if len(saved) != 1 else ''}{where}"
                       + (f", shared with {shared}" if shared else "") + (f" — {note}" if note else ""))
    if too_big:
        flash(request, f"{len(too_big)} file{'s were' if len(too_big) != 1 else ' was'} skipped because "
                       f"{'they are' if len(too_big) != 1 else 'it is'} over {loan_docs.MAX_BYTES // 1024 // 1024} MB.",
              "err", details=too_big)
    return redirect(back)


def _doc(db, doc_id: int) -> Document:
    d = db.get(Document, doc_id)
    if not d or not d.loan_id:
        raise HTTPException(404)
    return d


@router.get("/documents/{doc_id}")
def get_doc(doc_id: int, view: int = 0, db=Depends(get_db), user=Depends(current_user)):
    return loan_docs.serve(_doc(db, doc_id), bool(view))


@router.post("/documents/{doc_id}/edit")
async def edit_doc(request: Request, doc_id: int, db=Depends(get_db), user=Depends(current_user)):
    d = _doc(db, doc_id)
    f = await request.form()
    if (f.get("description") or "").strip():
        d.description = f["description"].strip()[:300]
    if f.get("category") in loan_docs.LABELS:
        d.category = f["category"]
    d.doc_date = fdate(f.get("doc_date"), d.doc_date or date.today())
    was_b, was_i = bool(d.share_borrower), bool(d.share_investors)
    note = ""
    if loan_docs.set_sharing(d, f.get("share_borrower") == "1", f.get("share_investors") == "1"):
        audit(db, user.email, "document.share", "loan", d.loan_id, f"{d.file_name}: {loan_docs.sharing_text(d)}")
        new_b, new_i = d.share_borrower and not was_b, d.share_investors and not was_i
        if (new_b or new_i) and f.get("notify") == "1":
            res = loan_docs.notify(db, db.get(Loan, d.loan_id), [d], new_b, new_i)
            audit(db, user.email, "document.notify", "loan", d.loan_id, loan_docs.notify_text(res) or "nobody to email")
            note = loan_docs.notify_text(res)
    audit(db, user.email, "document.edit", "loan", d.loan_id, f"{d.file_name}: {d.description} "
                                                              f"({loan_docs.label(d.category)})")
    db.commit()
    flash(request, "Document updated" + (f" — {note}" if note else ""))
    return redirect(f"/loans/{d.loan_id}?tab=documents")


@router.post("/documents/{doc_id}/delete")
def delete_doc(request: Request, doc_id: int, db=Depends(get_db), user=Depends(current_user)):
    d = _doc(db, doc_id)
    loan_id, name = d.loan_id, d.file_name
    if d.path:
        p = Path(d.path)
        if config.company_storage().resolve() in p.resolve().parents:
            p.unlink(missing_ok=True)
    db.delete(d)
    audit(db, user.email, "document.delete", "loan", loan_id, name)
    db.commit()
    flash(request, f"Deleted {name}")
    return redirect(f"/loans/{loan_id}?tab=documents")
