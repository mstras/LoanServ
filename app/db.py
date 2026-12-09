from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import Integer, String, create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.types import TypeDecorator
from starlette.requests import Request

from . import config

CENT = Decimal("0.01")


def money(v) -> Decimal:
    if v is None or v == "":
        return Decimal("0.00")
    return Decimal(str(v)).quantize(CENT, rounding=ROUND_HALF_UP)


class Money(TypeDecorator):
    """Stores Decimal dollars as integer cents (exact, and SUM() works in SQL)."""

    impl = Integer
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return int((money(value) * 100).to_integral_value())

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return (Decimal(value) / 100).quantize(CENT)


class Rate(TypeDecorator):
    """Stores a Decimal rate (e.g. 0.1050) as a string, losslessly."""

    impl = String(24)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else str(Decimal(str(value)))

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(value)


class Base(DeclarativeBase):
    """Tables that live in each company's own database."""


class SystemBase(DeclarativeBase):
    """Tables shared by all companies: users, companies, memberships."""


# ------------------------------------------------------------------ engines
# SQLite (default): /data/system.db plus one file per company in /data/companies/<key>.db
# Postgres (DATABASE_URL=postgresql+...): one database; system tables in schema "loanserv_system",
# each company in its own schema "co_<slug>".
import contextvars  # noqa: E402
import re  # noqa: E402
import threading  # noqa: E402

from sqlalchemy import text  # noqa: E402

current_company: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_company", default=None)
_engines: dict[str, object] = {}
_lock = threading.Lock()


def is_postgres() -> bool:
    return config.DATABASE_URL.startswith("postgres")


def make_engine(url: str | None = None, search_path: str | None = None):
    url = url or config.DATABASE_URL
    if url.startswith("sqlite:///"):
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(eng, "connect")
        def _wal(dbapi_conn, _):  # readers are never blocked by a writer (e.g. pages open during an import)
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()
        return eng
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    args = {"options": f"-csearch_path={search_path}"} if search_path else {}
    return create_engine(url, pool_pre_ping=True, connect_args=args)


def _system_engine():
    if is_postgres():
        boot = create_engine(config.DATABASE_URL, pool_pre_ping=True)
        with boot.begin() as c:
            c.execute(text('CREATE SCHEMA IF NOT EXISTS loanserv_system'))
        boot.dispose()
        return make_engine(search_path="loanserv_system")
    return make_engine(config.SYSTEM_DATABASE_URL)


system_engine = _system_engine()
SystemSession = sessionmaker(bind=system_engine, expire_on_commit=False)


def safe_key(slug: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", slug.lower())[:50]


def company_engine(db_key: str):
    """Engine for a company database, created (with tables) on first use."""
    with _lock:
        eng = _engines.get(db_key)
        if eng is None:
            if is_postgres():
                schema = db_key if db_key == "public" else f"co_{safe_key(db_key)}"
                boot = create_engine(config.DATABASE_URL, pool_pre_ping=True)
                with boot.begin() as c:
                    c.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
                boot.dispose()
                eng = make_engine(search_path=schema)
            else:
                config.COMPANIES_DIR.mkdir(parents=True, exist_ok=True)
                eng = make_engine(f"sqlite:///{config.COMPANIES_DIR / (safe_key(db_key) + '.db')}")
            Base.metadata.create_all(eng)
            _engines[db_key] = eng
        return eng


_makers: dict[str, sessionmaker] = {}


def company_session(db_key: str, slug: str | None = None):
    """Open a session on a company database and mark it as the current company (for file paths/links)."""
    if db_key not in _makers:
        _makers[db_key] = sessionmaker(bind=company_engine(db_key), expire_on_commit=False)
    current_company.set(slug or db_key)
    return _makers[db_key]()


class NoCompany(Exception):
    def __init__(self, portal=False):
        self.portal = portal


def get_sysdb():
    db = SystemSession()
    try:
        yield db
    finally:
        db.close()


def resolve_company(request, portal=False):
    """(db_key, slug) for the request: the staff user's selected company, or the portal borrower's company."""
    from .system_models import Company, Membership, User
    key = "portal_company" if portal else "company"
    slug = request.session.get(key)
    qc = request.query_params.get("c") if portal else None
    if qc and qc != slug:  # a link for another company: switch, and sign the borrower out of the old one
        slug = qc
        request.session.pop("borrower_id", None)
    sdb = SystemSession()
    try:
        comp = sdb.query(Company).filter(Company.slug == slug, Company.active.is_(True)).first() if slug else None
        if comp is None and portal:
            actives = sdb.query(Company).filter(Company.active.is_(True)).all()
            comp = actives[0] if len(actives) == 1 else None
        if comp is None and not portal:
            uid = request.session.get("uid")
            user = sdb.get(User, uid) if uid else None
            if user:
                q = sdb.query(Company).join(Membership).filter(Membership.user_id == user.id, Company.active.is_(True))
                comp = (q.filter(Company.slug == user.last_company).first() if user.last_company else None) or q.first()
                if comp is None and user.is_superadmin:
                    comp = sdb.query(Company).filter(Company.active.is_(True)).first()
        if comp is None:
            raise NoCompany(portal)
        request.session[key] = comp.slug
        request.state.company = comp
        return comp.db_key, comp.slug
    finally:
        sdb.close()


def get_db(request: Request):
    db_key, slug = resolve_company(request, portal=request.url.path.startswith("/portal"))
    db = company_session(db_key, slug)
    try:
        yield db
    finally:
        db.close()
