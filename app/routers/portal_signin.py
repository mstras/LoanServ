"""Sign-in routes shared by the borrower portal (/portal) and the investor portal (/investor)."""
from fastapi import Depends, HTTPException, Request

from .. import config
from ..db import current_company, get_db
from ..deps import flash, redirect, render
from ..services import portal_auth as pa
from ..services.common import get_settings


def add_signin_routes(router, kind: pa.Kind, ctx: dict):
    def page(request, db, name, **extra):
        return render(request, f"portal_auth/{name}.html", s=get_settings(db), kind=kind, **ctx, **extra)

    def enabled(db):
        if get_settings(db).get(kind.enabled_setting) != "1":
            raise HTTPException(404)

    def finish(db, request, people, remember=False):
        pa.start_session(db, request, kind, [p.id for p in people])
        db.commit()
        resp = redirect(f"{kind.prefix}/choose" if len(people) > 1 else kind.prefix)
        if remember:
            resp.set_cookie(pa.remember_cookie_name(kind),
                            pa.remember_value(kind, people[0].email, pw_hash=people[0].portal_password_hash),
                            max_age=pa.REMEMBER_DAYS * 86400, httponly=True, samesite="lax",
                            secure=config.SECURE_COOKIES or request.url.scheme == "https", path=kind.prefix)
        return resp

    @router.get("/login")
    def login_page(request: Request, db=Depends(get_db)):
        enabled(db)
        return page(request, db, "login", error="")

    @router.post("/login")
    async def login(request: Request, db=Depends(get_db)):
        enabled(db)
        f = await request.form()
        email = (f.get("email") or "").strip().lower()
        ek, ik = f"{kind.key}:{email}", f"ip:{pa.client_ip(request)}"
        locked = pa.lockout_message(ek, ik)
        if locked:
            return page(request, db, "login", error=locked, email=email)
        people = pa.authenticate(db, kind, email, f.get("password") or "")
        if not people:
            pa.per_email.fail(ek)
            pa.per_ip.fail(ik)
            from ..services.common import audit
            audit(db, f"{kind.key} portal:{email}", "portal.login_failed", detail=pa.client_ip(request))
            db.commit()
            return page(request, db, "login", error=pa.lockout_message(ek, ik) or "Invalid email or password",
                        email=email)
        pa.per_email.ok(ek)
        if pa.twofa_required(db, kind) and not pa.remembered(request, kind, email, pw_hash=people[0].portal_password_hash):
            if not pa.start_code(db, request, kind, people):
                return page(request, db, "login", error="Too many codes sent recently. Try again later.", email=email)
            db.commit()
            return redirect(f"{kind.prefix}/verify")
        return finish(db, request, people)

    @router.get("/verify")
    def verify_page(request: Request, db=Depends(get_db)):
        enabled(db)
        pend = request.session.get("pending_2fa") or {}
        if pend.get("kind") != kind.key:
            return redirect(f"{kind.prefix}/login")
        return page(request, db, "verify", error="", email=pend.get("email", ""), minutes=pa.CODE_MINUTES)

    @router.post("/verify")
    async def verify(request: Request, db=Depends(get_db)):
        enabled(db)
        f = await request.form()
        ik = f"ip:{pa.client_ip(request)}"
        if pa.per_ip.locked(ik):
            flash(request, "Too many failed sign-in attempts. Please try again later.", "err")
            return redirect(f"{kind.prefix}/login")
        res = pa.check_code(request, kind, f.get("code") or "")
        if isinstance(res, str):
            pa.per_ip.fail(ik)
            if (request.session.get("pending_2fa") or {}).get("kind") != kind.key:
                flash(request, res, "err")
                return redirect(f"{kind.prefix}/login")
            return page(request, db, "verify", error=res, email=request.session["pending_2fa"]["email"],
                        minutes=pa.CODE_MINUTES)
        people = db.query(kind.model).filter(kind.model.id.in_(res)).order_by(kind.model.name).all()
        people = [p for p in people if p.portal_password_hash]
        if not people:
            return redirect(f"{kind.prefix}/login")
        return finish(db, request, people, remember=f.get("remember") == "1")

    @router.get("/choose")
    def choose(request: Request, db=Depends(get_db)):
        ids = request.session.get(kind.ids_key) or []
        sess_co = request.session.get(f"{kind.key}_session_company")
        if not ids or not sess_co or sess_co != current_company.get():
            return redirect(f"{kind.prefix}/login")
        people = db.query(kind.model).filter(kind.model.id.in_(ids)).order_by(kind.model.name).all()
        return page(request, db, "choose", people=people, current=request.session.get(kind.id_key))

    @router.get("/switch/{pid}")
    def switch(request: Request, pid: int, db=Depends(get_db)):
        enabled(db)
        sess_co = request.session.get(f"{kind.key}_session_company")
        if not sess_co or sess_co != current_company.get() or pid not in (request.session.get(kind.ids_key) or []):
            raise HTTPException(404)
        p = db.get(kind.model, pid)
        if not p or not p.portal_password_hash:
            raise HTTPException(404)
        request.session[kind.id_key] = pid
        request.session[f"{kind.key}_pwv"] = pa._pwv(p.portal_password_hash)
        return redirect(kind.prefix)

    @router.get("/logout")
    @router.post("/logout")
    def logout(request: Request):
        pa.end_session(request, kind)
        comp = request.session.get(kind.company_key)
        return redirect(f"{kind.prefix}/login?c={comp}" if comp else f"{kind.prefix}/login")

    @router.get("/forgot")
    def forgot_page(request: Request, db=Depends(get_db)):
        enabled(db)
        return page(request, db, "forgot", sent=False)

    @router.post("/forgot")
    async def forgot(request: Request, db=Depends(get_db)):
        enabled(db)
        f = await request.form()
        email = (f.get("email") or "").strip().lower()
        ip = pa.client_ip(request)
        if email and not pa.per_ip.locked(f"forgot:{ip}") and not pa.per_ip.locked(f"ip:{ip}"):
            pa.per_ip.fail(f"forgot:{ip}")
            pa.send_reset(db, kind, email, ip)
            db.commit()
        return page(request, db, "forgot", sent=True, email=email, minutes=pa.RESET_HOURS * 60)

    @router.get("/invite/{tok}")
    def invite(request: Request, tok: str, db=Depends(get_db)):
        enabled(db)
        people = pa.by_token(db, kind, tok)
        if not people:
            return page(request, db, "expired")
        return page(request, db, "password", people=people, tok=tok, error="")

    @router.post("/invite/{tok}")
    async def accept(request: Request, tok: str, db=Depends(get_db)):
        enabled(db)
        people = pa.by_token(db, kind, tok)
        if not people:
            return page(request, db, "expired")
        f = await request.form()
        pw = f.get("password") or ""
        if len(pw) < 10 or pw != f.get("confirm"):
            return page(request, db, "password", people=people, tok=tok,
                        error="Passwords must match and be at least 10 characters")
        pa.set_password(db, kind, people, pw)
        pa.per_email.ok(f"{kind.key}:{people[0].email.strip().lower()}")
        flash(request, "Your password is set.")
        return finish(db, request, people)
