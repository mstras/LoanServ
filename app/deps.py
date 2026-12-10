from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .db import SystemSession, current_company, get_db, resolve_company
from .models import Borrower
from .system_models import Company, User
from .templating import templates


class LoginRequired(Exception):
    def __init__(self, portal=False):
        self.portal = portal


class Forbidden(Exception):
    pass


def user_companies(sdb, user: User) -> list[tuple[Company, str]]:
    if user.is_superadmin:
        roles = {m.company_id: m.role for m in user.memberships}
        return [(c, roles.get(c.id, "admin")) for c in
                sdb.query(Company).filter(Company.active.is_(True)).order_by(Company.name)]
    return sorted([(m.company, m.role) for m in user.memberships if m.company.active], key=lambda x: x[0].name.lower())


def current_user(request: Request) -> User:
    uid = request.session.get("uid")
    sdb = SystemSession()
    try:
        user = sdb.get(User, uid) if uid else None
        if not user or not user.active:
            raise LoginRequired()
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
    if request.method == "POST" and role == "readonly":
        raise Forbidden()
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


def portal_borrower(request: Request, db=Depends(get_db)) -> Borrower:
    from .services.common import get_settings
    if get_settings(db).get("portal_enabled") != "1":
        raise HTTPException(404)
    bid = request.session.get("borrower_id")
    b = db.get(Borrower, bid) if bid and bid in (request.session.get("borrower_ids") or [bid]) else None
    if not b or not b.portal_password_hash:  # access removed -> signed out right away
        raise LoginRequired(portal=True)
    return b


def portal_investor(request: Request, db=Depends(get_db)):
    from .models import Investor
    from .services.common import get_settings
    if get_settings(db).get("investor_portal_enabled") != "1":
        raise HTTPException(404)
    iid = request.session.get("investor_id")
    i = db.get(Investor, iid) if iid and iid in (request.session.get("investor_ids") or [iid]) else None
    if not i or not i.portal_password_hash:
        raise LoginRequired(portal="investor")
    return i


def flash(request: Request, msg: str, kind: str = "ok"):
    request.session.setdefault("flash", []).append([kind, msg])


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
        raise ValueError(f"'{v}' is not a number")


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
