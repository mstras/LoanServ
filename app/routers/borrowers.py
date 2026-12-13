from fastapi import APIRouter, Depends, HTTPException, Request

from ..db import get_db
from ..deps import current_user, flash, redirect, render, send_back
from ..models import Borrower
from ..security import encrypt
from ..services import listing
from ..services.common import audit

router = APIRouter(prefix="/borrowers")


@router.get("")
def borrower_list(request: Request, q: str = "", show: str = "", sort: str = "name", dir: str = "asc", page: int = 1,
                  per: int = 50, db=Depends(get_db), user=Depends(current_user)):
    from ..services import portal_auth as pa
    from ..services.parties import needs_review
    query = db.query(Borrower)
    if q:
        query = query.filter(Borrower.name.ilike(f"%{q}%") | Borrower.email.ilike(f"%{q}%"))
    rows = query.order_by(Borrower.name).all()
    review = sum(1 for b in rows if needs_review(b))
    if show == "review":
        rows = [b for b in rows if needs_review(b)]
    elif show in ("none", "invited", "active", "expired"):
        rows = [b for b in rows if pa.status(b) == show or (show == "none" and pa.status(b) == "expired")]
    keys = {"name": lambda b: b.name, "email": lambda b: b.email, "phone": lambda b: b.phone or b.mobile_phone,
            "loans": lambda b: len(b.loans), "portal": lambda b: pa.status(b)}
    rows, sort, desc = listing.sort_rows(rows, sort, dir == "desc", keys, "name")
    pg = listing.page_of(rows, page, per)
    return render(request, "borrowers.html", borrowers=pg["rows"], pg=pg, q=q, show=show, review=review,
                  status=pa.status, sort=sort, desc=desc)


@router.post("/invite")
async def bulk_invite(request: Request, db=Depends(get_db), user=Depends(current_user)):
    from ..services import portal_auth as pa
    f = await request.form()
    ids = [int(k[4:]) for k in f.keys() if k.startswith("sel_")]
    people = db.query(Borrower).filter(Borrower.id.in_(ids)).all() if ids else []
    n, count = pa.bulk_invite(db, pa.BORROWER, people, user.email)
    db.commit()
    if not n:
        flash(request, "Nobody to invite — the people you picked have no email address or already have access.", "warn")
        return redirect("/borrowers?show=none")
    flash(request, f"Sending {count} portal invite{'s' if count != 1 else ''}")
    return redirect(f"/notifications/{n.id}")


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
    if not b:
        raise HTTPException(404)
    from ..services.parties import apply_form
    problems = apply_form(b, f)
    if problems:
        from ..services.parties import problem_fields
        db.rollback()
        return send_back(request, f, problem_fields(problems), f"/borrowers/{bid}" if bid else "/borrowers/new")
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
    flash(request, "Borrower saved.")
    return redirect(f"/borrowers/{b.id}")


@router.post("/{bid}/portal")
async def portal_access(request: Request, bid: int, db=Depends(get_db), user=Depends(current_user)):
    b = db.get(Borrower, bid)
    if not b:
        raise HTTPException(404)
    f = await request.form()
    action = f.get("action")
    from ..services import portal_auth as pa
    if action in ("invite", "reset"):
        if not b.email:
            flash(request, "Add an email address first.", "err")
            return redirect(f"/borrowers/{b.id}")
        if action == "invite":
            ok, err, link = pa.send_invite(db, pa.BORROWER, b)
        else:
            from ..services import email_templates as et
            from ..services.parties import party_ctx
            link = pa.issue_link(db, pa.BORROWER, [b], "reset")
            ok, err = et.send_system(db, pa.BORROWER.reset_template, b.email,
                                     {**party_ctx(b), "reset_link": link, "expires_minutes": pa.RESET_HOURS * 60,
                                      "account_count": 1})
        what = "Invite" if action == "invite" else "Password reset link"
        audit(db, user.email, f"borrower.portal_{action}", "borrower", bid)
        db.commit()
        back = f.get("next") or ""
        back_url = back if back.startswith("/loans/") else f"/borrowers/{bid}"
        if not ok:
            return render(request, "portal_link.html", title=f"{what} — {b.name}", person_name=b.name, email=b.email,
                          err=err, link=link, expires="in 7 days" if action == "invite" else "in 1 hour", back=back_url)
        flash(request, f"{what} emailed to {b.email}")
        return redirect(back_url)
    elif action == "disable":
        b.portal_password_hash = b.portal_invite_token = ""
        b.portal_token_expires = None
        flash(request, "Portal access removed — they're signed out right away.")
    audit(db, user.email, f"borrower.portal_{action}", "borrower", bid)
    db.commit()
    back = f.get("next") or ""
    return redirect(back if back.startswith("/loans/") else f"/borrowers/{bid}")
