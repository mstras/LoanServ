"""Super-admin: companies (separate company files) and all user accounts."""
from decimal import Decimal
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func

from ..companies import create_company
from ..db import company_session, current_company, get_sysdb
from ..deps import confirmed_superadmin, flash, redirect, render, superadmin_only
from ..security import hash_password
from ..services import passwords, staff_auth
from ..system_models import ROLES, Company, Membership, User

router = APIRouter(prefix="/admin")


def _stats(comp: Company) -> dict:
    from ..models import Investor, Loan
    prev = current_company.get()
    db = company_session(comp.db_key, comp.slug)
    try:
        active = db.query(func.count(Loan.id)).filter(Loan.status == "active").scalar() or 0
        upb = sum((l.principal_balance for l in db.query(Loan).filter(Loan.status == "active")), Decimal("0"))
        total = db.query(func.count(Loan.id)).scalar() or 0
        investors = db.query(func.count(Investor.id)).scalar() or 0
        return {"active": active, "upb": upb, "total": total, "investors": investors}
    finally:
        db.close()
        current_company.set(prev)


@router.get("/companies")
def companies(request: Request, sdb=Depends(get_sysdb), user=Depends(superadmin_only)):
    comps = sdb.query(Company).order_by(Company.active.desc(), Company.name).all()
    stats = {c.id: _stats(c) for c in comps}
    return render(request, "admin/companies.html", comps=comps, stats=stats)


@router.post("/companies")
async def save_company(request: Request, sdb=Depends(get_sysdb), user=Depends(superadmin_only)):
    f = await request.form()
    cid = int(f.get("id") or 0)
    name = (f.get("name") or "").strip()
    if not name:
        flash(request, "Company name is required.", "err")
        return redirect("/admin/companies")
    if cid:
        comp = sdb.get(Company, cid)
        if not comp:
            raise HTTPException(404)
        comp.name = name
        comp.active = f.get("active") == "1"
        raw_color = (f.get("color") or "").strip()
        if raw_color and re.fullmatch(r"#[0-9a-fA-F]{6}", raw_color):
            comp.color = raw_color
        if not comp.active and request.session.get("company") == comp.slug:
            request.session.pop("company", None)
        sdb.commit()
        flash(request, f"{name} saved.")
        return redirect("/admin/companies")
    comp = create_company(sdb, name)
    if not sdb.query(Membership).filter_by(user_id=user.id, company_id=comp.id).first():
        sdb.add(Membership(user_id=user.id, company_id=comp.id, role="admin"))
    sdb.commit()
    request.session["company"] = comp.slug
    flash(request, f"Company {name} created — you're now working in it.")
    if f.get("then") == "import":
        return redirect("/settings/import")
    return redirect("/settings")


@router.get("/users")
def users(request: Request, sdb=Depends(get_sysdb), user=Depends(superadmin_only)):
    return render(request, "admin/users.html", users=sdb.query(User).order_by(User.email).all(),
                  comps=sdb.query(Company).order_by(Company.name).all(), roles=ROLES,
                  require_2fa=staff_auth.twofa_required(sdb))


@router.post("/users/require-2fa")
async def require_twofa(request: Request, sdb=Depends(get_sysdb), user=Depends(confirmed_superadmin)):
    f = await request.form()
    on = f.get("require") == "1"
    staff_auth.set_system_setting(sdb, staff_auth.REQUIRE_2FA, "1" if on else "0")
    sdb.commit()
    staff_auth.record(request, user.email, "staff.2fa_required", "on" if on else "off", user=user)
    flash(request, "Two-factor sign-in is now required. Anyone without it sets it up the next time they sign in." if on
          else "Two-factor sign-in is no longer required. People who set it up still use it.", "ok" if on else "warn")
    return redirect("/admin/users")


@router.post("/users/{uid}/reset-2fa")
def reset_twofa(request: Request, uid: int, sdb=Depends(get_sysdb), user=Depends(confirmed_superadmin)):
    u = sdb.get(User, uid)
    if not u:
        raise HTTPException(404)
    if u.id == user.id:
        flash(request, "Use Your account to change your own two-factor sign-in.", "err")
        return redirect("/admin/users")
    staff_auth.reset_twofa(sdb, u)
    sdb.commit()
    staff_auth.record(request, u.email, "staff.2fa_reset", f"for {u.email}", user=u, by=user.email)
    flash(request, f"Two-factor sign-in reset for {u.email}. They're signed out and can sign in with their password.")
    return redirect("/admin/users")


@router.post("/users")
async def save_user(request: Request, sdb=Depends(get_sysdb), user=Depends(confirmed_superadmin)):
    f = await request.form()
    uid = int(f.get("id") or 0)
    email = (f.get("email") or "").strip().lower()
    u = sdb.get(User, uid) if uid else sdb.query(User).filter(User.email == email).first()
    if f.get("password"):
        bad = staff_auth.password_problem(u, f["password"]) if u else passwords.problem(f["password"], email)
        if bad:
            flash(request, f"{email or u.email} wasn't saved. {bad}", "err")
            return redirect("/admin/users")
    if u is None:
        if not email or not f.get("password"):
            flash(request, "Email and password are required for a new user.", "err")
            return redirect("/admin/users")
        u = User(email=email, password_hash=hash_password(f["password"]))
        sdb.add(u)
        sdb.flush()
    elif f.get("password"):
        staff_auth.set_password(sdb, u, f["password"])
        if u.id == user.id:
            staff_auth.open_session(request, sdb, u)
    if f.get("name") is not None:
        u.name = f.get("name") or u.name
    me = u.id == user.id
    u.is_superadmin = True if me else f.get("is_superadmin") == "1"
    u.active = True if me else f.get("active") == "1"
    if not me:
        u.must_change_password = f.get("must_change_password") == "1"
    for comp in sdb.query(Company):
        role = f.get(f"role_{comp.id}") or ""
        m = sdb.query(Membership).filter_by(user_id=u.id, company_id=comp.id).first()
        if role in ROLES:
            if m:
                m.role = role
            else:
                sdb.add(Membership(user_id=u.id, company_id=comp.id, role=role))
        elif m:
            sdb.delete(m)
    sdb.commit()
    sdb.refresh(u, ["memberships"])
    changed = "password changed, " if f.get("password") and uid else ""
    roles = ", ".join(f"{m.company.name}: {m.role}" for m in u.memberships) or "no companies"
    staff_auth.record(request, u.email, "staff.user_saved", f"{u.email} ({changed}{'super admin, ' if u.is_superadmin else ''}"
                      f"{'' if u.active else 'inactive, '}{roles})", user=u, by=user.email)
    flash(request, f"{u.email} saved.")
    return redirect("/admin/users")


@router.get("/users/{uid}")
def user_json(uid: int, sdb=Depends(get_sysdb), user=Depends(superadmin_only)):
    u = sdb.get(User, uid)
    if not u:
        raise HTTPException(404)
    return {"id": u.id, "email": u.email, "name": u.name, "is_superadmin": u.is_superadmin, "active": u.active,
            "must_change_password": u.must_change_password, "roles": {m.company_id: m.role for m in u.memberships}}
