from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import config
from ..db import get_db
from ..deps import admin_only, confirm_identity, confirmed_admin, flash, redirect, render
from ..system_models import ROLES, Membership, User
from ..db import SystemSession
from ..security import encrypt, hash_password
from ..services import passwords, staff_auth
from ..services import nacha
from ..services.common import DEFAULTS, audit, get_settings, set_setting, smtp_configured
from ..services.jobs import run_daily

router = APIRouter(prefix="/settings")
CHECKBOXES = {"auto_statements", "payment_reminders", "late_notices", "payment_receipts", "portal_enabled",
              "portal_ach_enabled", "nacha_balanced", "nacha_crlf", "insurance_notices",
              "investor_portal_enabled", "auto_investor_statements", "portal_bank_accounts", "portal_autopay", "portal_2fa", "investor_2fa"}


SECTIONS = ("company", "payoff", "payments", "automation", "investors", "email", "people")
SECTION_OF = {"logo": "company", "company": "company", "payoff": "payoff", "nacha": "payments",
              "automation": "automation", "investors": "investors", "users": "people", "email": "email"}


def _back(section: str):
    return redirect(f"/settings?section={SECTION_OF.get(section, section) if section else 'company'}")


@router.get("")
def settings_page(request: Request, section: str = "company", db=Depends(get_db), user=Depends(admin_only)):
    sdb = SystemSession()
    try:
        comp = request.state.company
        members = [(m.user, m.role) for m in sdb.query(Membership).filter(Membership.company_id == comp.id)]
        members.sort(key=lambda x: x[0].email)
        members = [({"id": u.id, "email": u.email, "name": u.name, "active": u.active, "super": u.is_superadmin,
                    "twofa": u.totp_enabled}, r)
                   for u, r in members]
    finally:
        sdb.close()
    from ..services.investors import late_share_on, late_share_schedule
    from datetime import date as _date
    late = late_share_schedule(db)
    from ..models import Loan
    sample = db.query(Loan).filter(Loan.status == "active", Loan.frozen.is_(False)).order_by(Loan.id).first()
    section = SECTION_OF.get(section, section) if section in SECTION_OF or section in SECTIONS else "company"
    return render(request, "settings/index.html", s=get_settings(db), members=members, roles=ROLES, section=section,
                  late_schedule=late, late_now=late_share_on(late, _date.today()) * 100,
                  sample_loan_id=sample.id if sample else None,
                  smtp=smtp_configured(), smtp_from=config.SMTP_FROM, smtp_host=config.SMTP_HOST)


_PROTECTED_SETTINGS = {"nacha_offset_account_enc", "backup_password_enc", "investor_late_charge_share"}


@router.post("")
async def save_settings(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    f = await request.form()
    section = f.get("section")
    if section == "nacha" or any(k.startswith("nacha_") for k in f):  # which bank account files are drawn on
        await confirm_identity(request, user)
    sec_keys = {k.strip() for k in (f.get("section_keys") or "").split(",") if k.strip()}
    for key in DEFAULTS:
        if key in _PROTECTED_SETTINGS:
            continue
        if key in CHECKBOXES and key in sec_keys:
            set_setting(db, key, "1" if f.get(key) == "1" else "0")
        elif key in f:
            set_setting(db, key, (f.get(key) or "").strip())
    if f.get("nacha_offset_account"):
        set_setting(db, "nacha_offset_account_enc", encrypt(f["nacha_offset_account"].strip()))
    dest = (f.get("nacha_immediate_destination") or "").strip()
    if dest and not nacha.valid_routing(dest):
        flash(request, "Warning: ODFI routing number fails the ABA checksum.", "warn")
    audit(db, user.email, "settings.save", detail=section)
    db.commit()
    flash(request, "Settings saved.")
    return _back(section)


@router.post("/late-share")
async def late_share(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    """Change the share of late charges passed through to investors, from a date (default today) forward."""
    from decimal import Decimal, InvalidOperation
    from ..deps import fdate
    from ..services.investors import late_share_on, late_share_schedule
    f = await request.form()
    try:
        pct = Decimal((f.get("pct") or "0").strip().rstrip("%"))
        if not 0 <= pct <= 100:
            raise ValueError
    except (InvalidOperation, ValueError):
        from ..deps import send_back
        return send_back(request, f, {"pct": "Enter a percentage from 0 to 100."}, "/settings?section=investors")
    since = fdate(f.get("since"), date.today())
    sched = [(d, fr) for d, fr in late_share_schedule(db) if d < since] + [(since, pct / 100)]
    if late_share_on(sched[:-1], since) == pct / 100:
        flash(request, "No change.")
        return _back("investors")
    set_setting(db, "investor_late_charge_share", ";".join(f"{d.isoformat()}:{(fr * 100).normalize():f}" for d, fr in sched))
    audit(db, user.email, "settings.late_charge_share", detail=f"{pct}% from {since}")
    db.commit()
    flash(request, f"Investors receive {pct.normalize():f}% of late charges collected on payments dated {since:%m/%d/%Y} "
                   "or later. Distributions already calculated before that date are unchanged.")
    return _back("investors")


@router.post("/logo")
async def save_logo(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    from ..db import current_company
    from ..services import branding
    f = await request.form()
    slug = current_company.get()
    try:
        for variant in branding.VARIANTS:
            if f.get(f"remove_{variant}") == "1":
                branding.remove(slug, variant)
            up = f.get(variant)
            if up is not None and getattr(up, "filename", ""):
                data = await up.read(branding.MAX_BYTES + 1)
                branding.save(slug, variant, data)
        set_setting(db, "logo_show_name", "1" if f.get("logo_show_name") == "1" else "0")
        set_setting(db, "logo_version", branding.version())
        audit(db, user.email, "settings.logo", detail=slug)
        db.commit()
        flash(request, "Logo saved.")
    except ValueError as e:
        db.rollback()
        flash(request, str(e), "err")
    return _back("logo")


@router.post("/users")
async def save_member(request: Request, db=Depends(get_db), user=Depends(confirmed_admin)):
    """Company admins add people to (or change their role in) the current company."""
    f = await request.form()
    email = (f.get("email") or "").strip().lower()
    if not email or "@" not in email:
        flash(request, "Enter a valid email address.", "err")
        return _back("users")
    role = f.get("role") if f.get("role") in ROLES else "staff"
    comp = request.state.company
    sdb = SystemSession()
    try:
        u = sdb.query(User).filter(User.email == email).first()
        if u is None:
            if not f.get("password"):
                flash(request, "New users need a password.", "err")
                return _back("users")
            bad = passwords.problem(f["password"], email)
            if bad:
                flash(request, bad, "err")
                return _back("users")
            u = User(email=email, name=f.get("name") or "", password_hash=hash_password(f["password"]),
                     must_change_password=f.get("must_change_password") == "1")
            sdb.add(u)
            sdb.flush()
        else:
            if u.is_superadmin and not user.is_superadmin:
                flash(request, "Only a superadmin can modify a superadmin account.", "err")
                return _back("users")
            if f.get("password") and not u.is_superadmin and len(u.memberships) == 1 and u.memberships[0].company_id == comp.id:
                # only for users who belong solely to this company
                bad = staff_auth.password_problem(u, f["password"])
                if bad:
                    flash(request, bad, "err")
                    return _back("users")
                staff_auth.set_password(sdb, u, f["password"],
                                        must_change=u.id != user.id and f.get("must_change_password") == "1")
                if u.id == user.id:
                    staff_auth.open_session(request, sdb, u)
        if u.id == user.id or u.is_superadmin:
            role = "admin"
        m = sdb.query(Membership).filter_by(user_id=u.id, company_id=comp.id).first()
        if m:
            m.role = role
        else:
            sdb.add(Membership(user_id=u.id, company_id=comp.id, role=role))
        sdb.commit()
    finally:
        sdb.close()
    audit(db, user.email, "settings.user_save", detail=f"{email} ({role})")
    db.commit()
    flash(request, f"{email} can now access {comp.name} as {role}")
    return _back("users")


@router.post("/users/{uid}/remove")
def remove_member(request: Request, uid: int, db=Depends(get_db), user=Depends(confirmed_admin)):
    comp = request.state.company
    if uid == user.id:
        flash(request, "You can't remove yourself.", "err")
        return _back("users")
    sdb = SystemSession()
    try:
        m = sdb.query(Membership).filter_by(user_id=uid, company_id=comp.id).first()
        if m:
            email = m.user.email
            sdb.delete(m)
            sdb.commit()
            audit(db, user.email, "settings.user_remove", "user", uid, email)
            db.commit()
    finally:
        sdb.close()
    flash(request, "Access removed.")
    return _back("users")


@router.post("/users/{uid}/reset-2fa")
def reset_member_twofa(request: Request, uid: int, db=Depends(get_db), user=Depends(confirmed_admin)):
    """Same reach as password changes here: only for people who belong solely to this company."""
    comp = request.state.company
    sdb = SystemSession()
    try:
        u = sdb.get(User, uid)
        if not u or not any(m.company_id == comp.id for m in u.memberships):
            raise HTTPException(404)
        if u.id == user.id:
            flash(request, "Use Your account to change your own two-factor sign-in.", "err")
            return _back("users")
        if not user.is_superadmin and (u.is_superadmin or len(u.memberships) != 1):
            flash(request, f"{u.email} also works in other companies, so a super admin has to reset it.", "err")
            return _back("users")
        staff_auth.reset_twofa(sdb, u)
        sdb.commit()
        staff_auth.record(request, u.email, "staff.2fa_reset", f"for {u.email}", user=u, by=user.email)
        flash(request, f"Two-factor sign-in reset for {u.email}. They're signed out and can sign in with their password.")
    finally:
        sdb.close()
    return _back("users")


@router.post("/run-daily")
def run_daily_now(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    res = run_daily(db, commit_each=True)
    db.commit()
    flash(request, f"Daily job ran: {res['late_fees']} late charges, {res['late_notices']} notices, "
                   f"{res['reminders']} reminders.")
    return _back("automation")


# ---------------------------------------------------------------- TMO import
MAX_IMPORT_BYTES = 500 * 1024 * 1024  # 500 MB


def _import_dir() -> Path:
    d = config.company_storage() / "imports"
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.get("/import")
def import_page(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    import shutil as _sh
    from ..models import ImportRun, Loan
    import_dir = _import_dir()
    files = sorted([p.name for p in import_dir.iterdir() if p.suffix.lower() in (".tmo", ".mdb", ".accdb")])
    runs = db.query(ImportRun).order_by(ImportRun.started_at.desc()).limit(20).all()
    imported = db.query(Loan).filter(Loan.source == "tmo").count()
    return render(request, "settings/import.html", files=files, runs=runs, imported=imported,
                  mdbtools=bool(_sh.which("mdb-export")), import_dir=str(import_dir))


@router.post("/import")
async def start_import(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    import re
    import threading
    from ..importers.tmo import run_import_job
    from ..models import ImportRun
    import_dir = _import_dir()
    f = await request.form()
    up = f.get("file")
    if up is not None and getattr(up, "filename", ""):
        name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(up.filename).name)
        dest = import_dir / name
        written = 0
        with open(dest, "wb") as out:
            while chunk := await up.read(1 << 22):
                written += len(chunk)
                if written > MAX_IMPORT_BYTES:
                    out.close()
                    dest.unlink(missing_ok=True)
                    flash(request, "Import file exceeds the 500 MB upload limit.", "err")
                    return redirect("/settings/import")
                out.write(chunk)
    else:
        name = Path(f.get("existing") or "").name
        dest = import_dir / name
        if not name or not dest.exists():
            flash(request, "Upload a .TMO file or pick one from the imports folder.", "err")
            return redirect("/settings/import")
    if db.query(ImportRun).filter(ImportRun.status == "running").first():
        flash(request, "An import is already running.", "err")
        return redirect("/settings/import")
    run = ImportRun(file_name=name, started_by=user.email, log="Starting…")
    db.add(run)
    audit(db, user.email, "import.tmo", "import", name, f"replace={f.get('replace') == '1'}")
    db.commit()
    comp = request.state.company
    import contextvars
    threading.Thread(target=contextvars.copy_context().run,  # keeps who started it, for the activity ledger
                     args=(run_import_job, run.id, str(dest), user.email, f.get("replace") == "1",
                           comp.db_key, comp.slug), daemon=True).start()
    return redirect(f"/settings/import/{run.id}")


@router.get("/import/{rid}")
def import_status(request: Request, rid: int, db=Depends(get_db), user=Depends(admin_only)):
    from ..importers.tmo import log_path
    from ..models import ImportRun
    run = db.get(ImportRun, rid)
    if not run:
        raise HTTPException(404)
    log = run.log
    lp = log_path(rid, request.state.company.slug)
    if run.status == "running" and lp.exists():
        log = lp.read_text(encoding="utf-8", errors="replace")
    return render(request, "settings/import_run.html", run=run, log=log)
