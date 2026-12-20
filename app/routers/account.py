"""Your account: password, two-factor sign-in and where you're signed in. Also the "confirm it's you" page."""
from fastapi import APIRouter, Depends, Request

from ..db import SystemSession, get_sysdb
from ..deps import confirm_identity, flash, redirect, render, safe_redirect_url, signed_in
from ..services import staff_auth as sa
from ..system_models import StaffSession, User
from .activity import device
from .auth import _enroll_page, private

router = APIRouter()


async def confirmed(request: Request, user: User = Depends(signed_in)) -> User:
    """Like confirm_identity, but read-only users can look after their own account too."""
    return await confirm_identity(request, user)


@router.get("/account")
def account(request: Request, sdb=Depends(get_sysdb), user: User = Depends(signed_in)):
    u = sdb.get(User, user.id)
    current = request.state.staff_session.id
    sa.purge_expired(sdb)
    sdb.commit()
    rows = sdb.query(StaffSession).filter(StaffSession.user_id == u.id).order_by(StaffSession.last_seen.desc()).all()
    return render(request, "staff_auth/account.html", u=u, required=sa.twofa_required(sdb, u),
                  recovery=sa.recovery_left(sdb, u) if u.totp_enabled else 0,
                  sessions=[{"device": device(r.device) or "Unknown device", "ip": r.ip, "since": r.created_at,
                             "seen": r.last_seen, "current": r.id == current} for r in rows])


@router.post("/account/password")
async def change_password(request: Request, sdb=Depends(get_sysdb), user: User = Depends(confirmed)):
    f = await request.form()
    u = sdb.get(User, user.id)
    new = f.get("password") or ""
    error = sa.password_problem(u, new) or ("The two passwords don't match." if new != f.get("confirm") else "")
    if error:
        flash(request, error, "err")
        return redirect("/account")
    sa.set_password(sdb, u, new)
    sa.open_session(request, sdb, u)  # stay signed in here; everywhere else is signed out
    sdb.commit()
    sa.record(request, u.email, "staff.password_changed", user=u)
    flash(request, "Password changed. You're signed out on your other devices.")
    return redirect("/account")


@router.get("/account/two-factor")
def twofa_page(request: Request, sdb=Depends(get_sysdb), user: User = Depends(confirmed)):
    u = sdb.get(User, user.id)
    if u.totp_enabled:
        return redirect("/account")
    return _enroll_page(request, sdb, u)


@router.post("/account/two-factor")
async def twofa_on(request: Request, sdb=Depends(get_sysdb), user: User = Depends(confirmed)):
    f = await request.form()
    u = sdb.get(User, user.id)
    if u.totp_enabled:
        return redirect("/account")
    codes = sa.finish_enrollment(sdb, u, f.get("code") or "")
    if codes is None:
        return _enroll_page(request, sdb, u, "That code isn't right. Check that your phone's clock is set automatically.")
    sa.record(request, u.email, "staff.2fa_on", user=u)
    return private(render(request, "staff_auth/recovery.html", codes=codes, email=u.email, to="/account"))


@router.post("/account/recovery-codes")
def recovery_codes(request: Request, sdb=Depends(get_sysdb), user: User = Depends(confirmed)):
    u = sdb.get(User, user.id)
    if not u.totp_enabled:
        return redirect("/account")
    codes = sa.new_recovery_codes(sdb, u)
    sdb.commit()
    sa.record(request, u.email, "staff.recovery_codes", user=u)
    return private(render(request, "staff_auth/recovery.html", codes=codes, email=u.email, to="/account"))


@router.post("/account/two-factor/off")
def twofa_off(request: Request, sdb=Depends(get_sysdb), user: User = Depends(confirmed)):
    u = sdb.get(User, user.id)
    if sa.twofa_required(sdb, u):
        flash(request, "Two-factor sign-in is required for all staff, so it can't be turned off.", "err")
        return redirect("/account")
    if u.totp_enabled:
        sa.reset_twofa(sdb, u)
        sa.open_session(request, sdb, u)
        sdb.commit()
        sa.record(request, u.email, "staff.2fa_off", user=u)
        flash(request, "Two-factor sign-in is off.", "warn")
    return redirect("/account")


@router.post("/account/sign-out-everywhere")
def sign_out_everywhere(request: Request, sdb=Depends(get_sysdb), user: User = Depends(signed_in)):
    sa.end_all_sessions(sdb, user.id)
    sdb.commit()
    sa.record(request, user.email, "staff.sign_out_everywhere", user=user)
    request.session.clear()
    return redirect("/login")


# ------------------------------------------------------------------ confirm it's you (pages and downloads)
def confirm_page(request: Request, user: User, *, action: str, fields=(), nxt: str = "", error: str = ""):
    return private(render(request, "staff_auth/confirm.html", action=action, fields=fields, next=nxt, error=error,
                          twofa=user.totp_enabled, minutes=sa.config.CONFIRM_MINUTES))


@router.get("/confirm")
def confirm_get(request: Request, next: str = "/", user: User = Depends(signed_in)):
    return confirm_page(request, user, action="/confirm", nxt=safe_redirect_url(next, "/"))


@router.post("/confirm")
async def confirm_post(request: Request, user: User = Depends(signed_in)):
    f = await request.form()
    nxt = safe_redirect_url(f.get("next"), "/")
    sdb = SystemSession()
    try:
        u, ses = sa.find_session(request, sdb)
        if not u:
            return redirect("/login")
        error = sa.confirm(request, sdb, u, ses, f.get("_confirm_password") or "", f.get("_confirm_code") or "")
    finally:
        sdb.close()
    if error:
        return confirm_page(request, user, action="/confirm", nxt=nxt, error=error)
    path = nxt.split("?")[0]
    if path.endswith((".pdf", "/download")) or "fmt=csv" in nxt:  # a file: the page would otherwise stay on this form
        return private(render(request, "staff_auth/confirmed.html", next=nxt))
    return redirect(nxt)
