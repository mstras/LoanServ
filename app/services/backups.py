"""Company backups: create, list, download, upload, restore, and run on a schedule.

A backup is one .zip:
  manifest.json        what's inside: company, date, app version, row counts, encryption-key fingerprint
  data/<table>.jsonl   every row of every company table, one JSON object per line (database-neutral, so a
                       backup made on SQLite restores onto Postgres and the other way round)
  files/...            the company's files: statements, documents, attachments, logos (not TMO import files)

Bank and tax ID numbers stay encrypted inside the backup. They can be read after a restore only on a server
that uses the same encryption key (the generated key in the data volume, or SECRET_KEY / ENCRYPTION_KEY).
"""
from __future__ import annotations

import calendar
import contextlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Date, DateTime, Integer, Numeric, String, Text, func, select, text

from .. import __version__, config
from ..db import Base, Money, Rate, company_engine, sqlite_immediate
from . import backup_crypto as bc

log = logging.getLogger("loanserv")

FORMAT = "loanserv-company-backup"
FORMAT_VERSION = 1
SKIP_FILES = {"imports"}          # top-level folders under the company's files that are not backed up
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}\.(zip|lsbackup)$")
EXTS = ("*.zip", "*.lsbackup")
SCHEDULES = ("off", "daily", "weekly", "monthly")
KINDS = {"manual": "Manual", "scheduled": "Scheduled", "pre-restore": "Before restore", "uploaded": "Uploaded"}
CHUNK = 1000
MAX_UNPACKED = int(os.getenv("MAX_BACKUP_UNPACKED_GB", "50")) * 1024 ** 3

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
JOBS: dict[str, dict] = {}       # background backup/restore jobs, by id (kept in memory)


class BackupError(Exception):
    pass


# ------------------------------------------------------------------ helpers
def backup_dir(slug: str) -> Path:
    if not re.match(r"^[a-z0-9][a-z0-9_-]*$", slug or ""):
        raise BackupError("bad company")
    d = config.BACKUP_DIR / slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def storage_root(slug: str) -> Path:
    return config.STORAGE_DIR / slug


def key_fingerprint() -> str:
    # Same value as before (sha256 of signing key + encryption key), without Fernet's private attributes,
    # which cryptography 45+ no longer exposes.
    from ..security import key_fingerprint as _fp
    return _fp()


def _lock(slug: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(slug, threading.Lock())


def busy(slug: str) -> bool:
    return _lock(slug).locked()


def safe_path(slug: str, name: str) -> Path:
    if not NAME_RE.match(name or ""):
        raise BackupError("Unknown backup")
    p = backup_dir(slug) / name
    if not p.is_file():
        raise BackupError("Unknown backup")
    return p


def _enc(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def _dec(col, v):
    if v is None:
        return None
    t = col.type
    if isinstance(t, (Money, Rate, Numeric)):
        return Decimal(str(v))
    if isinstance(t, DateTime):
        return datetime.fromisoformat(v) if isinstance(v, str) else v
    if isinstance(t, Date):
        return date.fromisoformat(v[:10]) if isinstance(v, str) else v
    return v


# ------------------------------------------------------------------ create
def create(db_key: str, slug: str, company_name: str, kind: str = "manual", by: str = "", note: str = "",
           progress=None, password: str | None = None) -> Path:
    """Write a backup of one company and return its path. Holds the company's backup lock while it runs."""
    lock = _lock(slug)
    if not lock.acquire(blocking=False):
        raise BackupError("A backup or restore is already running for this company")
    try:
        return _create(db_key, slug, company_name, kind, by, note, password)
    finally:
        lock.release()


def _create(db_key, slug, company_name, kind, by, note, password=None) -> Path:
    folder = backup_dir(slug)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    final = folder / f"{slug}-{stamp}-{kind}.zip"
    partial = final.with_suffix(".partial")
    eng = company_engine(db_key)
    counts: dict[str, int] = {}
    nfiles, nbytes = 0, 0
    try:
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            opts = {"isolation_level": "REPEATABLE READ"} if eng.dialect.name == "postgresql" else {}
            with eng.connect().execution_options(**opts) as conn, conn.begin():  # one consistent snapshot
                for table in Base.metadata.sorted_tables:
                    n = 0
                    with zf.open(f"data/{table.name}.jsonl", "w") as out:
                        stmt = select(table).order_by(*table.primary_key.columns) if table.primary_key.columns else select(table)
                        res = conn.execution_options(stream_results=True, yield_per=2000).execute(stmt)
                        for row in res.mappings():
                            out.write((json.dumps({k: _enc(v) for k, v in row.items()}, separators=(",", ":"))
                                       + "\n").encode())
                            n += 1
                    counts[table.name] = n
            root = storage_root(slug)
            if root.is_dir():
                for p in sorted(root.rglob("*")):
                    rel = p.relative_to(root)
                    if rel.parts[0] in SKIP_FILES or not p.is_file() or p.is_symlink():
                        continue
                    zf.write(p, "files/" + rel.as_posix())
                    nfiles += 1
                    nbytes += p.stat().st_size
            manifest = {"format": FORMAT, "format_version": FORMAT_VERSION, "app_version": __version__,
                        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "kind": kind, "by": by, "note": note[:200],
                        "company": {"name": company_name, "slug": slug}, "dialect": eng.dialect.name,
                        "key_fingerprint": key_fingerprint(), "storage_root": str(root.resolve()),
                        "tables": counts, "files": nfiles, "files_bytes": nbytes}
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        if password:
            final = final.with_suffix(".lsbackup")
            sealed = final.with_suffix(".partial2")
            try:
                public = {k: manifest[k] for k in ("format", "format_version", "app_version", "created_at", "kind",
                                                   "by", "note", "company")}
                bc.encrypt_file(partial, sealed, password, {**public, "encrypted": True})
                sealed.replace(final)
            finally:
                sealed.unlink(missing_ok=True)
                partial.unlink(missing_ok=True)
        else:
            partial.replace(final)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    log.info("backup [%s]: %s (%s rows, %s files)", slug, final.name, sum(counts.values()), nfiles)
    return final


# ------------------------------------------------------------------ read
def read_manifest(path: Path) -> dict:
    """The backup's manifest — for a password-protected backup, only its readable header (no record counts)."""
    if bc.is_encrypted(path):
        try:
            m = bc.read_header(path)
        except bc.Damaged as e:
            raise BackupError("This backup file is damaged") from e
        _check_format(m)
        return {**m, "encrypted": True}
    try:
        with zipfile.ZipFile(path) as zf:
            m = json.loads(zf.read("manifest.json"))
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise BackupError("This isn't a LoanServ company backup") from e
    _check_format(m)
    return m


def _check_format(m: dict):
    if m.get("format") != FORMAT:
        raise BackupError("This isn't a LoanServ company backup")
    if int(m.get("format_version") or 0) > FORMAT_VERSION:
        raise BackupError(f"This backup was made by a newer LoanServ ({m.get('app_version')}). Update first.")


@contextlib.contextmanager
def plain(path: Path, password: str | None):
    """A readable .zip for any backup: the file itself, or a temporary decrypted copy that is removed afterwards."""
    if not bc.is_encrypted(path):
        yield path
        return
    if not password:
        raise BackupError("This backup is password-protected: enter its password")
    tmp = path.with_name(f".{path.stem}-{uuid.uuid4().hex[:6]}.unlocking")
    try:
        try:
            bc.decrypt_file(path, tmp, password)
        except bc.WrongPassword as e:
            raise BackupError("Wrong password for this backup — nothing was changed") from e
        except bc.Damaged as e:
            raise BackupError(f"This backup file is damaged ({e}) — nothing was changed") from e
        read_manifest(tmp)
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def listing(slug: str) -> list[dict]:
    out = []
    for p in [q for ext in EXTS for q in backup_dir(slug).glob(ext)]:
        st = p.stat()
        item = {"name": p.name, "size": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc)}
        try:
            m = read_manifest(p)
            kind = "uploaded" if re.search(r"-uploaded(-[0-9a-f]{4})?$", p.stem) else m.get("kind", "")
            item.update(manifest=m, kind=kind, encrypted=bool(m.get("encrypted")), created=datetime.fromisoformat(m["created_at"]),
                        rows=sum((m.get("tables") or {}).values()), loans=(m.get("tables") or {}).get("loans", 0),
                        company=(m.get("company") or {}).get("name", ""), ok=True)
        except (BackupError, KeyError, ValueError):
            item.update(ok=False, kind="", created=item["mtime"])
        out.append(item)
    out.sort(key=lambda i: i["created"], reverse=True)
    return out


def running(slug: str) -> bool:
    return any(backup_dir(slug).glob("*.partial"))


def add_upload(slug: str, src: Path) -> Path:
    """Validate an uploaded backup and file it in this company's backup folder."""
    m = read_manifest(src)
    created = datetime.fromisoformat(m["created_at"]).strftime("%Y%m%d-%H%M%S")
    src_slug = re.sub(r"[^a-z0-9_-]", "-", ((m.get("company") or {}).get("slug") or "company").lower())[:40]
    ext = ".lsbackup" if m.get("encrypted") else ".zip"
    dest = backup_dir(slug) / f"{src_slug}-{created}-uploaded{ext}"
    if dest.exists():
        dest = dest.with_name(f"{dest.stem}-{uuid.uuid4().hex[:4]}{ext}")
    shutil.move(str(src), dest)
    return dest


def delete(slug: str, name: str):
    safe_path(slug, name).unlink()


def prune(slug: str, keep: int) -> int:
    """Keep the newest `keep` scheduled backups. Manual, uploaded and before-restore backups are never pruned."""
    sched = [b for b in listing(slug) if b.get("kind") == "scheduled"]
    gone = 0
    for b in sched[max(keep, 1):]:
        (backup_dir(slug) / b["name"]).unlink(missing_ok=True)
        gone += 1
    return gone


# ------------------------------------------------------------------ restore
def _check_members(zf: zipfile.ZipFile):
    total = 0
    for info in zf.infolist():
        name = info.filename
        if name.startswith("/") or "\\" in name or ".." in Path(name).parts or ":" in name:
            raise BackupError("The backup contains an unsafe file path")
        total += info.file_size
    if total > MAX_UNPACKED:
        raise BackupError("The backup is too large to restore")


def restore(path: Path, db_key: str, slug: str, by: str = "", progress=None, password: str | None = None) -> dict:
    """Replace a company's data and files with the backup's. The caller makes a safety backup first."""
    lock = _lock(slug)
    if not lock.acquire(blocking=False):
        raise BackupError("A backup or restore is already running for this company")
    try:
        with plain(path, password) as zpath:
            res = _restore(zpath, db_key, slug, by, progress or (lambda msg: None))
            res["encrypted"] = zpath != path
            return res
    finally:
        lock.release()


def _restore(path, db_key, slug, by, progress) -> dict:
    m = read_manifest(path)
    eng = company_engine(db_key)
    old_root = (m.get("storage_root") or "").rstrip("/")
    new_root = str(storage_root(slug).resolve())
    counts: dict[str, int] = {}
    skipped: list[str] = []
    with zipfile.ZipFile(path) as zf:
        _check_members(zf)
        names = set(zf.namelist())
        known = {t.name for t in Base.metadata.sorted_tables}
        skipped = sorted(n[5:-6] for n in names if n.startswith("data/") and n.endswith(".jsonl")
                         and n[5:-6] not in known)
        progress("Staging files…")
        unpacked = [0]
        staging, nfiles = _stage_files(zf, slug, unpacked)
        try:
            progress("Replacing the company's data…")
            sqlite = eng.dialect.name == "sqlite"
            conn = eng.connect()
            try:
                if sqlite:  # checked all at once below, before commit: row-by-row checks make big deletes crawl
                    cur = conn.connection.cursor()
                    cur.execute("PRAGMA foreign_keys=OFF")
                    cur.close()
                with sqlite_immediate():
                    with conn.begin():
                        _replace(conn, zf, names, eng, old_root, new_root, counts, progress, unpacked)
            finally:
                if sqlite:
                    if conn.in_transaction():
                        conn.rollback()
                    cur = conn.connection.cursor()
                    cur.execute("PRAGMA foreign_keys=ON")
                    cur.close()
                conn.close()
            expected = m.get("tables") or {}
            diff = {t: (expected[t], counts.get(t, 0)) for t in expected if t in counts and expected[t] != counts[t]}
            if diff:
                log.warning("restore [%s]: row counts differ: %s", slug, diff)
            progress("Activating restored files…")
            _activate_staged_files(staging, slug)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    return {"rows": sum(counts.values()), "tables": counts, "files": nfiles, "skipped_tables": skipped,
            "count_mismatch": diff, "key_matches": m.get("key_fingerprint") == key_fingerprint(), "manifest": m}


def _replace(conn, zf, names, eng, old_root, new_root, counts, progress, unpacked=None):
    unpacked = unpacked if unpacked is not None else [0]
    tables = Base.metadata.sorted_tables
    if eng.dialect.name == "postgresql":
        conn.execute(text("SET CONSTRAINTS ALL DEFERRED"))
        conn.execute(text("TRUNCATE " + ", ".join(f'"{t.name}"' for t in tables) + " RESTART IDENTITY CASCADE"))
    else:
        for table in reversed(tables):
            conn.execute(table.delete())
    for table in Base.metadata.sorted_tables:
        member = f"data/{table.name}.jsonl"
        n = 0
        if member in names:
            cols = {c.name: c for c in table.columns}
            strs = {c.name for c in table.columns if isinstance(c.type, (String, Text))
                    and not isinstance(c.type, Rate)}
            batch = []
            with zf.open(member) as fh:
                for raw_line in fh:
                    unpacked[0] += len(raw_line)
                    if unpacked[0] > MAX_UNPACKED:
                        raise BackupError("The backup is too large to restore")
                    line = raw_line.decode("utf-8")
                    if not line.strip():
                        continue
                    raw = json.loads(line)
                    row = {k: _dec(cols[k], v) for k, v in raw.items() if k in cols}
                    if old_root and old_root != new_root:  # stored file paths follow the company's folder
                        for k in strs & row.keys():
                            v = row[k]
                            if isinstance(v, str) and (v == old_root or v.startswith(old_root + "/")):
                                row[k] = new_root + v[len(old_root):]
                    batch.append(row)
                    if len(batch) >= CHUNK:
                        conn.execute(table.insert(), batch)
                        n += len(batch)
                        batch = []
            if batch:
                conn.execute(table.insert(), batch)
                n += len(batch)
        counts[table.name] = n
        if n:
            progress(f"{table.name}: {n:,} rows")
    if eng.dialect.name == "postgresql":
        for table in Base.metadata.sorted_tables:
            if "id" in table.c and table.c.id.primary_key and isinstance(table.c.id.type, Integer):
                conn.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table.name}), 1), "
                    f"(SELECT MAX(id) FROM {table.name}) IS NOT NULL)"))
    if eng.dialect.name == "sqlite":
        bad = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise BackupError(f"The backup's records don't line up ({len(bad)} broken links); nothing was changed")


def _stage_files(zf: zipfile.ZipFile, slug: str, unpacked=None) -> tuple[Path, int]:
    unpacked = unpacked if unpacked is not None else [0]
    root = storage_root(slug)
    root.parent.mkdir(parents=True, exist_ok=True)
    staging = root.with_name(f".{slug}-restore-{uuid.uuid4().hex[:6]}")
    staging.mkdir()
    n = 0
    try:
        base = staging.resolve()
        for info in zf.infolist():
            if not info.filename.startswith("files/") or info.is_dir():
                continue
            dest = (staging / info.filename[6:]).resolve()
            if base not in dest.parents:
                raise BackupError("The backup contains an unsafe file path")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(dest, "wb") as out:
                while chunk := src.read(1 << 20):
                    unpacked[0] += len(chunk)
                    if unpacked[0] > MAX_UNPACKED:
                        raise BackupError("The backup is too large to restore")
                    out.write(chunk)
            n += 1
        return staging, n
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _activate_staged_files(staging: Path, slug: str) -> None:
    root = storage_root(slug)
    if root.exists():  # files that are never in backups stay where they are
        for keep in SKIP_FILES:
            if (root / keep).exists() and not (staging / keep).exists():
                shutil.move(str(root / keep), staging / keep)
        old = root.with_name(f".{slug}-old-{uuid.uuid4().hex[:6]}")
        root.rename(old)
        try:
            staging.rename(root)
        except BaseException:
            if old.exists() and not root.exists():
                old.rename(root)
            raise
        shutil.rmtree(old, ignore_errors=True)
    else:
        staging.rename(root)


def _restore_files(zf: zipfile.ZipFile, slug: str, unpacked=None) -> int:
    staging, n = _stage_files(zf, slug, unpacked)
    try:
        _activate_staged_files(staging, slug)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return n


# ------------------------------------------------------------------ background jobs
def start_job(kind: str, target, *args, slug: str = "", **kw) -> str:
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "kind": kind, "slug": slug, "status": "running", "log": [], "result": None, "error": "",
           "started": time.time()}
    JOBS[jid] = job

    def say(msg):
        job["log"].append(msg)

    def run():
        try:
            job["result"] = target(*args, progress=say, **kw)
            job["status"] = "done"
        except BackupError as e:
            job["status"], job["error"] = "failed", str(e)
        except Exception as e:  # noqa: BLE001
            log.exception("backup job failed")
            job["status"], job["error"] = "failed", f"{type(e).__name__}: {e}"
    import contextvars
    threading.Thread(target=contextvars.copy_context().run, args=(run,), daemon=True, name=f"backup-{kind}").start()
    for old in [k for k, v in JOBS.items() if time.time() - v["started"] > 86400]:
        JOBS.pop(old, None)
    return jid


# ------------------------------------------------------------------ schedule
def last_due(s: dict, now: datetime) -> datetime | None:
    """The most recent scheduled backup time at or before `now` (local, naive), or None when off."""
    sched = s.get("backup_schedule") or "off"
    if sched not in SCHEDULES or sched == "off":
        return None
    hour = min(max(int(s.get("backup_hour") or 1), 0), 23)
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if sched == "daily":
        return at if at <= now else at - timedelta(days=1)
    if sched == "weekly":
        wd = min(max(int(s.get("backup_weekday") or 6), 0), 6)
        at -= timedelta(days=(at.weekday() - wd) % 7)
        return at if at <= now else at - timedelta(days=7)
    day = min(max(int(s.get("backup_monthday") or 1), 1), 31)

    def in_month(y, mth):
        return at.replace(year=y, month=mth, day=min(day, calendar.monthrange(y, mth)[1]))
    cand = in_month(now.year, now.month)
    if cand > now:
        y, mth = (now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)
        cand = in_month(y, mth)
    return cand


def local_now(s: dict) -> datetime:
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(s.get("timezone") or config.TZ)
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("UTC")
    return datetime.now(tz).replace(tzinfo=None)


def scheduled_job():
    from . import ledger
    with ledger.acting_as("System (scheduled backup)"):
        _scheduled_job()


def _scheduled_job():
    """Hourly: make each company's scheduled backup when one is due, then prune old scheduled backups."""
    from ..db import SystemSession, company_session
    from ..services.common import get_settings, set_setting
    from ..system_models import Company
    sdb = SystemSession()
    try:
        companies = [(c.db_key, c.slug, c.name) for c in sdb.query(Company).filter(Company.active.is_(True))]
    finally:
        sdb.close()
    for db_key, slug, name in companies:
        db = company_session(db_key, slug)
        try:
            s = get_settings(db)
            now = local_now(s)
            due = last_due(s, now)
            if due is None:
                continue
            last = s.get("backup_last_scheduled") or ""
            if last and datetime.fromisoformat(last) >= due:
                continue
            create(db_key, slug, name, kind="scheduled", by="schedule", password=company_password(s))
            set_setting(db, "backup_last_scheduled", now.isoformat(timespec="minutes"))
            db.commit()
            prune(slug, int(s.get("backup_keep") or 14))
        except Exception:  # noqa: BLE001 — one company's failure never stops the others
            db.rollback()
            log.exception("scheduled backup failed for %s", name)
        finally:
            db.close()


def describe_schedule(s: dict) -> str:
    sched = s.get("backup_schedule") or "off"
    if sched == "off":
        return "Off"
    hour = int(s.get("backup_hour") or 1)
    when = datetime(2000, 1, 1, hour).strftime("%I %p").lstrip("0").lower()
    if sched == "daily":
        return f"Every day at {when}"
    if sched == "weekly":
        return f"Every {calendar.day_name[int(s.get('backup_weekday') or 6)]} at {when}"
    day = int(s.get("backup_monthday") or 1)
    suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"Monthly on the {day}{suffix}{' (or the last day)' if day > 28 else ''} at {when}"


def db_counts(db) -> dict:
    return {t.name: db.execute(select(func.count()).select_from(t)).scalar() for t in Base.metadata.sorted_tables}


# ------------------------------------------------------------------ the two kinds of restore
def restore_over(path: Path, db_key: str, slug: str, company_name: str, by: str, progress=None,
                 password: str | None = None, safety_password: str | None = None) -> dict:
    """Restore into an existing company: save its current data as a 'before restore' backup, then replace it."""
    from ..db import company_session
    from .common import audit
    say = progress or (lambda msg: None)
    with plain(path, password) as zpath:  # a wrong password fails here, before anything is touched
        if zpath != path:
            say("Unlocked the backup")
        say("Saving a backup of the current data first…")
        safety = create(db_key, slug, company_name, kind="pre-restore", by=by, password=safety_password)
        say(f"Saved {safety.name}")
        res = restore(zpath, db_key, slug, by=by, progress=say)
    db = company_session(db_key, slug)
    try:
        m = res["manifest"]
        audit(db, by, "backup.restore", "company", slug,
              f"from {path.name} (made {m.get('created_at')} by LoanServ {m.get('app_version')}); "
              f"previous data saved as {safety.name}")
        db.commit()
    finally:
        db.close()
    res["safety"] = safety.name
    say("Done")
    return res


def restore_new(path: Path, name: str, user_id: int, by: str, progress=None, password: str | None = None) -> dict:
    """Create a new company from a backup (e.g. when moving to another server)."""
    from ..companies import create_company
    from ..db import SystemSession, company_session
    from ..system_models import Membership
    from .common import audit
    say = progress or (lambda msg: None)
    with plain(path, password):  # check the password before creating anything
        pass
    sdb = SystemSession()
    try:
        comp = create_company(sdb, name)
        sdb.add(Membership(user_id=user_id, company_id=comp.id, role="admin"))
        sdb.commit()
        cid, db_key, slug = comp.id, comp.db_key, comp.slug
    finally:
        sdb.close()
    say(f"Created company {name}")
    try:
        res = restore(path, db_key, slug, by=by, progress=say, password=password)
    except BaseException:
        _drop_company(cid, db_key, slug)
        raise
    db = company_session(db_key, slug)
    try:
        audit(db, by, "backup.restore", "company", slug, f"new company from {path.name}")
        db.commit()
    finally:
        db.close()
    res["new_company"] = {"name": name, "slug": slug}
    say("Done")
    return res


def _drop_company(cid: int, db_key: str, slug: str):
    """Undo a failed 'restore as new company': remove the company, its database and its files."""
    from .. import db as dbmod
    from ..db import SystemSession, is_postgres, safe_key
    from ..system_models import Company, Membership
    try:
        sdb = SystemSession()
        try:
            sdb.query(Membership).filter(Membership.company_id == cid).delete()
            comp = sdb.get(Company, cid)
            if comp:
                sdb.delete(comp)
            sdb.commit()
        finally:
            sdb.close()
        with dbmod._lock:
            eng = dbmod._engines.pop(db_key, None)
            dbmod._makers.pop(db_key, None)
        if eng is not None:
            if is_postgres():
                with eng.begin() as conn:
                    conn.execute(text(f'DROP SCHEMA IF EXISTS "co_{safe_key(db_key)}" CASCADE'))
            eng.dispose()
        if not is_postgres():
            base_db = config.COMPANIES_DIR / f"{safe_key(db_key)}.db"
            for suffix in ("", "-wal", "-shm"):
                Path(str(base_db) + suffix).unlink(missing_ok=True)
        shutil.rmtree(storage_root(slug), ignore_errors=True)
    except Exception:  # noqa: BLE001
        log.exception("could not clean up company %s after a failed restore", slug)


def company_password(s: dict) -> str | None:
    """This company's backup password (kept encrypted with the server's key), or None."""
    enc = s.get("backup_password_enc") or ""
    if not enc:
        return None
    from ..security import decrypt
    try:
        return decrypt(enc)
    except Exception:  # noqa: BLE001 — a different server key: treat as no password, and say so on the page
        log.warning("backup password can't be read with this server's key")
        return None
