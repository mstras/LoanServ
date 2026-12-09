from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from ..db import get_db
from ..deps import current_user, fdate, flash, redirect, render
from ..models import Distribution, Investor
from ..security import encrypt
from ..services import ach, documents, nacha
from ..services.common import audit, get_settings, send_email

router = APIRouter(prefix="/investors")
ZERO = Decimal("0.00")


@router.get("")
def investor_list(request: Request, db=Depends(get_db), user=Depends(current_user)):
    from sqlalchemy import func
    from ..models import Loan, Participation
    invs = db.query(Investor).order_by(Investor.name).all()
    owed = dict(db.query(Distribution.investor_id, func.sum(Distribution.net))
                .filter(Distribution.paid.is_(False)).group_by(Distribution.investor_id).all())
    pos = {}
    for inv_id, bal, status in (db.query(Participation.investor_id, Participation.balance, Loan.status)
                                .join(Loan, Loan.id == Participation.loan_id)):
        if status == "active" and bal:
            n, total = pos.get(inv_id, (0, ZERO))
            pos[inv_id] = (n + 1, total + bal)
    rows = [{"i": i, "owed": owed.get(i.id) or ZERO, "share": pos.get(i.id, (0, ZERO))[1],
             "loans": pos.get(i.id, (0, ZERO))[0]} for i in invs]
    return render(request, "investors/list.html", rows=rows)


@router.get("/new")
def new_investor(request: Request, user=Depends(current_user)):
    return render(request, "investors/detail.html", i=None, dists=[], owed=ZERO)


@router.get("/{iid}")
def investor_detail(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    i = db.get(Investor, iid)
    if not i:
        raise HTTPException(404)
    dists = (db.query(Distribution).filter(Distribution.investor_id == iid)
             .order_by(Distribution.effective_date.desc(), Distribution.id.desc()).limit(300).all())
    owed = sum((d.net for d in db.query(Distribution).filter(Distribution.investor_id == iid,
                                                             Distribution.paid.is_(False))), ZERO)
    from ..services.investors import investor_rate
    positions = [(p, investor_rate(p.loan, p)) for p in i.participations if p.balance or p.pct is not None]
    positions.sort(key=lambda x: (x[0].loan.status != "active", -x[0].balance))
    return render(request, "investors/detail.html", i=i, dists=dists, owed=owed, today=date.today(),
                  positions=positions)


@router.post("/save")
async def save_investor(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    iid = int(f.get("id") or 0)
    i = db.get(Investor, iid) if iid else Investor()
    for k in ("name", "email", "phone", "address1", "city", "state", "zip", "notes"):
        setattr(i, k, (f.get(k) or "").strip())
    i.send_1099 = f.get("send_1099") == "1"
    tin = (f.get("tin") or "").replace("-", "").strip()
    if tin:
        i.tin_enc = encrypt(tin)
        i.tin_last4 = tin[-4:]
    i.account_type = f.get("account_type") or "checking"
    routing = (f.get("routing") or "").strip()
    acct = (f.get("account") or "").strip()
    if routing:
        if not nacha.valid_routing(routing):
            flash(request, "Routing number failed the ABA checksum — bank info not saved", "err")
        else:
            i.routing = routing
    if acct:
        i.account_enc = encrypt(acct)
        i.account_last4 = acct[-4:]
    if not iid:
        db.add(i)
    db.flush()
    audit(db, user.email, "investor.save", "investor", i.id, i.name)
    db.commit()
    return redirect(f"/investors/{i.id}")


@router.post("/{iid}/paid")
async def mark_paid(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    ach.mark_distributions_paid(db, iid, fdate(f.get("paid_date"), date.today()), user.email)
    db.commit()
    flash(request, "Outstanding distributions marked paid")
    return redirect(f"/investors/{iid}")


@router.get("/{iid}/statement.pdf")
def investor_statement(iid: int, start: str = "", end: str = "", db=Depends(get_db), user=Depends(current_user)):
    i = db.get(Investor, iid)
    today = date.today()
    s = fdate(start, today.replace(day=1))
    e = fdate(end, today)
    return Response(documents.investor_statement_pdf(db, i, s, e), media_type="application/pdf")


@router.post("/{iid}/statement/email")
async def email_investor_statement(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    i = db.get(Investor, iid)
    today = date.today()
    s, e = fdate(f.get("start"), today.replace(day=1)), fdate(f.get("end"), today)
    pdf = documents.investor_statement_pdf(db, i, s, e)
    st = get_settings(db)
    ok, err = send_email(db, i.email, f"{st['company_name']} investor statement {s:%m/%d/%Y}–{e:%m/%d/%Y}",
                         f"Hello {i.name},\n\nAttached is your investor statement.\n\n{st['company_name']}",
                         "investor_statement", attachments=[(f"investor_statement_{e}.pdf", pdf, "application/pdf")])
    db.commit()
    flash(request, "Statement emailed" if ok else f"Email failed: {err}", "ok" if ok else "err")
    return redirect(f"/investors/{iid}")


@router.get("/{iid}/1099-{year}.pdf")
def investor_1099_pdf(iid: int, year: int, db=Depends(get_db), user=Depends(current_user)):
    from ..services.tax import investor_1099_rows
    from ..templating import render_pdf
    i = db.get(Investor, iid)
    row = next((r for r in investor_1099_rows(db, year) if r["investor"].id == iid), None)
    amount = row["interest"] if row else ZERO
    pdf = render_pdf("pdf/1099int.html", s=get_settings(db), inv=i, year=year, amount=amount)
    return Response(pdf, media_type="application/pdf")
