from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from .. import config
from ..db import get_db
from ..deps import admin_only, flash, redirect, render
from ..models import User
from ..security import encrypt, hash_password
from ..services import nacha
from ..services.common import DEFAULTS, audit, get_settings, set_setting, smtp_configured
from ..services.jobs import run_daily

router = APIRouter(prefix="/settings")
CHECKBOXES = {"auto_statements", "payment_reminders", "late_notices", "payment_receipts", "portal_enabled",
              "portal_ach_enabled", "nacha_balanced", "nacha_crlf", "insurance_notices"}


@router.get("")
def settings_page(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    return render(request, "settings/index.html", s=get_settings(db), users=db.query(User).order_by(User.email).all(),
                  smtp=smtp_configured(), smtp_from=config.SMTP_FROM, smtp_host=config.SMTP_HOST)


@router.post("")
async def save_settings(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    f = await request.form()
    section = f.get("section")
    for key in DEFAULTS:
        if key == "nacha_offset_account_enc":
            continue
        if key in CHECKBOXES and f.get("section_keys", "").find(key) >= 0:
            set_setting(db, key, "1" if f.get(key) == "1" else "0")
        elif key in f:
            set_setting(db, key, (f.get(key) or "").strip())
    if f.get("nacha_offset_account"):
        set_setting(db, "nacha_offset_account_enc", encrypt(f["nacha_offset_account"].strip()))
    dest = (f.get("nacha_immediate_destination") or "").strip()
    if dest and not nacha.valid_routing(dest):
        flash(request, "Warning: ODFI routing number fails the ABA checksum", "warn")
    audit(db, user.email, "settings.save", detail=section)
    db.commit()
    flash(request, "Settings saved")
    return redirect(f"/settings#{section or ''}")


@router.post("/users")
async def save_user(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    f = await request.form()
    email = (f.get("email") or "").strip().lower()
    u = db.query(User).filter(User.email == email).first()
    if not u:
        if not f.get("password"):
            flash(request, "Password required for a new user", "err")
            return redirect("/settings#users")
        u = User(email=email, password_hash="")
        db.add(u)
    u.name = f.get("name") or u.name
    u.role = f.get("role") or "staff"
    u.active = f.get("active") == "1"
    if f.get("password"):
        u.password_hash = hash_password(f["password"])
    if u.id == user.id:
        u.active, u.role = True, "admin"
    audit(db, user.email, "user.save", "user", email, u.role)
    db.commit()
    flash(request, f"User {email} saved")
    return redirect("/settings#users")


@router.post("/run-daily")
def run_daily_now(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    res = run_daily(db, date.today())
    db.commit()
    flash(request, f"Daily job ran: {res['late_fees']} late charges, {res['late_notices']} notices, "
                   f"{res['reminders']} reminders")
    return redirect("/settings#automation")


# ---------------------------------------------------------------- TMO import
IMPORT_DIR = config.DATA_DIR / "imports"


@router.get("/import")
def import_page(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    import shutil as _sh
    from ..models import ImportRun, Loan
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted([p.name for p in IMPORT_DIR.iterdir() if p.suffix.lower() in (".tmo", ".mdb", ".accdb")])
    runs = db.query(ImportRun).order_by(ImportRun.started_at.desc()).limit(20).all()
    imported = db.query(Loan).filter(Loan.source == "tmo").count()
    return render(request, "settings/import.html", files=files, runs=runs, imported=imported,
                  mdbtools=bool(_sh.which("mdb-export")), import_dir=str(IMPORT_DIR))


@router.post("/import")
async def start_import(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    import re
    import threading
    from ..importers.tmo import run_import_job
    from ..models import ImportRun
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    f = await request.form()
    up = f.get("file")
    if up is not None and getattr(up, "filename", ""):
        name = re.sub(r"[^A-Za-z0-9._-]", "_", up.filename)
        dest = IMPORT_DIR / name
        with open(dest, "wb") as out:
            while chunk := await up.read(1 << 22):
                out.write(chunk)
    else:
        name = Path(f.get("existing") or "").name
        dest = IMPORT_DIR / name
        if not name or not dest.exists():
            flash(request, "Upload a .TMO file or pick one from the imports folder", "err")
            return redirect("/settings/import")
    if db.query(ImportRun).filter(ImportRun.status == "running").first():
        flash(request, "An import is already running", "err")
        return redirect("/settings/import")
    run = ImportRun(file_name=name, started_by=user.email, log="Starting…")
    db.add(run)
    audit(db, user.email, "import.tmo", "import", name, f"replace={f.get('replace') == '1'}")
    db.commit()
    threading.Thread(target=run_import_job, args=(run.id, str(dest), user.email, f.get("replace") == "1"),
                     daemon=True).start()
    return redirect(f"/settings/import/{run.id}")


@router.get("/import/{rid}")
def import_status(request: Request, rid: int, db=Depends(get_db), user=Depends(admin_only)):
    from ..importers.tmo import log_path
    from ..models import ImportRun
    run = db.get(ImportRun, rid)
    log = run.log
    if run.status == "running" and log_path(rid).exists():
        log = log_path(rid).read_text()
    return render(request, "settings/import_run.html", run=run, log=log)
