from fastapi import APIRouter, Depends, HTTPException, Request

from .. import config
from ..db import get_db
from ..deps import current_user, flash, redirect, render
from ..models import Borrower
from ..security import encrypt, hash_password, token
from ..services.common import audit
from ..services.parties import party_ctx

router = APIRouter(prefix="/borrowers")


@router.get("")
def borrower_list(request: Request, q: str = "", db=Depends(get_db), user=Depends(current_user)):
    query = db.query(Borrower)
    if q:
        query = query.filter(Borrower.name.ilike(f"%{q}%") | Borrower.email.ilike(f"%{q}%"))
    return render(request, "borrowers.html", borrowers=query.order_by(Borrower.name).all(), q=q)


@router.get("/new")
def new_borrower(request: Request, user=Depends(current_user)):
    return render(request, "borrower_form.html", b=None)


@router.get("/{bid}")
def borrower_detail(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(Borrower, bid)
    if not b:
        raise HTTPException(404)
    return render(request, "borrower_form.html", b=b)


@router.post("/save")
async def save_borrower(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    bid = int(f.get("id") or 0)
    b = db.get(Borrower, bid) if bid else Borrower()
    from ..services.parties import apply_form
    problems = apply_form(b, f)
    if problems:
        db.rollback()
        if not bid:
            return render(request, "borrower_form.html", b=b, errors=problems)
        flash(request, "Not saved: " + "; ".join(problems), "err")
        return redirect(f"/borrowers/{bid}")
    b.co_borrower = (f.get("co_borrower") or "").strip()
    b.notes = (f.get("notes") or "").strip()
    b.email_statements = f.get("email_statements") == "1"
    tin = (f.get("tin") or "").replace("-", "").strip()
    if tin:
        b.tin_enc = encrypt(tin)
        b.tin_last4 = tin[-4:]
    if not bid:
        db.add(b)
    db.flush()
    audit(db, user.email, "borrower.save", "borrower", b.id, b.name)
    db.commit()
    flash(request, "Borrower saved")
    return redirect(f"/borrowers/{b.id}")


@router.post("/{bid}/portal")
async def portal_access(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(Borrower, bid)
    f = await request.form()
    action = f.get("action")
    if action == "invite":
        if not b.email:
            flash(request, "Borrower needs an email address first", "err")
            return redirect(f"/borrowers/{bid}")
        b.portal_invite_token = token()
        link = config.portal_url(f"/invite/{b.portal_invite_token}")
        from ..services import email_templates as et
        ok, err = et.send_system(db, "portal_invite", b.email, {**party_ctx(b), "invite_link": link})
        flash(request, "Invite emailed" if ok else f"Email not sent ({err}). Share this link manually: {link}",
              "ok" if ok else "warn")
    elif action == "password" and f.get("password"):
        b.portal_password_hash = hash_password(f["password"])
        flash(request, "Portal password set")
    elif action == "disable":
        b.portal_password_hash = ""
        b.portal_invite_token = ""
        flash(request, "Portal access disabled")
    audit(db, user.email, f"borrower.portal_{action}", "borrower", bid)
    db.commit()
    return redirect(f"/borrowers/{bid}")
