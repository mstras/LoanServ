from contextlib import asynccontextmanager
import hmac
import logging
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.sessions import SessionMiddleware

from . import __version__, config
from .db import NoCompany
from .deps import ConfirmRequired, Forbidden, LoginRequired, SwitchedCompany
from .routers import (account, activity, admin, ach, backups, portal_find, pwa, search, auth, borrowers, branding, dashboard, draws, investor_portal, investors, loans, notifications,
                      portal, reports, requests, settings, statements, trust)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("loanserv")
logging.getLogger("fontTools").setLevel(logging.WARNING)
logging.getLogger("weasyprint").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from .companies import bootstrap
    config.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    bootstrap()
    scheduler = None
    if config.ENABLE_SCHEDULER:
        from .services.jobs import start_scheduler
        scheduler = start_scheduler()
        app.state.scheduler = scheduler
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


class SecurityMiddleware:
    """Pure-ASGI CSRF defense (Sec-Fetch-Site / Origin / Referer + X-CSRF-Token) and security headers."""

    _UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        method = scope.get("method", "GET").upper()
        headers = Headers(scope=scope)
        if method in self._UNSAFE:
            host = (headers.get("host") or "").strip().lower()
            sfs = (headers.get("sec-fetch-site") or "").strip().lower()
            origin = (headers.get("origin") or "").strip()
            referer = (headers.get("referer") or "").strip()
            csrf_hdr = headers.get("x-csrf-token")
            blocked = False
            if sfs and sfs not in ("same-origin", "none"):
                blocked = True
            elif origin:
                if origin.lower() == "null" or (host and urlparse(origin).netloc.lower() != host):
                    blocked = True
            elif referer and host and urlparse(referer).netloc.lower() != host:
                blocked = True
            if not blocked and csrf_hdr is not None:
                expected = (scope.get("session") or {}).get("csrf") or ""
                if not expected or not hmac.compare_digest(csrf_hdr, expected):
                    blocked = True
            if blocked:
                resp = HTMLResponse("<h3>Forbidden</h3><p>Cross-site request blocked.</p>", status_code=403)
                self._apply_headers(resp.headers)
                return await resp(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                mh = MutableHeaders(scope=message)
                self._apply_headers(mh)
            await send(message)

        return await self.app(scope, receive, send_with_headers)

    @staticmethod
    def _apply_headers(headers):
        defaults = [
            ("x-frame-options", "DENY"),
            ("x-content-type-options", "nosniff"),
            ("referrer-policy", "same-origin"),
            ("permissions-policy", "camera=(), microphone=(), geolocation=()"),
        ]
        if config.SECURE_COOKIES:
            defaults.append(("strict-transport-security", "max-age=31536000; includeSubDomains"))
        for k, v in defaults:
            if k not in headers:
                headers[k] = v


app = FastAPI(title="LoanServ", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(SecurityMiddleware)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, session_cookie="loanserv",
                   same_site="lax", https_only=config.SECURE_COOKIES, max_age=3600 * max(12, config.SESSION_MAX_HOURS))
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

app.include_router(portal_find.borrower_router)  # before the portals: /portal/find needs no company
app.include_router(portal_find.investor_router)
for r in (pwa, backups, search, activity, auth, account, branding, admin, dashboard, loans, borrowers, ach, draws, investors, statements, trust, reports, settings, portal,
          investor_portal, notifications, requests):
    app.include_router(r.router)


@app.exception_handler(LoginRequired)
async def _login(request: Request, exc: LoginRequired):
    if exc.portal:
        prefix = "/investor" if exc.portal == "investor" else "/portal"
        comp = request.session.get("investor_company" if exc.portal == "investor" else "portal_company")
        return RedirectResponse(f"{prefix}/login" + (f"?c={comp}" if comp else ""), status_code=303)
    return RedirectResponse(f"/login?next={request.url.path}", status_code=303)


@app.exception_handler(ConfirmRequired)
async def _confirm(request: Request, exc: ConfirmRequired):
    from urllib.parse import quote
    here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    if request.method in ("GET", "HEAD"):
        return RedirectResponse(f"/confirm?next={quote(here, safe='')}", status_code=303)
    return account.confirm_page(request, request.state.user, action=here, fields=exc.fields, error=exc.error)


@app.exception_handler(NoCompany)
async def _no_company(request: Request, exc: NoCompany):
    if exc.portal:  # a portal page that doesn't say which company: sign in first, and we'll find it
        prefix = "/investor" if request.url.path.startswith("/investor") else "/portal"
        return RedirectResponse(f"{prefix}/find", status_code=303)
    if not request.session.get("uid"):
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    return RedirectResponse("/admin/companies", status_code=303)


@app.exception_handler(SwitchedCompany)
async def _switched(request: Request, exc):
    return RedirectResponse("/", status_code=303)


@app.exception_handler(Forbidden)
async def _forbidden(request: Request, exc: Forbidden):
    return HTMLResponse("<h3>Forbidden</h3><p>Your role does not allow this action.</p><a href='/'>Back</a>",
                        status_code=403)


@app.exception_handler(loans.ReadOnlyLoan)
async def _readonly(request: Request, exc):
    request.session.setdefault("flash", []).append(["err", "This loan is an archived TMO import and is read-only."])
    return RedirectResponse(f"/loans/{exc.loan_id}", status_code=303)


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": __version__}
