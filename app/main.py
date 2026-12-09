import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import __version__, config
from .db import Base, SessionLocal, engine
from .deps import Forbidden, LoginRequired
from .models import User
from .routers import (ach, auth, borrowers, dashboard, draws, investors, loans, portal, reports, settings, statements,
                      trust)
from .security import hash_password

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("loanserv")
logging.getLogger("fontTools").setLevel(logging.WARNING)
logging.getLogger("weasyprint").setLevel(logging.WARNING)

app = FastAPI(title="LoanServ", version=__version__, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, session_cookie="loanserv",
                   same_site="lax", https_only=config.SECURE_COOKIES, max_age=60 * 60 * 12)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

for r in (auth, dashboard, loans, borrowers, ach, draws, investors, statements, trust, reports, settings, portal):
    app.include_router(r.router)


@app.exception_handler(LoginRequired)
async def _login(request: Request, exc: LoginRequired):
    return RedirectResponse("/portal/login" if exc.portal else f"/login?next={request.url.path}", status_code=303)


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


@app.on_event("startup")
def startup():
    config.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        if not db.query(User).first():
            db.add(User(email=config.ADMIN_EMAIL.lower(), name="Administrator",
                        password_hash=hash_password(config.ADMIN_PASSWORD), role="admin"))
            db.commit()
            log.info("created initial admin %s", config.ADMIN_EMAIL)
    finally:
        db.close()
    if config.ENABLE_SCHEDULER:
        from .services.jobs import start_scheduler
        app.state.scheduler = start_scheduler()
