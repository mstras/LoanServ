"""Super-admin: companies (separate company files) and all user accounts."""
from decimal import Decimal
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func

from ..companies import create_company
from ..db import company_session, current_company, get_sysdb
from ..deps import flash, pw_version, redirect, render, superadmin_only
from ..security import hash_password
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
                  comps=sdb.query(Company).order_by(Company.name).all(), roles=ROLES)


@router.post("/users")
async def save_user(request: Request, sdb=Depends(get_sysdb), user=Depends(superadmin_only)):
    f = await request.form()
    uid = int(f.get("id") or 0)
    email = (f.get("email") or "").strip().lower()
    u = sdb.get(User, uid) if uid else sdb.query(User).filter(User.email == email).first()
    if u is None:
        if not email or not f.get("password"):
            flash(request, "Email and password are required for a new user.", "err")
            return redirect("/admin/users")
        u = User(email=email, password_hash=hash_password(f["password"]))
        sdb.add(u)
        sdb.flush()
    elif f.get("password"):
        u.password_hash = hash_password(f["password"])
        if u.id == user.id:
            request.session["pwv"] = pw_version(u.password_hash)
    if f.get("name") is not None:
        u.name = f.get("name") or u.name
    me = u.id == user.id
    u.is_superadmin = True if me else f.get("is_superadmin") == "1"
    u.active = True if me else f.get("active") == "1"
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
    flash(request, f"{u.email} saved.")
    return redirect("/admin/users")


@router.get("/users/{uid}")
def user_json(uid: int, sdb=Depends(get_sysdb), user=Depends(superadmin_only)):
    u = sdb.get(User, uid)
    if not u:
        raise HTTPException(404)
    return {"id": u.id, "email": u.email, "name": u.name, "is_superadmin": u.is_superadmin, "active": u.active,
            "roles": {m.company_id: m.role for m in u.memberships}}
