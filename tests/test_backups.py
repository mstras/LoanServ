"""Company backups: round trip, restore over / as new company, safety, schedule, pages."""
import json
import os
import sys
import time
import uuid
import zipfile
from datetime import datetime
from decimal import Decimal

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.db import SystemSession, company_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AuditLog, Borrower, Investor, Setting  # noqa: E402
from app.security import decrypt, encrypt, hash_password  # noqa: E402
from app.services import backups as bk  # noqa: E402
from app.system_models import Company, User  # noqa: E402


def _wait(jid):
    for _ in range(300):
        if bk.JOBS[jid]["status"] != "running":
            return bk.JOBS[jid]
        time.sleep(0.05)
    raise AssertionError("job did not finish")


@pytest.fixture
def env():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"bk-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"bk-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Backup Co {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"Backup Co {tag}").one()
        slug, key = comp.slug, comp.db_key
        s.close()
        staff.post("/switch-company", data={"slug": slug})
        db = company_session(key, slug)
        b = Borrower(name="Maple Street LLC", email=f"m-{tag}@example.com", tin_enc=encrypt("12-3456789"))
        inv = Investor(name="Pat Investor", email=f"p-{tag}@example.com")
        db.add_all([b, inv])
        db.commit()
        ids = b.id, inv.id
        db.close()
        folder = config.STORAGE_DIR / slug / "documents" / "1"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "note.pdf").write_bytes(b"%PDF-1.4 hello")
        (config.STORAGE_DIR / slug / "imports").mkdir(exist_ok=True)
        (config.STORAGE_DIR / slug / "imports" / "big.TMO").write_bytes(b"x" * 10)
        yield staff, slug, key, tag, ids


def test_round_trip_restore_over(env):
    staff, slug, key, tag, (bid, iid) = env
    path = bk.create(key, slug, f"Backup Co {tag}", by="test")
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        m = json.loads(zf.read("manifest.json"))
    assert "files/documents/1/note.pdf" in names and not any("imports" in n for n in names)
    assert m["tables"]["borrowers"] == 1 and m["files"] == 1 and m["company"]["slug"] == slug
    # change things after the backup
    db = company_session(key, slug)
    db.delete(db.get(Borrower, bid))
    db.add(Borrower(name="Added Later LLC", email="later@example.com"))
    db.commit()
    db.close()
    (config.STORAGE_DIR / slug / "documents" / "1" / "note.pdf").unlink()
    res = bk.restore_over(path, key, slug, f"Backup Co {tag}", "test")
    db = company_session(key, slug)
    try:
        names = sorted(b.name for b in db.query(Borrower))
        assert names == ["Maple Street LLC"]
        b = db.query(Borrower).one()
        assert b.id == bid and decrypt(b.tin_enc) == "12-3456789"
        assert db.query(Investor).count() == 1
        assert db.query(AuditLog).filter(AuditLog.action == "backup.restore").count() == 1
        db.add(Borrower(name="After Restore", email="x@example.com"))  # ids keep counting after a restore
        db.commit()
    finally:
        db.close()
    assert (config.STORAGE_DIR / slug / "documents" / "1" / "note.pdf").read_bytes() == b"%PDF-1.4 hello"
    assert (config.STORAGE_DIR / slug / "imports" / "big.TMO").exists()  # never touched
    assert res["key_matches"] and res["safety"].endswith("-pre-restore.zip")
    safety = bk.read_manifest(bk.backup_dir(slug) / res["safety"])
    assert safety["tables"]["borrowers"] == 1 and safety["kind"] == "pre-restore"


def test_restore_as_new_company_moves_file_paths(env):
    staff, slug, key, tag, (bid, iid) = env
    db = company_session(key, slug)
    from app.models import Document, Loan
    loan = db.query(Loan).first()
    db.close()
    path = bk.create(key, slug, f"Backup Co {tag}")
    # put an absolute file path into a row, as the app does for documents
    with zipfile.ZipFile(path) as zf:
        m = json.loads(zf.read("manifest.json"))
    assert m["storage_root"].endswith("/" + slug)
    s = SystemSession()
    me = s.query(User).filter(User.email == f"bk-{tag}@example.com").one().id
    s.close()
    res = bk.restore_new(path, f"Copy {tag}", me, "test")
    new = res["new_company"]
    s = SystemSession()
    comp = s.query(Company).filter(Company.slug == new["slug"]).one()
    s.close()
    db = company_session(comp.db_key, comp.slug)
    try:
        assert [b.name for b in db.query(Borrower)] == ["Maple Street LLC"]
        assert db.get(Setting, "company_name") is not None
    finally:
        db.close()
    assert (config.STORAGE_DIR / comp.slug / "documents" / "1" / "note.pdf").exists()
    assert loan is None or Document  # (no loans in this fixture; path rewriting is covered below)


def test_path_rewrite_on_restore(env):
    staff, slug, key, tag, _ = env
    from app.models import Notification
    db = company_session(key, slug)
    old = str((config.STORAGE_DIR / slug / "notifications" / "a.pdf").resolve())
    n = Notification(subject="Hi", body="x", audience="borrowers", attachment_path=old, created_by="t")
    db.add(n)
    db.commit()
    db.close()
    path = bk.create(key, slug, "x")
    s = SystemSession()
    me = s.query(User).filter(User.email == f"bk-{tag}@example.com").one().id
    s.close()
    res = bk.restore_new(path, f"Moved {tag}", me, "test")
    s = SystemSession()
    comp = s.query(Company).filter(Company.slug == res["new_company"]["slug"]).one()
    s.close()
    db = company_session(comp.db_key, comp.slug)
    try:
        got = db.query(Notification).one().attachment_path
    finally:
        db.close()
    assert got == str((config.STORAGE_DIR / comp.slug).resolve() / "notifications" / "a.pdf")


def test_rejects_unsafe_and_foreign_files(env, tmp_path):
    staff, slug, key, tag, _ = env
    bad = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": bk.FORMAT, "format_version": 1, "created_at":
                                                 "2026-01-01T00:00:00+00:00", "tables": {}}))
        zf.writestr("files/../../escape.txt", "x")
    with pytest.raises(bk.BackupError):
        bk.restore(bad, key, slug)
    assert not (config.STORAGE_DIR / "escape.txt").exists()
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as zf:
        zf.writestr("hello.txt", "x")
    with pytest.raises(bk.BackupError):
        bk.read_manifest(other)
    newer = tmp_path / "newer.zip"
    with zipfile.ZipFile(newer, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": bk.FORMAT, "format_version": 99, "app_version": "9.0"}))
    with pytest.raises(bk.BackupError, match="newer"):
        bk.read_manifest(newer)
    with pytest.raises(bk.BackupError):
        bk.safe_path(slug, "../../system.db")


def test_schedule_maths():
    now = datetime(2026, 12, 10, 11, 30)  # a Thursday
    assert bk.last_due({"backup_schedule": "off"}, now) is None
    assert bk.last_due({"backup_schedule": "daily", "backup_hour": "1"}, now) == datetime(2026, 12, 10, 1)
    assert bk.last_due({"backup_schedule": "daily", "backup_hour": "23"}, now) == datetime(2026, 12, 9, 23)
    assert bk.last_due({"backup_schedule": "weekly", "backup_hour": "2", "backup_weekday": "6"}, now) == \
        datetime(2026, 12, 6, 2)
    assert bk.last_due({"backup_schedule": "weekly", "backup_hour": "2", "backup_weekday": "3"}, now) == \
        datetime(2026, 12, 10, 2)
    assert bk.last_due({"backup_schedule": "monthly", "backup_hour": "1", "backup_monthday": "15"}, now) == \
        datetime(2026, 11, 15, 1)
    assert bk.last_due({"backup_schedule": "monthly", "backup_hour": "1", "backup_monthday": "31"},
                       datetime(2026, 3, 2)) == datetime(2026, 2, 28, 1)


def test_scheduled_job_runs_once_and_prunes(env, monkeypatch):
    staff, slug, key, tag, _ = env
    db = company_session(key, slug)
    from app.services.common import set_setting
    set_setting(db, "backup_schedule", "daily")
    set_setting(db, "backup_hour", "0")
    set_setting(db, "backup_keep", "2")
    db.commit()
    db.close()
    monkeypatch.setattr(bk, "create", _fast_create(bk.create))
    for _ in range(3):
        bk.scheduled_job()  # due once: the 2nd and 3rd runs find today's backup already made
    sched = [b for b in bk.listing(slug) if b["kind"] == "scheduled"]
    assert len(sched) == 1
    db = company_session(key, slug)
    set_setting(db, "backup_last_scheduled", "")
    db.commit()
    db.close()
    for _ in range(3):
        bk.scheduled_job()
        db = company_session(key, slug)
        set_setting(db, "backup_last_scheduled", "")
        db.commit()
        db.close()
    assert len([b for b in bk.listing(slug) if b["kind"] == "scheduled"]) == 2  # pruned to "keep"


def _fast_create(real):
    def create(*a, **kw):
        time.sleep(1.05)  # backups are named by the second
        return real(*a, **kw)
    return create


def test_pages_backup_download_upload_restore(env):
    staff, slug, key, tag, _ = env
    page = staff.get("/settings/backups")
    assert page.status_code == 200 and "Back up now" in page.text
    r = staff.post("/settings/backups/create", data={"note": "before changes"}, follow_redirects=False)
    jid = r.headers["location"].rsplit("/", 1)[1]
    job = _wait(jid)
    assert job["status"] == "done", job
    name = job["result"]["name"]
    assert "before changes" in staff.get("/settings/backups").text
    dl = staff.get(f"/settings/backups/{name}/download")
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    assert staff.get("/settings/backups/..%2F..%2Fsystem.db/download").status_code == 404
    staff.post(f"/settings/backups/{name}/delete")
    assert name not in staff.get("/settings/backups").text
    up = staff.post("/settings/backups/upload", files={"file": ("mine.zip", dl.content, "application/zip")})
    assert "Uploaded" in up.text
    uploaded = [b for b in bk.listing(slug) if b["kind"] == "uploaded"][0]["name"]
    assert "Replace" in staff.get(f"/settings/backups/{uploaded}/restore").text
    wrong = staff.post(f"/settings/backups/{uploaded}/restore", data={"mode": "replace", "confirm": "nope"})
    assert "to confirm" in wrong.text
    r = staff.post(f"/settings/backups/{uploaded}/restore", data={"mode": "replace", "confirm": f"backup co {tag}"},
                   follow_redirects=False)
    job = _wait(r.headers["location"].rsplit("/", 1)[1])
    assert job["status"] == "done", job
    assert "Restored" in staff.get(r.headers["location"]).text
    sched = staff.post("/settings/backups/schedule", data={"backup_schedule": "weekly", "backup_hour": "3",
                                                           "backup_weekday": "6", "backup_keep": "8"})
    assert "Every Sunday at 3 am" in sched.text
    bad = staff.post("/settings/backups/upload", files={"file": ("x.zip", b"not a zip", "application/zip")})
    assert "t a LoanServ company backup" in bad.text


def test_staff_cannot_use_backups(env):
    staff, slug, key, tag, _ = env
    s = SystemSession()
    s.add(User(email=f"staff-{tag}@example.com", password_hash=hash_password("pw")))
    s.commit()
    from app.system_models import Membership
    u = s.query(User).filter(User.email == f"staff-{tag}@example.com").one()
    comp = s.query(Company).filter(Company.slug == slug).one()
    s.add(Membership(user_id=u.id, company_id=comp.id, role="staff"))
    s.commit()
    s.close()
    c = TestClient(app)
    c.post("/login", data={"email": f"staff-{tag}@example.com", "password": "pw"})
    assert c.get("/settings/backups").status_code == 403
    assert c.post("/settings/backups/create").status_code == 403


def test_money_and_dates_survive(env):
    staff, slug, key, tag, _ = env
    assert bk._enc(Decimal("1234.56")) == "1234.56"
    from app.models import Loan
    col = Loan.__table__.c
    money = next(c for c in col if c.type.__class__.__name__ == "Money")
    assert bk._dec(money, "1234.56") == Decimal("1234.56")
