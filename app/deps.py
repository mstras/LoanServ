import json
import re
import secrets
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .db import SystemSession, current_company, get_db, resolve_company
from .models import Borrower
from .services import staff_auth
from .services.staff_auth import pw_version  # noqa: F401 — also imported from here
from .system_models import Company, User
from .templating import templates


class LoginRequired(Exception):
    def __init__(self, portal=False):
        self.portal = portal


class Forbidden(Exception):
    pass


def user_companies(sdb, user: User) -> list[tuple[Company, str]]:
    if user.is_superadmin:
        return [(c, "admin") for c in
                sdb.query(Company).filter(Company.active.is_(True)).order_by(Company.name)]
    return sorted([(m.company, m.role) for m in user.memberships if m.company.active], key=lambda x: x[0].name.lower())


def signed_in(request: Request) -> User:
    """The staff user behind this request, whatever their role. Most pages use current_user instead."""
    sdb = SystemSession()
    try:
        user, ses = staff_auth.find_session(request, sdb)
        if not user:
            staff_auth.forget(request)
            raise LoginRequired()
        request.state.staff_session = ses
        comp = getattr(request.state, "company", None)
        if comp is None:
            resolve_company(request)
            comp = request.state.company
        companies = user_companies(sdb, user)
        role = next((r for c, r in companies if c.id == comp.id), None)
        if role is None:  # selected company no longer allowed: fall back to the first allowed one
            if not companies:
                raise LoginRequired()
            request.session["company"] = companies[0][0].slug
            raise SwitchedCompany()
        user.role = role
        user.company_list = companies
        request.state.user = user
        request.state.role = role
    finally:
        sdb.close()
    return user


def current_user(request: Request, user: User = Depends(signed_in)) -> User:
    if request.method not in ("GET", "HEAD", "OPTIONS") and user.role == "readonly":
        raise Forbidden()
    return user


class ConfirmRequired(Exception):
    """A sensitive action needs the password (and two-factor code) typed again first."""
    def __init__(self, fields: list[tuple[str, str]] | None = None, error: str = ""):
        self.fields, self.error = fields or [], error


async def confirm_identity(request: Request, user: User = Depends(current_user)) -> User:
    """For sensitive actions: continue if the password was typed in the last few minutes, otherwise ask for it.

    A form that needs confirming comes back with its values kept and a password box (see confirm.html); sending that
    again reaches the same route, and the password is checked here. Use as a dependency, or await it inside a route."""
    ses = request.state.staff_session
    if request.method in ("GET", "HEAD"):
        if not staff_auth.recently_confirmed(ses):
            raise ConfirmRequired()
        return user
    f = await request.form()
    if staff_auth.recently_confirmed(ses):
        return user
    fields = [(k, v) for k, v in f.multi_items() if isinstance(v, str) and not k.startswith("_confirm_")]
    if "_confirm_password" not in f:
        raise ConfirmRequired(fields)
    sdb = SystemSession()
    try:
        u, s = staff_auth.find_session(request, sdb)
        if not u:
            raise LoginRequired()
        error = staff_auth.confirm(request, sdb, u, s, f.get("_confirm_password") or "", f.get("_confirm_code") or "")
    finally:
        sdb.close()
    if error:
        raise ConfirmRequired(fields, error)
    request.state.staff_session = s
    return user


class SwitchedCompany(Exception):
    pass


def admin_only(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise Forbidden()
    return user


def superadmin_only(user: User = Depends(current_user)) -> User:
    if not user.is_superadmin:
        raise Forbidden()
    return user


def confirmed_admin(user: User = Depends(admin_only), _=Depends(confirm_identity)) -> User:
    return user


def confirmed_superadmin(user: User = Depends(superadmin_only), _=Depends(confirm_identity)) -> User:
    return user


def portal_borrower(request: Request, db=Depends(get_db)) -> Borrower:
    from .services.common import get_settings
    if get_settings(db).get("portal_enabled") != "1":
        raise HTTPException(404)
    sess_co = request.session.get("borrower_session_company")
    if not sess_co or sess_co != current_company.get():
        raise LoginRequired(portal=True)
    bid = request.session.get("borrower_id")
    b = db.get(Borrower, bid) if bid and bid in (request.session.get("borrower_ids") or [bid]) else None
    if not b or not b.portal_password_hash:  # access removed -> signed out right away
        raise LoginRequired(portal=True)
    bpwv = request.session.get("borrower_pwv")
    if not bpwv or bpwv != pw_version(b.portal_password_hash):
        raise LoginRequired(portal=True)
    return b


def portal_investor(request: Request, db=Depends(get_db)):
    from .models import Investor
    from .services.common import get_settings
    if get_settings(db).get("investor_portal_enabled") != "1":
        raise HTTPException(404)
    sess_co = request.session.get("investor_session_company")
    if not sess_co or sess_co != current_company.get():
        raise LoginRequired(portal="investor")
    iid = request.session.get("investor_id")
    i = db.get(Investor, iid) if iid and iid in (request.session.get("investor_ids") or [iid]) else None
    if not i or not i.portal_password_hash:
        raise LoginRequired(portal="investor")
    ipwv = request.session.get("investor_pwv")
    if not ipwv or ipwv != pw_version(i.portal_password_hash):
        raise LoginRequired(portal="investor")
    return i


class FieldError(ValueError):
    """A problem with one form field: shown next to that field."""
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


_SENSITIVE = re.compile(r"pass|account|routing|\btin|tin_|ssn|token|secret|card|code", re.I)


def send_back(request: Request, form, errors: dict, to: str, summary: str | None = None):
    """Return to a form with its typed values and a message under each field that needs fixing.

    Passwords, bank account and routing numbers, tax IDs and codes are never kept (the session is a signed cookie,
    not an encrypted one), so those are typed again."""
    values: dict[str, list[str]] = {}
    for k, v in form.multi_items():
        if isinstance(v, str) and not _SENSITIVE.search(k) and len(v) <= 2000:
            values.setdefault(k, []).append(v)
    state = {"values": values, "errors": {k: str(v) for k, v in errors.items()}}
    if len(json.dumps(state)) > 2500:  # keep the cookie small: the messages matter more than the values
        state["values"] = {}
    request.session["form_state"] = state
    n = len([k for k in errors if k])
    if errors or summary:
        flash(request, summary or ("Please fix the highlighted field." if n == 1 else
                                   "Please fix the highlighted fields." if n else str(next(iter(errors.values())))),
              "err")
    return redirect(to)


def flash(request: Request, msg: str, kind: str = "ok", details: list[str] | None = None):
    """A message for the next page. `details` go in a folded list under it."""
    msg = str(msg).strip()
    if msg:  # sentence case and a closing period, also for messages that end with an error passed in
        msg = msg[0].upper() + msg[1:]
        if not msg.endswith((".", "?", "!", "…")):
            msg += "."
    item = [kind, msg]
    if details:
        item.append([str(d) for d in details[:50]])
    request.session.setdefault("flash", []).append(item)


def group_problems(problems: list[str], limit: int = 5) -> list[str]:
    """'HL-1: SMTP not configured', 'HL-2: SMTP not configured' → 'SMTP not configured: HL-1, HL-2'."""
    groups: dict[str, list[str]] = {}
    for p in problems:
        who, sep, why = str(p).partition(": ")
        key, who = (why, who) if sep else (str(p), "")
        groups.setdefault(key, []).append(who)
    out = []
    for why, whos in groups.items():
        whos = [w for w in whos if w]
        if not whos:
            out.append(why)
            continue
        shown = ", ".join(whos[:limit]) + (f" and {len(whos) - limit} more" if len(whos) > limit else "")
        out.append(f"{why[:1].upper()}{why[1:]}: {shown}")
    return out


def _open_requests(request: Request) -> int:
    db = getattr(request.state, "db", None)
    if db is None or getattr(request.state, "user", None) is None:
        return 0
    try:
        from .services.requests import open_count
        return open_count(db)
    except Exception:  # noqa: BLE001 — a count must never break a page
        return 0


def _branding(request: Request) -> dict:
    """Logo for the company this page belongs to (staff or portal). Sign-in pages without a company use the only
    active company, if there is just one."""
    from .services import branding
    try:
        db = getattr(request.state, "db", None)
        if db is not None:
            from .services.common import get_settings
            return branding.context(current_company.get(), get_settings(db))
        from .db import SystemSession, company_session
        from .system_models import Company
        sdb = SystemSession()
        try:
            actives = sdb.query(Company).filter(Company.active.is_(True)).all()
        finally:
            sdb.close()
        if len(actives) == 1:
            c = actives[0]
            prev = current_company.get()
            cdb = company_session(c.db_key, c.slug)
            try:
                from .services.common import get_settings
                return branding.context(c.slug, get_settings(cdb))
            finally:
                cdb.close()
                current_company.set(prev)
    except Exception:  # noqa: BLE001 — branding must never break a page
        pass
    return branding.context(None, None)


def _pwa_manifest(request: Request) -> str:
    from .routers.pwa import manifest_url
    path = request.url.path
    key = "investor_company" if path.startswith("/investor") else "portal_company"
    slug = request.query_params.get("c") or request.session.get(key) or current_company.get()
    return manifest_url(path, slug)


def _set_display_tz(request: Request):
    db = getattr(request.state, "db", None)
    if db is None:
        return
    try:
        from .services.common import get_settings
        from .templating import display_tz
        display_tz.set(get_settings(db).get("timezone") or None)
    except Exception:  # noqa: BLE001
        pass


def render(request: Request, name: str, **ctx):
    msgs = request.session.pop("flash", [])
    csrf_token = request.session.get("csrf")
    if not csrf_token:
        csrf_token = secrets.token_urlsafe(24)
        request.session["csrf"] = csrf_token
    ctx.setdefault("csrf_token", csrf_token)
    ctx.setdefault("form_state", request.session.pop("form_state", None))
    ctx.setdefault("open_requests", _open_requests(request))
    ctx.setdefault("brand", _branding(request))
    ctx.setdefault("pwa_manifest", _pwa_manifest(request))
    if ctx["pwa_manifest"] != "/manifest.webmanifest":
        ctx.setdefault("pwa_title", (ctx.get("s") or {}).get("company_name") or "Portal")
    _set_display_tz(request)
    return templates.TemplateResponse(request, name, {"flashes": msgs, "user": getattr(request.state, "user", None),
                                                      "company": getattr(request.state, "company", None),
                                                      **ctx})


def redirect(url: str):
    return RedirectResponse(url, status_code=303)


def safe_redirect_url(url: str | None, fallback: str = "/", request: Request | None = None) -> str:
    """Only allow same-origin relative redirects (blocks external URLs, //host, and /\\host)."""
    if not url:
        return fallback
    url = url.strip()
    if request is not None and (url.startswith("http://") or url.startswith("https://")):
        p = urlparse(url)
        if p.netloc == request.url.netloc:
            url = p.path + (f"?{p.query}" if p.query else "")
        else:
            return fallback
    if not url.startswith("/") or url.startswith("//") or url.startswith("/\\"):
        return fallback
    return url


# form parsing helpers
def fdec(v, default="0") -> Decimal:
    v = (v or "").replace(",", "").replace("$", "").strip()
    try:
        return Decimal(v or default)
    except InvalidOperation:
        raise ValueError(f"'{v}' is not a number.")


def fpct(v, default="0") -> Decimal:
    """Percent entered as 10.5 -> 0.105"""
    return fdec((v or "").replace("%", ""), default) / 100


def fdate(v, default: date | None = None) -> date | None:
    v = (v or "").strip()
    if not v:
        return default
    return date.fromisoformat(v)


def fint(v, default=0) -> int:
    v = (v or "").strip()
    return int(v) if v else default
