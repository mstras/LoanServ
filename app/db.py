from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import BigInteger, String, create_engine, event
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
    """Stores Decimal dollars as 64-bit integer cents (exact, and SUM() works in SQL)."""

    impl = BigInteger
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
    """Stores a Decimal rate (e.g. 0.1050) or accumulator as a string, losslessly."""

    impl = String(48)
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
_sqlite_immediate: contextvars.ContextVar[bool] = contextvars.ContextVar("sqlite_immediate", default=False)
_READ_SQL_RE = re.compile(r"^\s*(?:SELECT|PRAGMA|EXPLAIN|BEGIN|SAVEPOINT|RELEASE|ROLLBACK|COMMIT)\b", re.I)
_engines: dict[str, object] = {}
_lock = threading.Lock()


@contextmanager
def sqlite_immediate():
    """Force the next SQLite transaction begun in this context to emit BEGIN IMMEDIATE."""
    tok = _sqlite_immediate.set(True)
    try:
        yield
    finally:
        _sqlite_immediate.reset(tok)


def lock_company_write(db):
    """Acquire a transaction-scoped company write lock before reading balances/statuses.

    - PostgreSQL: acquires pg_advisory_xact_lock(hashtext(current_schema())).
    - SQLite: begins the transaction with BEGIN IMMEDIATE (waiting up to busy_timeout=30s)
      so concurrent writers serialize cleanly instead of racing on stale reads or failing
      with SQLITE_BUSY_SNAPSHOT ("database is locked") on deferred read-to-write upgrades.
    """
    bind = db.get_bind()
    if bind is None:
        return
    if bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(current_schema()))"))
        return
    if bind.dialect.name != "sqlite":
        return
    if not db.in_transaction():
        with sqlite_immediate():
            db.connection()
        return
    conn = db.connection()
    if conn.info.get("sqlite_write_locked"):
        return
    # Pure-read deferred transaction (nothing written or pending, not inside a savepoint):
    # close the read snapshot and re-open with BEGIN IMMEDIATE so we wait for any active
    # writer and read fresh committed state.
    if (not conn.info.get("sqlite_has_writes")
            and not db.new and not db.dirty and not db.deleted
            and not db.in_nested_transaction()):
        db.rollback()
        with sqlite_immediate():
            db.connection()


def _install_sqlite_tx_events(eng, wal: bool):
    @event.listens_for(eng, "connect")
    def _on_connect(dbapi_conn, _):
        # Disable pysqlite's implicit BEGIN so SQLAlchemy controls transaction boundaries
        # explicitly (required for BEGIN IMMEDIATE and working SAVEPOINTs / begin_nested()).
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        if wal:  # readers are never blocked by a writer (e.g. pages open during an import)
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=FULL")
            cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    @event.listens_for(eng, "begin")
    def _on_begin(conn):
        immediate = _sqlite_immediate.get()
        conn.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")
        conn.info["sqlite_write_locked"] = immediate
        conn.info["sqlite_has_writes"] = False

    @event.listens_for(eng, "before_cursor_execute")
    def _on_exec(conn, cursor, statement, parameters, context, executemany):
        if conn.in_transaction() and not conn.info.get("sqlite_has_writes"):
            if not _READ_SQL_RE.match(statement or ""):
                conn.info["sqlite_has_writes"] = True

    @event.listens_for(eng, "commit")
    @event.listens_for(eng, "rollback")
    def _on_end(conn):
        conn.info["sqlite_write_locked"] = False
        conn.info["sqlite_has_writes"] = False


def is_postgres() -> bool:
    return config.DATABASE_URL.startswith("postgres")


def make_engine(url: str | None = None, search_path: str | None = None):
    url = url or config.DATABASE_URL
    if url.startswith("sqlite:///"):
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})
        _install_sqlite_tx_events(eng, wal=True)
        return eng
    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"check_same_thread": False})
        _install_sqlite_tx_events(eng, wal=False)
        return eng
    args = {"options": f"-csearch_path={search_path}"} if search_path else {}
    return create_engine(url, pool_pre_ping=True, pool_size=2, max_overflow=3, pool_recycle=1800, connect_args=args)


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


def add_missing_columns(eng, metadata):
    """Additive schema upgrades: add columns that exist in the models but not yet in the database
    (create_all only creates missing tables). Removing or changing columns still needs a real migration."""
    from sqlalchemy import inspect
    with eng.begin() as conn:
        insp = inspect(conn)  # inspect on the same connection: a second checkout would BEGIN inside this transaction
        for table in metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl_type = col.type.compile(dialect=eng.dialect)
                default = ""
                arg = getattr(col.default, "arg", None)
                if isinstance(arg, bool):
                    default = f" DEFAULT {('1' if arg else '0') if eng.dialect.name == 'sqlite' else str(arg).lower()}"
                elif isinstance(arg, Decimal):
                    if "INT" in ddl_type.upper():
                        default = f" DEFAULT {int(money(arg) * 100)}"
                    else:
                        default = f" DEFAULT '{str(arg)}'"
                elif isinstance(arg, (int, float)):
                    default = f" DEFAULT {int(arg) if 'INT' in ddl_type.upper() else arg}"
                elif isinstance(arg, str):
                    default = " DEFAULT '" + arg.replace("'", "''") + "'"
                elif arg is not None and "INT" in ddl_type.upper():
                    default = " DEFAULT 0"  # Money columns default to $0.00
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl_type}{default}'))


def widen_columns(eng, metadata):
    """Postgres only: databases created before 1.4 hold money in INTEGER (max ~$21M in cents) and rates in
    VARCHAR(24). Widen them in place to BIGINT / VARCHAR(48). SQLite needs nothing (its INTEGER is 64-bit
    and it does not enforce VARCHAR lengths)."""
    if eng.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect
    insp = inspect(eng)
    with eng.begin() as conn:
        for table in metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"]: c["type"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                cur = have.get(col.name)
                if cur is None:
                    continue
                if isinstance(col.type, Money) and cur.__class__.__name__.upper() == "INTEGER":
                    conn.execute(text(f'ALTER TABLE {table.name} ALTER COLUMN "{col.name}" TYPE BIGINT'))
                elif isinstance(col.type, Rate) and (getattr(cur, "length", None) or 48) < 48:
                    conn.execute(text(f'ALTER TABLE {table.name} ALTER COLUMN "{col.name}" TYPE VARCHAR(48)'))


def _fill_party_names(eng):
    """Split existing borrower/investor names into the separate name fields (once: only rows with none set)."""
    from sqlalchemy.orm import Session
    from .models import Borrower, Investor
    from .services.parties import guess
    try:
        with Session(eng) as s:
            n = 0
            for cls in (Borrower, Investor):
                for p in s.query(cls).filter(cls.first_name == "", cls.last_name == "", cls.entity_name == ""):
                    guess(p)
                    n += 1
            if n:
                s.commit()
    except Exception:  # noqa: BLE001 — never block startup over this
        import logging
        logging.getLogger("loanserv").exception("could not split party names")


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
            add_missing_columns(eng, Base.metadata)
            widen_columns(eng, Base.metadata)
            _fill_party_names(eng)
            _engines[db_key] = eng
        return eng


_makers: dict[str, sessionmaker] = {}


def company_session(db_key: str, slug: str | None = None):
    """Open a session on a company database and mark it as the current company (for file paths/links)."""
    maker = _makers.get(db_key)
    if maker is None:
        eng = company_engine(db_key)
        with _lock:
            maker = _makers.get(db_key)
            if maker is None:
                maker = sessionmaker(bind=eng, expire_on_commit=False)
                from .services import ledger
                ledger.attach(maker)  # every change is written to the activity ledger
                _makers[db_key] = maker
    current_company.set(slug or db_key)
    return maker()


class NoCompany(Exception):
    def __init__(self, portal=False):
        self.portal = portal


def get_sysdb():
    db = SystemSession()
    try:
        yield db
    finally:
        db.close()


def resolve_company(request, portal=False, key: str | None = None):
    """(db_key, slug) for the request: the staff user's selected company, or the portal borrower's company."""
    from .system_models import Company, Membership, User
    key = key or ("portal_company" if portal else "company")
    slug = request.session.get(key)
    qc = request.query_params.get("c") if portal else None
    if qc and qc != slug:  # a link for another company: switch, and sign the portal user out of the old one
        slug = qc
        kind_key = "investor" if key == "investor_company" else "borrower"
        for sk in (f"{kind_key}_id", f"{kind_key}_ids", f"{kind_key}_session_company"):
            request.session.pop(sk, None)
        pend = request.session.get("pending_2fa")
        if isinstance(pend, dict) and pend.get("kind") == kind_key:
            request.session.pop("pending_2fa", None)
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


def _staff(request: Request) -> tuple[str, int | None]:
    """The signed-in staff user's email, for the activity ledger."""
    uid = request.session.get("uid") if "session" in request.scope else None
    if not uid:
        return "", None
    from .system_models import User
    sdb = SystemSession()
    try:
        u = sdb.get(User, uid)
        return (u.email, u.id) if u else ("", None)
    finally:
        sdb.close()


async def get_db(request: Request):
    """Async on purpose: it runs in the request's own context, so the current-company marker it sets is
    copied into the worker thread that runs the (sync) route — file paths and portal links depend on it."""
    path = request.url.path
    if path.startswith("/investor/") or path == "/investor":
        db_key, slug = resolve_company(request, portal="investor", key="investor_company")
    else:
        db_key, slug = resolve_company(request, portal=path.startswith("/portal"))
    from .services import ledger
    ledger.set_actor(ledger.from_request(request, *_staff(request)))
    db = company_session(db_key, slug)
    request.state.db = db  # lets render() show sidebar counts
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        lock_company_write(db)
    try:
        yield db
    finally:
        db.close()
