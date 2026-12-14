"""Investor self-service portal: positions, distributions, statements and 1099s."""
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from .. import config
from ..db import get_db
from ..deps import flash, portal_investor, redirect, render
from ..models import ServiceRequest, Distribution, InvestorStatement
from ..security import check_password, hash_password
from ..services import investor_statements as ist
from ..services import bank, loan_docs, servicing
from ..services import portal_auth as pa
from .portal_signin import add_signin_routes
from ..services import schedule as sched
from ..services import requests as rq
from ..services import notifications as nt
from ..services.common import audit, get_settings
from ..services.investors import investor_rate
from ..services.tax import investor_1099_rows

router = APIRouter(prefix="/investor")
ZERO = Decimal("0.00")
CTX = {"portal_title": "Investor portal", "logout_url": "/investor/logout"}
add_signin_routes(router, pa.INVESTOR, CTX)


def _enabled(db):
    if get_settings(db).get("investor_portal_enabled") != "1":
        raise HTTPException(404)


@router.get("")
def home(request: Request, db=Depends(get_db), inv=Depends(portal_investor)):
    _enabled(db)
    today = date.today()
    positions = []
    for p in inv.participations:
        loan = p.loan
        if loan.status != "active" or not p.active or (p.pct is None and p.balance <= 0):
            continue
        if not loan.frozen:
            servicing.rebuild(db, loan)
        dq = servicing.days_delinquent(loan, today)
        positions.append({"loan": loan, "locked_until": p.locked_until if p.is_locked(today) else None,
                          "balance": p.balance if p.pct is None else p.pct * loan.principal_balance,
                          "rate": investor_rate(loan, p), "dq": dq,
                          "share": (p.balance / loan.principal_balance) if p.pct is None and loan.principal_balance
                          else p.pct})
    db.rollback()  # rebuilds above are for display only
    ystart = date(today.year, 1, 1)
    q = db.query(Distribution).filter(Distribution.investor_id == inv.id)
    ytd_net = sum((d.net for d in q.filter(Distribution.effective_date >= ystart)), ZERO)
    paid_ytd = sum((d.net for d in q.filter(Distribution.paid.is_(True), Distribution.paid_date >= ystart)), ZERO)
    owed = sum((d.net for d in q.filter(Distribution.paid.is_(False))), ZERO)
    recent = q.order_by(Distribution.effective_date.desc(), Distribution.id.desc()).limit(36).all()
    stmts = (db.query(InvestorStatement).filter(InvestorStatement.investor_id == inv.id)
             .order_by(InvestorStatement.period_end.desc()).limit(36).all())
    years = [y for y in range(today.year - 1, today.year - 8, -1)
             if any(r["investor"].id == inv.id for r in investor_1099_rows(db, y))]
    positions.sort(key=lambda x: x["balance"], reverse=True)
    funded = sum((x["balance"] for x in positions), ZERO)
    blended_rate = (sum((x["balance"] * x["rate"] for x in positions), ZERO) / funded) if funded else ZERO
    for idx, x in enumerate(positions):
        x["alloc_pct"] = round(float(x["balance"] / funded * 100), 1) if funded else 0.0
        x["color_idx"] = (idx % 6) + 1
    return render(request, "investor_portal/home.html", s=get_settings(db), b=inv, inv=inv, positions=positions,
                  funded=funded, blended_rate=blended_rate, ytd_net=ytd_net, paid_ytd=paid_ytd, owed=owed,
                  recent=recent, stmts=stmts, years=years, today=today,
                  notices=nt.portal_notices(db, investor_id=inv.id),
                  docs=loan_docs.investor_docs(db, inv), doc_label=loan_docs.label, doc_inline=loan_docs.inline_type,
                  bank_mode=get_settings(db).get("investor_bank_changes") or "review",
                  freq_label=sched.FREQUENCIES[sched.investor_frequency(inv, get_settings(db))],
                  next_date=sched.next_payable(sched.investor_frequency(inv, get_settings(db)), today),
                  return_positions=rq.positions(inv, include_locked=False), locked_positions=rq.locked_positions(inv),
                  requests=db.query(ServiceRequest).filter(ServiceRequest.investor_id == inv.id)
                  .order_by(ServiceRequest.created_at.desc()).limit(20).all(), **CTX)


@router.get("/documents/{doc_id}")
def document(doc_id: int, view: int = 0, db=Depends(get_db), inv=Depends(portal_investor)):
    from ..models import Document, Participation
    _enabled(db)
    d = db.get(Document, doc_id)
    if not d or not d.share_investors or not d.loan_id or not db.query(Participation).filter(
            Participation.loan_id == d.loan_id, Participation.investor_id == inv.id).first():
        raise HTTPException(404)
    audit(db, f"investor:{inv.email or inv.id}", "portal.document", "loan", d.loan_id, d.file_name)
    db.commit()
    return loan_docs.serve(d, bool(view))


@router.get("/statements/{sid}.pdf")
def statement(sid: int, db=Depends(get_db), inv=Depends(portal_investor)):
    st = db.get(InvestorStatement, sid)
    if not st or st.investor_id != inv.id or not st.pdf_path:
        raise HTTPException(404)
    p = Path(st.pdf_path).resolve()
    if not p.is_file() or config.company_storage().resolve() not in p.parents:
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="application/pdf")


@router.get("/statement.pdf")
def current_statement(start: str = "", end: str = "", db=Depends(get_db), inv=Depends(portal_investor)):
    from ..deps import fdate
    today = date.today()
    pdf = ist.statement_pdf(db, inv, fdate(start, date(today.year, 1, 1)), fdate(end, today))
    return Response(pdf, media_type="application/pdf")


@router.get("/1099-{year}.pdf")
def tax_form(year: int, db=Depends(get_db), inv=Depends(portal_investor)):
    from ..templating import render_pdf
    row = next((r for r in investor_1099_rows(db, year) if r["investor"].id == inv.id), None)
    if not row:
        raise HTTPException(404)
    return Response(render_pdf("pdf/1099int.html", s=get_settings(db), inv=inv, year=year, amount=row["interest"]),
                    media_type="application/pdf")


@router.post("/password")
async def change_password(request: Request, db=Depends(get_db), inv=Depends(portal_investor)):
    f = await request.form()
    if not check_password(f.get("current") or "", inv.portal_password_hash):
        flash(request, "Current password is incorrect.", "err")
    elif len(f.get("new") or "") < 10:
        flash(request, "New password must be at least 10 characters.", "err")
    else:
        inv.portal_password_hash = hash_password(f["new"])
        request.session["investor_pwv"] = pa._pwv(inv.portal_password_hash)
        db.commit()
        flash(request, "Password changed.")
    return redirect("/investor")


@router.get("/notices/{rid}/attachment")
def notice_attachment(rid: int, db=Depends(get_db), inv=Depends(portal_investor)):
    from ..models import NotificationRecipient
    r = db.get(NotificationRecipient, rid)
    if not r or r.investor_id != inv.id or not r.notification.show_in_portal or not r.notification.attachment_path:
        raise HTTPException(404)
    p = Path(r.notification.attachment_path).resolve()
    allowed = (config.company_storage() / "notifications").resolve()
    if not p.is_file() or allowed not in p.parents:
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{p.name.split("_", 1)[-1]}"'})


@router.post("/bank")
async def change_bank(request: Request, db=Depends(get_db), inv=Depends(portal_investor)):
    _enabled(db)
    f = await request.form()
    try:
        if not check_password(f.get("password") or "", inv.portal_password_hash):
            raise ValueError("Your portal password is incorrect.")
        routing, acct = bank.clean(f.get("routing"), f.get("account"), f.get("account2"))
        if f.get("agree") != "1":
            raise ValueError("Please check the authorization box.")
        status = bank.investor_portal_change(db, inv, routing, acct, f.get("account_type") or "checking",
                                             pa.client_ip(request))
        db.commit()
        flash(request, "Your new deposit account is saved." if status == "applied" else
              "Thanks — we'll confirm the new account with you before sending any payment to it."
              + (" Until then, deposits continue to your current account." if inv.account_last4 else ""))
    except Exception as ex:  # noqa: BLE001
        db.rollback()
        flash(request, str(ex), "err")
    return redirect("/investor#bank")


@router.post("/bank/cancel")
def cancel_bank(request: Request, db=Depends(get_db), inv=Depends(portal_investor)):
    bank.reject_pending(db, inv, f"investor portal:{inv.email}")
    db.commit()
    flash(request, "Bank change request canceled.")
    return redirect("/investor#bank")


@router.post("/return-request")
async def return_request(request: Request, db=Depends(get_db), inv=Depends(portal_investor)):
    _enabled(db)
    f = await request.form()
    try:
        from ..deps import fdate, fdec
        from ..models import Loan
        loan = db.get(Loan, int(f.get("loan_id"))) if f.get("loan_id") else None
        amount = None if f.get("full") == "1" else fdec(f.get("amount"))
        rq.create_capital_return(db, inv, loan, amount, f.get("method") or "ach", fdate(f.get("requested_date"), None),
                                 notes=(f.get("notes") or "").strip(), ip=pa.client_ip(request))
        db.commit()
        flash(request, "Thanks — your request was sent. We'll review it and email you when the funds are sent.")
    except Exception as ex:  # noqa: BLE001
        db.rollback()
        flash(request, str(ex), "err")
    return redirect("/investor#requests")


@router.post("/requests/{rid}/cancel")
def cancel_request(request: Request, rid: int, db=Depends(get_db), inv=Depends(portal_investor)):
    r = db.get(ServiceRequest, rid)
    if not r or r.investor_id != inv.id:
        raise HTTPException(404)
    try:
        rq.cancel(db, r, f"investor portal:{inv.email}")
        db.commit()
        flash(request, "Request canceled.")
    except ValueError as e:
        db.rollback()
        flash(request, str(e), "err")
    return redirect("/investor#requests")
