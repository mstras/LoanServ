"""Settings → Backups: back up a company, download or upload backups, restore, and schedule backups."""
from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from .. import config
from ..db import get_db
from ..deps import admin_only, confirmed_admin, flash, redirect, render, send_back
from ..services import backup_crypto as bc
from ..services import backups as bk
from ..security import encrypt
from ..services.common import audit, get_settings, set_setting

router = APIRouter(prefix="/settings/backups")
MAX_UPLOAD = int(__import__("os").getenv("MAX_BACKUP_UPLOAD_MB", "4096")) * 1024 * 1024


def _comp(request: Request):
    return request.state.company


@router.get("")
def backups_page(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    comp = _comp(request)
    s = get_settings(db)
    jobs = [j for j in bk.JOBS.values() if j.get("slug") == comp.slug and j["status"] == "running"]
    protected = bool(s.get("backup_password_enc"))
    return render(request, "settings/backups.html", s=s, items=bk.listing(comp.slug), kinds=bk.KINDS,
                  protected=protected, password_ok=(not protected) or bk.company_password(s) is not None,
                  min_password=bc.MIN_PASSWORD,
                  schedule_text=bk.describe_schedule(s), jobs=jobs, busy=bk.busy(comp.slug),
                  backup_dir=str(bk.backup_dir(comp.slug)), key=bk.key_fingerprint(),
                  scheduler=config.ENABLE_SCHEDULER)


@router.post("/schedule")
async def save_schedule(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    f = await request.form()
    sched = f.get("backup_schedule") or "off"
    if sched not in bk.SCHEDULES:
        raise HTTPException(400)

    def num(key, lo, hi, default):
        try:
            return str(min(max(int(f.get(key) or default), lo), hi))
        except ValueError:
            return str(default)
    s = get_settings(db)
    new = {"backup_schedule": sched, "backup_hour": num("backup_hour", 0, 23, 1),
           "backup_weekday": num("backup_weekday", 0, 6, 6), "backup_monthday": num("backup_monthday", 1, 31, 1),
           "backup_keep": num("backup_keep", 1, 365, 14)}
    timing = ("backup_schedule", "backup_hour", "backup_weekday", "backup_monthday")
    for k, v in new.items():
        set_setting(db, k, v)
    if sched != "off" and any(s.get(k) != new[k] for k in timing):
        # start from the next scheduled time, not immediately
        set_setting(db, "backup_last_scheduled", bk.local_now(s).isoformat(timespec="minutes"))
    audit(db, user.email, "backup.schedule", detail=bk.describe_schedule({**s, **new}))
    db.commit()
    flash(request, f"Backup schedule: {bk.describe_schedule({**s, **new})}")
    return redirect("/settings/backups")


def _job(request: Request, kind: str, target, *args, **kw) -> str:
    return bk.start_job(kind, target, *args, slug=_comp(request).slug, **kw)


@router.post("/create")
async def create_backup(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    comp = _comp(request)
    if bk.busy(comp.slug):
        flash(request, "A backup or restore is already running for this company.", "err")
        return redirect("/settings/backups")
    f = await request.form()
    note = (f.get("note") or "").strip()
    audit(db, user.email, "backup.create", detail=note)
    db.commit()

    password = bk.company_password(get_settings(db))

    def run(progress=None):
        progress("Backing up the database and files…" + (" (password-protected)" if password else ""))
        p = bk.create(comp.db_key, comp.slug, comp.name, kind="manual", by=user.email, note=note, password=password)
        progress(f"Saved {p.name}")
        return {"name": p.name}
    jid = _job(request, "backup", run)
    return redirect(f"/settings/backups/jobs/{jid}")


@router.get("/jobs/{jid}")
def job_page(request: Request, jid: str, db=Depends(get_db), user=Depends(admin_only)):
    job = bk.JOBS.get(jid)
    if not job or (job.get("slug") != _comp(request).slug and not user.is_superadmin):
        raise HTTPException(404)
    return render(request, "settings/backup_job.html", job=job)


@router.get("/{name}/download")
def download(request: Request, name: str, db=Depends(get_db), user=Depends(admin_only)):
    try:
        p = bk.safe_path(_comp(request).slug, name)
    except bk.BackupError:
        raise HTTPException(404) from None
    audit(db, user.email, "backup.download", detail=name)
    db.commit()
    kind = "application/zip" if name.endswith(".zip") else "application/octet-stream"
    return FileResponse(p, media_type=kind, filename=name)


@router.post("/{name}/delete")
def delete(request: Request, name: str, db=Depends(get_db), user=Depends(admin_only)):
    try:
        bk.delete(_comp(request).slug, name)
    except bk.BackupError:
        raise HTTPException(404) from None
    audit(db, user.email, "backup.delete", detail=name)
    db.commit()
    flash(request, f"Deleted {name}")
    return redirect("/settings/backups")


@router.post("/upload")
async def upload(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    comp = _comp(request)
    f = await request.form()
    up = f.get("file")
    if up is None or not getattr(up, "filename", ""):
        flash(request, "Choose a backup file to upload.", "err")
        return redirect("/settings/backups")
    fd, tmp_name = tempfile.mkstemp(suffix=".upload", dir=bk.backup_dir(comp.slug), prefix=".upload-")
    os.close(fd)
    tmp = Path(tmp_name)
    written = 0
    try:
        with open(tmp, "wb") as out:
            while chunk := await up.read(1 << 22):
                written += len(chunk)
                if written > MAX_UPLOAD:
                    raise bk.BackupError(f"Backups larger than {MAX_UPLOAD // 1024 // 1024:,} MB can't be uploaded "
                                         f"here — copy the file into {bk.backup_dir(comp.slug)} on the server")
                out.write(chunk)
        dest = bk.add_upload(comp.slug, tmp)
    except bk.BackupError as e:
        tmp.unlink(missing_ok=True)
        flash(request, str(e), "err")
        return redirect("/settings/backups")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    audit(db, user.email, "backup.upload", detail=dest.name)
    db.commit()
    flash(request, f"Uploaded {dest.name} — use Restore to bring it in.")
    return redirect("/settings/backups")


@router.get("/{name}/restore")
def restore_page(request: Request, name: str, db=Depends(get_db), user=Depends(admin_only)):
    comp = _comp(request)
    try:
        p = bk.safe_path(comp.slug, name)
        m = bk.read_manifest(p)
    except bk.BackupError as e:
        flash(request, str(e), "err")
        return redirect("/settings/backups")
    tables = m.get("tables") or {}
    current = bk.db_counts(db)
    return render(request, "settings/backup_restore.html", bname=name, m=m, tables=tables, current=current,
                  key_matches=m.get("key_fingerprint") == bk.key_fingerprint(), busy=bk.busy(comp.slug),
                  suggested=(m.get("company") or {}).get("name") or "Restored company",
                  has_password=bool(bk.company_password(get_settings(db))),
                  created=datetime.fromisoformat(m["created_at"]))


@router.post("/{name}/restore")
async def restore(request: Request, name: str, db=Depends(get_db), user=Depends(confirmed_admin)):
    comp = _comp(request)
    try:
        p = bk.safe_path(comp.slug, name)
        bk.read_manifest(p)
    except bk.BackupError as e:
        flash(request, str(e), "err")
        return redirect("/settings/backups")
    f = await request.form()
    mode = f.get("mode")
    company_pw = bk.company_password(get_settings(db))
    password = f.get("password") or company_pw  # blank: try this company's backup password
    if mode == "new":
        if not user.is_superadmin:
            raise HTTPException(403)
        new_name = re.sub(r"\s+", " ", (f.get("new_name") or "").strip())[:120]
        if not new_name:
            flash(request, "Name the new company.", "err")
            return redirect(f"/settings/backups/{name}/restore")
        jid = _job(request, "restore", bk.restore_new, p, new_name, user.id, user.email, password=password)
        return redirect(f"/settings/backups/jobs/{jid}")
    if mode != "replace":
        raise HTTPException(400)
    if (f.get("confirm") or "").strip().lower() != comp.name.strip().lower():
        flash(request, f"Type the company name, {comp.name}, to confirm.", "err")
        return redirect(f"/settings/backups/{name}/restore")
    if bk.busy(comp.slug):
        flash(request, "A backup or restore is already running for this company.", "err")
        return redirect("/settings/backups")
    jid = _job(request, "restore", bk.restore_over, p, comp.db_key, comp.slug, comp.name, user.email,
               password=password, safety_password=company_pw)
    return redirect(f"/settings/backups/jobs/{jid}")


@router.post("/password")
async def set_password(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    f = await request.form()
    if f.get("action") == "remove":
        set_setting(db, "backup_password_enc", "")
        audit(db, user.email, "backup.password", detail="removed")
        db.commit()
        flash(request, "Backup password removed — new backups won't be password-protected. "
                       "Existing protected backups still need their password.", "warn")
        return redirect("/settings/backups")
    pw, again = f.get("password") or "", f.get("confirm") or ""
    if len(pw) < bc.MIN_PASSWORD:
        return send_back(request, f, {"password": f"Use at least {bc.MIN_PASSWORD} characters."}, "/settings/backups")
    if pw != again:
        return send_back(request, f, {"confirm": "The two passwords don't match."}, "/settings/backups")
    had = bool(get_settings(db).get("backup_password_enc"))
    set_setting(db, "backup_password_enc", encrypt(pw))
    audit(db, user.email, "backup.password", detail="changed" if had else "set")
    db.commit()
    flash(request, "Backup password saved. New backups — manual and scheduled — are password-protected. "
                   + ("Backups made before keep the password they were made with. " if had else "")
                   + "Store the password somewhere safe: without it they can't be restored.")
    return redirect("/settings/backups")
