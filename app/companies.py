"""Creating companies and migrating a v1.0.x single-company install."""
import logging
import re
import shutil
import sqlite3
from pathlib import Path

from . import config
from .db import SystemBase, company_engine, company_session, is_postgres, safe_key, system_engine, SystemSession
from .security import hash_password
from .system_models import Company, Membership, User

log = logging.getLogger("loanserv")
COLORS = ["#7fb3e6", "#7fd6a8", "#f2c46d", "#e69a9a", "#b8a3e8", "#7fd1d6", "#e6b07f"]


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "company"
    return s


def create_company(sdb, name: str, slug: str | None = None, db_key: str | None = None) -> Company:
    base = slug or slugify(name)
    slug = base
    n = 2
    while sdb.query(Company).filter((Company.slug == slug) | (Company.db_key == (db_key or safe_key(slug)))).first():
        slug = f"{base}-{n}"
        n += 1
        db_key = None
    count = sdb.query(Company).count()
    comp = Company(name=name.strip(), slug=slug, db_key=db_key or safe_key(slug), color=COLORS[count % len(COLORS)])
    sdb.add(comp)
    sdb.flush()
    company_engine(comp.db_key)  # creates the database / schema and its tables
    if name:
        from .services.common import set_setting
        db = company_session(comp.db_key, comp.slug)
        try:
            from .models import Setting
            if not db.get(Setting, "company_name"):
                set_setting(db, "company_name", name.strip())
                db.commit()
        finally:
            db.close()
    return comp


def bootstrap():
    """Create system tables; migrate a single-company install; make sure an admin and a company exist."""
    SystemBase.metadata.create_all(system_engine)
    from .db import add_missing_columns, widen_columns
    add_missing_columns(system_engine, SystemBase.metadata)
    widen_columns(system_engine, SystemBase.metadata)
    sdb = SystemSession()
    try:
        if not sdb.query(Company).first():
            _migrate_legacy(sdb)
        if not sdb.query(User).first():
            sdb.add(User(email=config.ADMIN_EMAIL.lower(), name="Administrator",
                         password_hash=hash_password(config.ADMIN_PASSWORD), is_superadmin=True,
                         must_change_password=True))
            sdb.flush()
            log.info("created initial super admin %s", config.ADMIN_EMAIL)
            if config.ADMIN_PASSWORD == "change-me":
                log.warning("SECURITY WARNING: initial admin uses default password 'change-me'; sign in now to replace it.")
        if not sdb.query(Company).first():
            comp = create_company(sdb, "My Company", slug="default")
            for u in sdb.query(User):
                sdb.add(Membership(user_id=u.id, company_id=comp.id, role="admin"))
        sdb.commit()
    finally:
        sdb.close()


def _legacy_users(rows):
    out = []
    for email, name, pw, role, active in rows:
        out.append(dict(email=email, name=name or "", password_hash=pw, role=role or "staff", active=bool(active)))
    return out


def _migrate_legacy(sdb):
    users = []
    name = "My Company"
    if is_postgres():
        from sqlalchemy import create_engine, text
        eng = create_engine(config.DATABASE_URL)
        with eng.connect() as c:
            has = c.execute(text("select to_regclass('public.loans')")).scalar()
            if not has:
                return
            users = _legacy_users(c.execute(text("select email, name, password_hash, role, active from public.users")))
            row = c.execute(text("select value from public.settings where key='company_name'")).first()
            name = row[0] if row else name
        eng.dispose()
        comp = Company(name=name, slug="default", db_key="public")
    else:
        if not config.LEGACY_DB.exists():
            return
        con = sqlite3.connect(config.LEGACY_DB)
        try:
            users = _legacy_users(con.execute("select email, name, password_hash, role, active from users"))
            row = con.execute("select value from settings where key='company_name'").fetchone()
            name = row[0] if row else name
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error as exc:
            log.warning("legacy sqlite migration read warning: %s", exc)
        finally:
            con.close()
        config.COMPANIES_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(config.LEGACY_DB), str(config.COMPANIES_DIR / "default.db"))
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(config.LEGACY_DB) + suffix)
            if sidecar.exists():
                shutil.move(str(sidecar), str(config.COMPANIES_DIR / ("default.db" + suffix)))
        legacy_files = config.STORAGE_DIR
        if legacy_files.exists() and not (legacy_files / "default").exists():
            # keep existing absolute file paths working: leave files where they are
            pass
        comp = Company(name=name, slug="default", db_key="default")
    sdb.add(comp)
    sdb.flush()
    for u in users:
        user = User(email=u["email"].lower(), name=u["name"], password_hash=u["password_hash"],
                    is_superadmin=u["role"] == "admin", active=u["active"])
        sdb.add(user)
        sdb.flush()
        sdb.add(Membership(user_id=user.id, company_id=comp.id, role=u["role"] if u["role"] in ("admin", "staff", "readonly") else "staff"))
    log.info("migrated single-company database to company '%s' with %d users", name, len(users))
