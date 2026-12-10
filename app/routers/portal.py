"""Borrower self-service portal."""
from datetime import date, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func

from .. import config
from ..db import get_db, money
from ..deps import fdate, fdec, flash, portal_borrower, redirect, render
from ..models import ServiceRequest, AchAuthorization, AchEntry, Borrower, Loan, Statement, Transaction
from ..security import check_password, encrypt, hash_password
from ..services import bank, nacha, servicing
from ..services import requests as rq
from ..services import notifications as nt
from ..services.common import audit, get_settings

router = APIRouter(prefix="/portal")


def _enabled(db):
    if get_settings(db).get("portal_enabled") != "1":
        raise HTTPException(404)


def _own_loan(db, b: Borrower, loan_id: int) -> Loan:
    loan = db.get(Loan, loan_id)
    if not loan or loan.borrower_id != b.id:
        raise HTTPException(404)
    return loan


@router.get("/login")
def login_page(request: Request, db=Depends(get_db)):
    _enabled(db)
    return render(request, "portal/login.html", s=get_settings(db), error="")


@router.post("/login")
async def login(request: Request, db=Depends(get_db)):
    _enabled(db)
    f = await request.form()
    email = (f.get("email") or "").strip().lower()
    b = db.query(Borrower).filter(func.lower(Borrower.email) == email).first() if email else None
    if not b or not check_password(f.get("password") or "", b.portal_password_hash):
        audit(db, f"portal:{email}", "portal.login_failed")
        db.commit()
        return render(request, "portal/login.html", s=get_settings(db), error="Invalid email or password")
    comp = request.session.get("portal_company")
    request.session.clear()
    request.session["portal_company"] = comp
    request.session["borrower_id"] = b.id
    audit(db, f"portal:{b.email}", "portal.login", "borrower", b.id)
    db.commit()
    return redirect("/portal")


@router.get("/logout")
def logout(request: Request):
    comp = request.session.get("portal_company")
    request.session.clear()
    return redirect(f"/portal/login?c={comp}" if comp else "/portal/login")


@router.get("/invite/{tok}")
def invite(request: Request, tok: str, db=Depends(get_db)):
    _enabled(db)
    b = db.query(Borrower).filter(Borrower.portal_invite_token == tok).first() if len(tok) > 20 else None
    if not b:
        raise HTTPException(404)
    return render(request, "portal/invite.html", s=get_settings(db), b=b, tok=tok, error="")


@router.post("/invite/{tok}")
async def accept_invite(request: Request, tok: str, db=Depends(get_db)):
    _enabled(db)
    b = db.query(Borrower).filter(Borrower.portal_invite_token == tok).first() if len(tok) > 20 else None
    if not b:
        raise HTTPException(404)
    f = await request.form()
    pw = f.get("password") or ""
    if len(pw) < 10 or pw != f.get("confirm"):
        return render(request, "portal/invite.html", s=get_settings(db), b=b, tok=tok,
                      error="Passwords must match and be at least 10 characters")
    b.portal_password_hash = hash_password(pw)
    b.portal_invite_token = ""
    audit(db, f"portal:{b.email}", "portal.password_set", "borrower", b.id)
    db.commit()
    comp = request.session.get("portal_company")
    request.session.clear()
    request.session["portal_company"] = comp
    request.session["borrower_id"] = b.id
    return redirect("/portal")


@router.get("")
def home(request: Request, db=Depends(get_db), b=Depends(portal_borrower)):
    today = date.today()
    loans = []
    for loan in b.loans:
        if loan.status not in ("active", "paid_off"):
            continue
        due = servicing.statement_due_date(loan, today) if loan.status == "active" else None
        ad = servicing.amount_due(loan, due) if due else None
        txns = (db.query(Transaction).filter(Transaction.loan_id == loan.id, Transaction.type == "payment")
                .order_by(Transaction.effective_date.desc()).limit(24).all())
        stmts = (db.query(Statement).filter(Statement.loan_id == loan.id)
                 .order_by(Statement.statement_date.desc()).limit(24).all())
        auths = [a for a in loan.ach_authorizations if a.active]
        pending = (db.query(AchEntry).filter(AchEntry.loan_id == loan.id, AchEntry.status.in_(["queued", "pending"]))
                   .all())
        loans.append({"loan": loan, "ad": ad, "due": due, "txns": txns, "stmts": stmts, "auths": auths,
                      "pending": pending, "payoff": servicing.payoff_quote(loan, today) if loan.status == "active" else None})
    notices = nt.portal_notices(db, borrower_id=b.id)
    accounts = [a for loan in b.loans for a in loan.ach_authorizations if a.active and loan.status == "active"]
    return render(request, "portal/home.html", s=get_settings(db), b=b, loans=loans, today=today, notices=notices,
                  accounts=sorted(accounts, key=lambda a: (a.account_last4, a.loan.loan_number)),
                  active_loans=[x["loan"] for x in loans if x["loan"].status == "active" and not x["loan"].frozen],
                  payoff_reasons=rq.PAYOFF_REASONS, default_payoff=today + timedelta(days=14),
                  requests=db.query(ServiceRequest).filter(ServiceRequest.borrower_id == b.id)
                  .order_by(ServiceRequest.created_at.desc()).limit(20).all())


@router.get("/statements/{sid}.pdf")
def statement(sid: int, db=Depends(get_db), b=Depends(portal_borrower)):
    st = db.get(Statement, sid)
    if not st or st.loan.borrower_id != b.id or not st.pdf_path:
        raise HTTPException(404)
    p = Path(st.pdf_path).resolve()
    if not p.exists() or config.company_storage().resolve() not in p.parents:
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="application/pdf")


@router.post("/loans/{loan_id}/pay")
async def pay(request: Request, loan_id: int, db=Depends(get_db), b=Depends(portal_borrower)):
    s = get_settings(db)
    if s.get("portal_ach_enabled") != "1":
        raise HTTPException(404)
    loan = _own_loan(db, b, loan_id)
    f = await request.form()
    try:
        if loan.status != "active" or loan.frozen:
            raise ValueError("This loan is not accepting online payments")
        amt = money(fdec(f.get("amount")))
        if amt <= 0 or amt > 1_000_000:
            raise ValueError("Enter a valid amount")
        req_date = fdate(f.get("date"), date.today())
        if req_date < date.today() or req_date > date.today() + timedelta(days=60):
            raise ValueError("Choose a date between today and 60 days out")
        if f.get("agree") != "1":
            raise ValueError("You must authorize the debit")
        auth_id = int(f.get("auth_id") or 0)
        if auth_id:
            a = db.get(AchAuthorization, auth_id)
            if not a or a.loan_id != loan.id or not a.active:
                raise ValueError("Bank account not found")
        else:
            routing, acct = bank.clean(f.get("routing"), f.get("account"), f.get("account2"))
            atype = f.get("account_type") or "checking"
            if atype not in ("checking", "savings"):
                atype = "checking"
            a = AchAuthorization(loan_id=loan.id, account_name=(f.get("account_name") or b.name)[:100], routing=routing,
                                 account_enc=encrypt(acct), account_last4=acct[-4:],
                                 account_type=atype, recurring=False, sec_code="WEB",
                                 authorized_via=f"portal {request.client.host if request.client else ''}")
            db.add(a)
            db.flush()
        e = AchEntry(kind="debit", loan_id=loan.id, authorization_id=a.id, name=a.account_name, routing=a.routing,
                     account_enc=a.account_enc, account_last4=a.account_last4, account_type=a.account_type,
                     sec_code="WEB", amount=amt, requested_date=req_date, source="portal")
        db.add(e)
        audit(db, f"portal:{b.email}", "portal.payment_request", "loan", loan.id, f"{amt} on {req_date}")
        db.commit()
        flash(request, f"Payment of ${amt:,.2f} scheduled from account ending {a.account_last4} for {req_date:%m/%d/%Y}.")
    except Exception as ex:  # noqa: BLE001
        db.rollback()
        flash(request, str(ex), "err")
    return redirect("/portal")


@router.post("/password")
async def change_password(request: Request, db=Depends(get_db), b=Depends(portal_borrower)):
    f = await request.form()
    if not check_password(f.get("current") or "", b.portal_password_hash):
        flash(request, "Current password is incorrect", "err")
    elif len(f.get("new") or "") < 10:
        flash(request, "New password must be at least 10 characters", "err")
    else:
        b.portal_password_hash = hash_password(f["new"])
        db.commit()
        flash(request, "Password changed")
    return redirect("/portal")


@router.get("/notices/{rid}/attachment")
def notice_attachment(rid: int, db=Depends(get_db), b=Depends(portal_borrower)):
    from ..models import NotificationRecipient
    r = db.get(NotificationRecipient, rid)
    if not r or r.borrower_id != b.id or not r.notification.show_in_portal or not r.notification.attachment_path:
        raise HTTPException(404)
    p = Path(r.notification.attachment_path)
    if not p.exists():
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{p.name.split("_", 1)[-1]}"'})


@router.post("/bank")
async def add_bank(request: Request, db=Depends(get_db), b=Depends(portal_borrower)):
    s = get_settings(db)
    if s.get("portal_bank_accounts") != "1":
        raise HTTPException(404)
    f = await request.form()
    try:
        routing, acct = bank.clean(f.get("routing"), f.get("account"), f.get("account2"))
        loans = [_own_loan(db, b, int(k[5:])) for k in f.keys() if k.startswith("loan_")]
        loans = [l for l in loans if l.status == "active" and not l.frozen]
        autopay = f.get("autopay") == "1" and s.get("portal_autopay") == "1"
        if f.get("agree") != "1":
            raise ValueError("Please check the authorization box")
        bank.add_borrower_account(db, b, loans, name=f.get("account_name") or b.name, routing=routing, account=acct,
                                  account_type=f.get("account_type") or "checking", autopay=autopay,
                                  draft_day=int(f.get("draft_day") or 1),
                                  ip=request.client.host if request.client else "")
        db.commit()
        flash(request, f"Account ending {acct[-4:]} saved" + (" — automatic payments are set up" if autopay else ""))
    except Exception as ex:  # noqa: BLE001
        db.rollback()
        flash(request, str(ex), "err")
    return redirect("/portal#bank")


@router.post("/bank/{aid}/remove")
def remove_bank(request: Request, aid: int, db=Depends(get_db), b=Depends(portal_borrower)):
    a = db.get(AchAuthorization, aid)
    if not a or a.loan.borrower_id != b.id or not a.active:
        raise HTTPException(404)
    pending = db.query(AchEntry).filter(AchEntry.authorization_id == a.id, AchEntry.status == "queued").count()
    bank.remove_borrower_account(db, b, a)
    db.commit()
    flash(request, f"Account ending {a.account_last4} removed from loan {a.loan.loan_number}"
          + (f". {pending} payment(s) already scheduled from it will still be drafted — call us to cancel them."
             if pending else ""))
    return redirect("/portal#bank")


@router.post("/payoff-request")
async def payoff_request(request: Request, db=Depends(get_db), b=Depends(portal_borrower)):
    f = await request.form()
    try:
        loan = _own_loan(db, b, int(f.get("loan_id") or 0))
        good = fdate(f.get("good_through"))
        if not good:
            raise ValueError("Choose the date you expect to pay off")
        rq.create_payoff(db, b, loan, good, f.get("reason") or "", contact_name=(f.get("contact_name") or "").strip(),
                         contact_email=(f.get("contact_email") or "").strip(),
                         contact_phone=(f.get("contact_phone") or "").strip(), notes=(f.get("notes") or "").strip(),
                         ip=request.client.host if request.client else "")
        db.commit()
        flash(request, f"Thanks — your payoff request for loan {loan.loan_number} was sent. We'll email the statement "
                       "to you" + (" and the contact you named" if f.get("contact_email") else "") + ".")
    except Exception as ex:  # noqa: BLE001
        db.rollback()
        flash(request, str(ex), "err")
    return redirect("/portal#requests")


@router.post("/requests/{rid}/cancel")
def cancel_request(request: Request, rid: int, db=Depends(get_db), b=Depends(portal_borrower)):
    r = db.get(ServiceRequest, rid)
    if not r or r.borrower_id != b.id:
        raise HTTPException(404)
    try:
        rq.cancel(db, r, f"portal:{b.email}")
        db.commit()
        flash(request, "Request cancelled")
    except ValueError as e:
        db.rollback()
        flash(request, str(e), "err")
    return redirect("/portal#requests")


@router.get("/requests/{rid}/document")
def request_document(rid: int, db=Depends(get_db), b=Depends(portal_borrower)):
    r = db.get(ServiceRequest, rid)
    p = rq.document(r) if r and r.borrower_id == b.id else None
    if not p:
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{p.name}"'})
