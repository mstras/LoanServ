from fastapi import APIRouter, Depends, Request

from ..db import get_db
from ..deps import redirect, render
from ..models import User
from ..security import check_password
from ..services.common import audit

router = APIRouter()


@router.get("/login")
def login_page(request: Request, next: str = "/"):
    return render(request, "login.html", next=next, error="")


@router.post("/login")
async def login(request: Request, db=Depends(get_db)):
    f = await request.form()
    email = (f.get("email") or "").strip().lower()
    user = db.query(User).filter(User.email == email).first()
    nxt = f.get("next") or "/"
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    if not user or not user.active or not check_password(f.get("password") or "", user.password_hash):
        audit(db, email, "auth.failed")
        db.commit()
        return render(request, "login.html", next=nxt, error="Invalid email or password")
    request.session.clear()
    request.session["uid"] = user.id
    audit(db, user.email, "auth.login")
    db.commit()
    return redirect(nxt)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")
