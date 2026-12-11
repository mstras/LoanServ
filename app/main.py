from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import __version__, config
from .db import NoCompany
from .deps import Forbidden, LoginRequired, SwitchedCompany
from .routers import (activity, admin, ach, backups, portal_find, pwa, search, auth, borrowers, branding, dashboard, draws, investor_portal, investors, loans, notifications,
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


app = FastAPI(title="LoanServ", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, session_cookie="loanserv",
                   same_site="lax", https_only=config.SECURE_COOKIES, max_age=60 * 60 * 12)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

app.include_router(portal_find.borrower_router)  # before the portals: /portal/find needs no company
app.include_router(portal_find.investor_router)
for r in (pwa, backups, search, activity, auth, branding, admin, dashboard, loans, borrowers, ach, draws, investors, statements, trust, reports, settings, portal,
          investor_portal, notifications, requests):
    app.include_router(r.router)


@app.exception_handler(LoginRequired)
async def _login(request: Request, exc: LoginRequired):
    if exc.portal:
        prefix = "/investor" if exc.portal == "investor" else "/portal"
        comp = request.session.get("investor_company" if exc.portal == "investor" else "portal_company")
        return RedirectResponse(f"{prefix}/login" + (f"?c={comp}" if comp else ""), status_code=303)
    return RedirectResponse(f"/login?next={request.url.path}", status_code=303)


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
