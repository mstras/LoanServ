from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from ..db import get_db, money
from ..deps import current_user, fdate, fdec, flash, redirect, render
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
async def make_debit(request: Request, db=Depends(get_db), user=Depends(current_user)):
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
        flash(request, f"Could not build file: {e}", "err")
        return redirect(f"/ach?eff={eff}")


@router.get("/batches/{bid}")
def batch_detail(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(AchBatch, bid)
    if not b:
        raise HTTPException(404)
    return render(request, "ach/batch.html", b=b, codes=ach.RETURN_CODES)


@router.get("/batches/{bid}/download")
def batch_download(bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(AchBatch, bid)
    audit(db, user.email, "ach.download", "ach_batch", bid)
    db.commit()
    return Response(b.content, media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{b.file_name}"'})


@router.post("/batches/{bid}/status")
async def batch_status(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(AchBatch, bid)
    f = await request.form()
    action = f.get("action")
    if action == "sent" and b.status == "generated":
        b.status = "sent"
    elif action == "settle" and b.status in ("generated", "sent"):
        n = ach.settle_batch(db, b, user.email)
        flash(request, f"{n} entries settled" + (" and payments posted" if b.kind == "debit" else ""))
    elif action == "void" and b.status in ("generated", "sent"):
        for e in b.entries:
            if e.source == "portal":
                e.batch_id, e.status, e.trace_number = None, "queued", ""
            else:
                e.status = "cancelled"
            if b.kind == "credit":
                from ..models import Distribution
                for d in db.query(Distribution).filter(Distribution.ach_entry_id == e.id):
                    d.paid, d.paid_date, d.ach_entry_id = False, None, None
        b.status = "void"
        flash(request, "Batch voided — do not upload this file")
    audit(db, user.email, f"ach.batch_{action}", "ach_batch", bid)
    db.commit()
    return redirect(f"/ach/batches/{bid}")


@router.post("/entries/{eid}/return")
async def entry_return(request: Request, eid: int, db=Depends(get_db), user=Depends(current_user)):
    e = db.get(AchEntry, eid)
    f = await request.form()
    ach.return_entry(db, e, f.get("code") or "R01", user.email, charge_fee=f.get("fee") == "1")
    db.commit()
    flash(request, f"Entry marked returned ({f.get('code')}); payment reversed")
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
def distributions(request: Request, db=Depends(get_db), user=Depends(current_user)):
    return render(request, "ach/distributions.html", rows=ach.pending_distributions(db),
                  eff=next_business_day(date.today()))


@router.post("/credit")
async def make_credit(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    ids = [int(k[4:]) for k in f.keys() if k.startswith("inv_")]
    try:
        batch = ach.create_credit_batch(db, fdate(f.get("eff")), ids, user.email)
        db.commit()
        flash(request, f"Credit file created: {batch.entry_count} investors, ${batch.total:,.2f}")
        return redirect(f"/ach/batches/{batch.id}")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, str(e), "err")
        return redirect("/ach/distributions")
