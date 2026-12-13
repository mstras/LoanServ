from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request

from ..db import get_sysdb
from ..deps import flash, pw_version, redirect, render, safe_redirect_url, user_companies
from ..security import check_password, hash_password
from ..system_models import User

router = APIRouter()
_DUMMY_HASH = hash_password("loanserv-dummy-timing-guard")


@router.get("/login")
def login_page(request: Request, next: str = "/"):
    return render(request, "login.html", next=safe_redirect_url(next, "/"), error="")


@router.post("/login")
async def login(request: Request, sdb=Depends(get_sysdb)):
    f = await request.form()
    email = (f.get("email") or "").strip().lower()
    user = sdb.query(User).filter(User.email == email).first()
    nxt = safe_redirect_url(f.get("next"), "/")
    from ..services import portal_auth as pa
    ek, ik = f"staff:{email}", f"ip:{pa.client_ip(request)}"
    locked = pa.lockout_message(ek, ik)
    if locked:
        return render(request, "login.html", next=nxt, error=locked)
    if not user or not user.active or not check_password(f.get("password") or "", user.password_hash):
        if not user or not user.active:
            check_password(f.get("password") or "", _DUMMY_HASH)
        pa.per_email.fail(ek)
        pa.per_ip.fail(ik)
        return render(request, "login.html", next=nxt, error=pa.lockout_message(ek, ik) or "Invalid email or password")
    pa.per_email.ok(ek)
    companies = user_companies(sdb, user)
    if not companies and not user.is_superadmin:
        return render(request, "login.html", next=nxt, error="Your account has no company access yet. Ask an administrator.")
    request.session.clear()
    request.session["uid"] = user.id
    request.session["pwv"] = pw_version(user.password_hash)
    pick = next((c for c, _ in companies if c.slug == user.last_company), None) or (companies[0][0] if companies else None)
    if pick:
        request.session["company"] = pick.slug
    user.last_login = datetime.now(timezone.utc).replace(tzinfo=None)
    sdb.commit()
    if not companies:
        return redirect("/admin/companies")
    return redirect(nxt)


@router.get("/logout")
@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@router.post("/switch-company")
async def switch_company(request: Request, sdb=Depends(get_sysdb)):
    f = await request.form()
    uid = request.session.get("uid")
    pwv = request.session.get("pwv")
    user = sdb.get(User, uid) if uid else None
    if not user or not user.active or not pwv or pwv != pw_version(user.password_hash):
        request.session.clear()
        return redirect("/login")
    slug = f.get("slug") or ""
    allowed = {c.slug: c for c, _ in user_companies(sdb, user)}
    if slug in allowed:
        request.session["company"] = slug
        user.last_company = slug
        sdb.commit()
        flash(request, f"Switched to {allowed[slug].name}")
    return redirect("/")
