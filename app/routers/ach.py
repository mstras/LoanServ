import re
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from ..db import get_db, money
from ..deps import Forbidden, confirm_identity, current_user, fdate, fdec, flash, redirect, render
from ..models import AchBatch, AchEntry
from ..services import ach
from ..services.common import audit

router = APIRouter(prefix="/ach")


def next_business_day(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


@router.get("")
def ach_home(request: Request, eff: str = "", all: int = 0, db=Depends(get_db), user=Depends(current_user)):
    e = fdate(eff, next_business_day(date.today()))
    preview = ach.preview_debits(db, e, include_all=bool(all))
    batches = db.query(AchBatch).order_by(AchBatch.created_at.desc()).limit(50).all()
    return render(request, "ach/index.html", eff=e, preview=preview, queued=ach.queued_entries(db), batches=batches,
                  include_all=all)


@router.post("/debit")
async def make_debit(request: Request, db=Depends(get_db), user=Depends(confirm_identity)):
    f = await request.form()
    eff = fdate(f.get("eff"))
    sel = []
    for key in f.keys():
        if key.startswith("sel_"):
            aid = int(key[4:])
            sel.append((aid, money(fdec(f.get(f"amt_{aid}")))))
    queued = [int(k[2:]) for k in f.keys() if k.startswith("q_")]
    try:
        batch = ach.create_debit_batch(db, eff, sel, queued, user.email)
        db.commit()
        flash(request, f"NACHA file created: {batch.entry_count} debits totaling ${batch.total:,.2f}")
        return redirect(f"/ach/batches/{batch.id}")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, f"The NACHA file wasn't built: {e}", "err")
        return redirect(f"/ach?eff={eff}")


@router.get("/batches/{bid}")
def batch_detail(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(AchBatch, bid)
    if not b:
        raise HTTPException(404)
    return render(request, "ach/batch.html", b=b, codes=ach.RETURN_CODES)


@router.get("/batches/{bid}/download")
async def batch_download(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    if user.role == "readonly":
        raise Forbidden()
    await confirm_identity(request, user)
    b = db.get(AchBatch, bid)
    if not b:
        raise HTTPException(404)
    audit(db, user.email, "ach.download", "ach_batch", bid)
    db.commit()
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", b.file_name or f"ach_{b.id}.ach")
    return Response(b.content, media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{safe_name}"'})


@router.post("/batches/{bid}/status")
async def batch_status(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(AchBatch, bid)
    if not b:
        raise HTTPException(404)
    f = await request.form()
    action = f.get("action")
    if action == "sent" and b.status == "generated":
        b.status = "sent"
        if b.kind == "credit" and f.get("notify") == "1" and not b.notified_at:
            from ..services import notifications
            db.commit()
            n = notifications.send_deposit_notices(db, b, user.email)
            if n:
                flash(request, f"Marked uploaded — deposit notices are being sent to {len(n.recipients)} investors.")
    elif action == "notify" and b.kind == "credit" and b.status != "void":
        from ..services import notifications
        n = notifications.send_deposit_notices(db, b, user.email)
        flash(request, f"Deposit notices are being sent to {len(n.recipients)} investors" if n else "No investors in this file")
    elif action == "settle" and b.status in ("generated", "sent"):
        n = ach.settle_batch(db, b, user.email)
        flash(request, f"{n} entries settled" + (" and payments posted" if b.kind == "debit" else ""))
    elif action == "void" and b.status in ("generated", "sent"):
        for e in b.entries:
            if e.source in ("portal", "capital"):
                e.batch_id, e.status, e.trace_number = None, "queued", ""
            else:
                e.status = "cancelled"
            if b.kind == "credit":
                from ..models import Distribution
                for d in db.query(Distribution).filter(Distribution.ach_entry_id == e.id):
                    d.paid, d.paid_date, d.ach_entry_id = False, None, None
        b.status = "void"
        flash(request, "Batch voided — do not upload this file.")
    audit(db, user.email, f"ach.batch_{action}", "ach_batch", bid)
    db.commit()
    return redirect(f"/ach/batches/{bid}")


@router.post("/entries/{eid}/return")
async def entry_return(request: Request, eid: int, db=Depends(get_db), user=Depends(current_user)):
    e = db.get(AchEntry, eid)
    if not e:
        raise HTTPException(404)
    f = await request.form()
    code = f.get("code") or "R01"
    ach.return_entry(db, e, code, user.email, charge_fee=f.get("fee") == "1")
    db.commit()
    flash(request, f"Entry marked returned ({code}); " +
          ("distribution reset and trust entry reversed" if e.kind == "credit" else "payment reversed"))
    return redirect(f"/ach/batches/{e.batch_id}")


@router.post("/entries/{eid}/cancel")
def entry_cancel(request: Request, eid: int, db=Depends(get_db), user=Depends(current_user)):
    e = db.get(AchEntry, eid)
    if e and e.status == "queued":
        e.status = "cancelled"
        audit(db, user.email, "ach.entry_cancel", "ach_entry", eid)
        db.commit()
    return redirect("/ach")


@router.get("/distributions")
def distributions(request: Request, as_of: str = "", db=Depends(get_db), user=Depends(current_user)):
    from ..services.common import get_settings
    from ..services.schedule import FREQUENCIES
    day = fdate(as_of, date.today())
    rows = ach.pending_distributions(db, day)
    rows.sort(key=lambda r: (r["net"] <= 0, r["investor"].name.lower()))
    return render(request, "ach/distributions.html", rows=rows, as_of=day, frequencies=FREQUENCIES,
                  capital=ach.queued_capital_returns(db), eff=next_business_day(date.today()),
                  notice_when=get_settings(db).get("deposit_notices", "upload"))


@router.post("/capital/{eid}/cancel")
def cancel_capital(request: Request, eid: int, db=Depends(get_db), user=Depends(current_user)):
    e = db.get(AchEntry, eid)
    if e and e.source == "capital" and e.status == "queued" and e.batch_id is None:
        e.status = "cancelled"
        audit(db, user.email, "ach.capital_cancel", "ach_entry", eid, f"{e.amount}")
        db.commit()
        flash(request, "Queued return of capital removed from the ACH queue. The investor's position was already "
                       "reduced — pay it by check or add the funds back on the loan's Investors tab.", "warn")
    return redirect("/ach/distributions")


@router.post("/credit")
async def make_credit(request: Request, db=Depends(get_db), user=Depends(confirm_identity)):
    f = await request.form()
    ids = [int(k[4:]) for k in f.keys() if k.startswith("inv_")]
    caps = [int(k[4:]) for k in f.keys() if k.startswith("cap_")]
    early = [int(k[6:]) for k in f.keys() if k.startswith("early_")]
    try:
        batch = ach.create_credit_batch(db, fdate(f.get("eff")), ids, user.email, capital_ids=caps,
                                        as_of=fdate(f.get("as_of"), date.today()), pay_early=early)
        db.commit()
        msg = f"Credit file created: {batch.entry_count} entries, ${batch.total:,.2f}"
        if f.get("notify") == "1":
            from ..services import notifications
            n = notifications.send_deposit_notices(db, batch, user.email)
            msg += f" — deposit notices are being sent to {len(n.recipients)} investors" if n else ""
        flash(request, msg)
        return redirect(f"/ach/batches/{batch.id}")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, str(e), "err")
        return redirect("/ach/distributions")
