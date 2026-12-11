from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from ..db import get_db
from ..deps import current_user, fdate, fdec, flash, redirect, render
from ..models import ServiceRequest
from ..services import requests as rq
from ..services import servicing

router = APIRouter(prefix="/requests")


def _get(db, rid) -> ServiceRequest:
    r = db.get(ServiceRequest, rid)
    if not r:
        raise HTTPException(404)
    return r


@router.get("")
def index(request: Request, show: str = "open", db=Depends(get_db), user=Depends(current_user)):
    q = db.query(ServiceRequest)
    if show == "open":
        q = q.filter(ServiceRequest.status.in_(("new", "in_progress")))
    items = q.order_by(ServiceRequest.created_at.desc()).limit(300).all()
    return render(request, "requests/index.html", items=items, show=show, kinds=rq.KINDS, statuses=rq.STATUSES)


@router.get("/{rid}")
def detail(request: Request, rid: int, on: str = "", db=Depends(get_db), user=Depends(current_user)):
    r = _get(db, rid)
    ctx = {}
    if r.kind == "payoff" and r.loan:
        good = fdate(on, None) or r.requested_date or date.today() + timedelta(days=10)
        if not r.loan.frozen:
            servicing.rebuild(db, r.loan)
        from ..services.documents import payoff_context
        pc = payoff_context(db, r.loan, good)
        ctx = {"good": good, "q": pc["q"], "pc": pc}
        db.rollback()  # quote only
    elif r.kind == "capital_return" and r.investor:
        ps = rq.positions(r.investor)
        if r.loan_id:
            ps = [p for p in ps if p.loan_id == r.loan_id]
        # suggested split: full balance, or the requested amount taken from the chosen loan / largest positions first
        left = r.amount
        suggest = {}
        for p in sorted(ps, key=lambda p: -p.balance):
            if p.is_locked():
                continue
            if left is None:
                suggest[p.id] = p.balance
            else:
                take = min(p.balance, left)
                suggest[p.id] = take
                left -= take
        ctx = {"positions": ps, "suggest": suggest, "today": date.today(), "eff": r.requested_date if r.requested_date and
               r.requested_date > date.today() else date.today()}
    return render(request, "requests/detail.html", r=r, kinds=rq.KINDS, statuses=rq.STATUSES, **ctx)


@router.post("/{rid}/payoff")
async def send_payoff(request: Request, rid: int, db=Depends(get_db), user=Depends(current_user)):
    r = _get(db, rid)
    f = await request.form()
    try:
        if not r.is_open:
            raise ValueError("This request is already closed.")
        good = fdate(f.get("good_through"))
        if not good or good < date.today():
            raise ValueError("Choose a good-through date today or later.")
        if not r.loan.frozen:
            servicing.rebuild(db, r.loan)
        extra = []
        for n in range(1, 4):
            desc, amt = (f.get(f"x_desc{n}") or "").strip(), fdec(f.get(f"x_amt{n}"))
            if desc and amt:
                extra.append({"description": desc[:120], "amount": amt})
        sent = rq.complete_payoff(db, r, good, user.email, send_to_contact=f.get("send_contact") == "1",
                                  message=(f.get("message") or "").strip(), extra=extra)
        r.staff_notes = (f.get("staff_notes") or r.staff_notes or "").strip()
        db.commit()
        flash(request, f"Payoff statement sent ({sent} email{'s' if sent != 1 else ''})" if sent else
              "Payoff statement saved — no email went out (check SMTP or the borrower's email)", "ok" if sent else "warn")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, str(e), "err")
    return redirect(f"/requests/{rid}")


@router.post("/{rid}/return")
async def send_return(request: Request, rid: int, db=Depends(get_db), user=Depends(current_user)):
    r = _get(db, rid)
    f = await request.form()
    try:
        if not r.is_open:
            raise ValueError("This request is already closed.")
        amounts = {int(k[4:]): fdec(v) for k, v in f.items() if k.startswith("amt_") and (v or "").strip()}
        msgs = rq.complete_capital_return(db, r, {k: v for k, v in amounts.items() if v > Decimal(0)},
                                          fdate(f.get("eff"), date.today()), f.get("pay_by") or "ach", user.email,
                                          reference=f.get("reference") or "", notify=f.get("notify") == "1")
        r.staff_notes = (f.get("staff_notes") or r.staff_notes or "").strip()
        db.commit()
        flash(request, msgs[0] if msgs else "Done.", details=msgs[1:])
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, str(e), "err")
    return redirect(f"/requests/{rid}")


@router.post("/{rid}/update")
async def update(request: Request, rid: int, db=Depends(get_db), user=Depends(current_user)):
    r = _get(db, rid)
    f = await request.form()
    action = f.get("action")
    r.staff_notes = (f.get("staff_notes") or "").strip()
    try:
        if action == "in_progress" and r.status == "new":
            r.status = "in_progress"
        elif action == "decline":
            if not (f.get("reason") or "").strip():
                raise ValueError("Enter a reason — it's sent to the requester.")
            rq.decline(db, r, f.get("reason").strip(), user.email)
        elif action == "complete":  # handled outside LoanServ
            r.status, r.handled_by = "completed", user.email
            from ..models import now
            r.handled_at = now()
        elif action == "reopen" and not r.is_open:
            if r.status == "completed" and r.kind == "capital_return" and r.result_amount:
                raise ValueError("Completed capital return requests cannot be reopened.")
            r.status = "in_progress"
        db.commit()
        flash(request, "Request updated.")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, str(e), "err")
    return redirect(f"/requests/{rid}")


@router.get("/{rid}/document")
def doc(rid: int, db=Depends(get_db), user=Depends(current_user)):
    p = rq.document(_get(db, rid))
    if not p:
        raise HTTPException(404)
    return FileResponse(p, media_type="application/pdf", filename=p.name)
