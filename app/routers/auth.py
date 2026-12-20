"""Staff sign-in and sign-out. The steps after the password are in services/staff_auth.py."""
from fastapi import APIRouter, Depends, Request

from ..db import get_sysdb
from ..deps import flash, redirect, render, safe_redirect_url, user_companies
from ..security import check_password, hash_password
from ..services import staff_auth as sa
from ..services import totp
from ..system_models import User, now

router = APIRouter()
_DUMMY_HASH = hash_password("loanserv-dummy-timing-guard")
SIGNED_OUT = {"idle": "You were signed out because there was no activity for a while. Sign in to continue.",
              "expired": "Sign in again to continue. Staff sessions end after a set time."}


def private(resp):
    """Pages with a secret on them are never kept by the browser."""
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/login")
def login_page(request: Request, next: str = "/"):
    notice = SIGNED_OUT.get(request.session.pop("signed_out", ""), "")
    return render(request, "login.html", next=safe_redirect_url(next, "/"), error="", notice=notice)


@router.post("/login")
async def login(request: Request, sdb=Depends(get_sysdb)):
    f = await request.form()
    email = (f.get("email") or "").strip().lower()
    password = f.get("password") or ""
    user = sdb.query(User).filter(User.email == email).first()
    nxt = safe_redirect_url(f.get("next"), "/")
    from ..services import portal_auth as pa
    ek, ik = f"staff:{email}", f"ip:{pa.client_ip(request)}"
    locked = pa.lockout_message(ek, ik)
    if locked:
        return render(request, "login.html", next=nxt, error=locked)
    if not user or not user.active or not check_password(password, user.password_hash):
        if not user or not user.active:
            check_password(password, _DUMMY_HASH)
        pa.per_email.fail(ek)
        pa.per_ip.fail(ik)
        locked = pa.lockout_message(ek, ik)
        sa.record(request, email[:200], "staff.login_failed", "locked for 15 minutes" if locked else "", user=user)
        return render(request, "login.html", next=nxt, error=locked or "Invalid email or password")
    pa.per_email.ok(ek)
    if not user_companies(sdb, user) and not user.is_superadmin:
        return render(request, "login.html", next=nxt, error="Your account has no company access yet. Ask an administrator.")
    if sa.uses_bootstrap_password(password) and not user.must_change_password:
        user.must_change_password = True
        sdb.commit()
    sa.begin(request, user, nxt)
    return _continue(request, sdb)


def _continue(request: Request, sdb):
    """Go to whichever sign-in step is left, or open the session when there are none."""
    p, user = sa.pending(request, sdb)
    if not p:
        return redirect("/login")
    step = sa.next_step(sdb, p, user)
    if step:
        return redirect(f"/login/{step}")
    companies = user_companies(sdb, user)
    request.session.clear()
    sa.open_session(request, sdb, user)
    pick = next((c for c, _ in companies if c.slug == user.last_company), None) or (companies[0][0] if companies else None)
    if pick:
        request.session["company"] = pick.slug
    user.last_login = now()
    sdb.commit()
    sa.record(request, user.email, "staff.login", p.get("how") or "", user=user)
    if p.get("how") == "with a recovery code":
        left = sa.recovery_left(sdb, user)
        flash(request, f"You signed in with a recovery code. {left} left — make new ones on Your account.", "warn")
    return redirect(p["next"] if companies else "/admin/companies")


def _step(request: Request, sdb, name: str):
    """(pending, user) when `name` is the step this sign-in is on, else (None, response)."""
    p, user = sa.pending(request, sdb)
    if not p:
        return None, redirect("/login")
    if sa.next_step(sdb, p, user) != name:
        return None, _continue(request, sdb)
    return p, user


@router.get("/login/verify")
def verify_page(request: Request, sdb=Depends(get_sysdb)):
    p, user = _step(request, sdb, "verify")
    return render(request, "staff_auth/verify.html", error="") if p else user


@router.post("/login/verify")
async def verify(request: Request, sdb=Depends(get_sysdb)):
    p, user = _step(request, sdb, "verify")
    if not p:
        return user
    f = await request.form()
    key = f"code:{user.id}"
    if sa.code_fails.locked(key):
        return render(request, "staff_auth/verify.html", error="Too many wrong codes. Try again in 15 minutes.")
    how = sa.use_code(sdb, user, f.get("code") or "")
    if not how:
        sa.code_fails.fail(key)
        locked = sa.code_fails.locked(key)
        sa.record(request, user.email, "staff.code_failed", "locked for 15 minutes" if locked else "", user=user)
        return render(request, "staff_auth/verify.html", error="Too many wrong codes. Try again in 15 minutes." if locked else
                      "That code isn't right, or it was already used. Wait for a new one and try again.")
    sa.code_fails.ok(key)
    request.session["signin"] = {**p, "code": True, "how": "with a recovery code" if how == "recovery" else "with two-factor"}
    return _continue(request, sdb)


@router.get("/login/password")
def new_password_page(request: Request, sdb=Depends(get_sysdb)):
    p, user = _step(request, sdb, "password")
    return render(request, "staff_auth/password.html", email=user.email, error="") if p else user


@router.post("/login/password")
async def new_password(request: Request, sdb=Depends(get_sysdb)):
    p, user = _step(request, sdb, "password")
    if not p:
        return user
    f = await request.form()
    new = f.get("password") or ""
    error = sa.password_problem(user, new) or ("The two passwords don't match." if new != f.get("confirm") else "")
    if error:
        return render(request, "staff_auth/password.html", email=user.email, error=error)
    sa.set_password(sdb, user, new)
    sdb.commit()
    sa.record(request, user.email, "staff.password_changed", "at sign-in", user=user)
    request.session["signin"] = {**p, "pwv": sa.pw_version(user.password_hash)}
    return _continue(request, sdb)


def _enroll_page(request: Request, sdb, user: User, error: str = ""):
    from ..config import BASE_URL
    from urllib.parse import urlparse
    secret = sa.start_enrollment(sdb, user)
    host = urlparse(BASE_URL).hostname or ""
    link = totp.uri(secret, user.email, "LoanServ" if host in ("", "localhost") else f"LoanServ ({host})")
    return private(render(request, "staff_auth/enroll.html", qr=totp.qr_svg(link), error=error, email=user.email,
                          secret=" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)),
                          signing_in=not getattr(request.state, "user", None)))


@router.get("/login/enroll")
def enroll_page(request: Request, sdb=Depends(get_sysdb)):
    p, user = _step(request, sdb, "enroll")
    return _enroll_page(request, sdb, user) if p else user


@router.post("/login/enroll")
async def enroll(request: Request, sdb=Depends(get_sysdb)):
    p, user = _step(request, sdb, "enroll")
    if not p:
        return user
    f = await request.form()
    codes = sa.finish_enrollment(sdb, user, f.get("code") or "")
    if codes is None:
        return _enroll_page(request, sdb, user, "That code isn't right. Check that your phone's clock is set automatically.")
    sa.record(request, user.email, "staff.2fa_on", user=user)
    request.session["signin"] = {**p, "code": True, "how": "with two-factor"}
    return private(render(request, "staff_auth/recovery.html", codes=codes, email=user.email, to="/login/continue"))


@router.post("/login/continue")
def finish(request: Request, sdb=Depends(get_sysdb)):
    return _continue(request, sdb)


@router.get("/logout")
@router.post("/logout")
def logout(request: Request, sdb=Depends(get_sysdb)):
    sa.close_session(request, sdb)
    request.session.clear()
    return redirect("/login")


@router.post("/switch-company")
async def switch_company(request: Request, sdb=Depends(get_sysdb)):
    f = await request.form()
    user, _ = sa.find_session(request, sdb)
    if not user:
        sa.forget(request)
        return redirect("/login")
    slug = f.get("slug") or ""
    allowed = {c.slug: c for c, _ in user_companies(sdb, user)}
    if slug in allowed:
        request.session["company"] = slug
        user.last_company = slug
        sdb.commit()
        flash(request, f"Switched to {allowed[slug].name}")
    return redirect("/")
