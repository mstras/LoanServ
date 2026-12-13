"""Portal sign-in when the link doesn't say which company: /portal or /investor typed in by hand, or a bookmark.

A server can hold several companies, and portal links normally carry the company (?c=…). Without it, these pages
ask for email and password, find the companies where that person can sign in, and continue there — with a short
list to pick from when they belong to more than one. Every answer is the same whether or not an email exists, so
the page can't be used to find out who has an account.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Request

from ..db import SystemSession, company_session, current_company
from ..deps import redirect, render
from ..services import portal_auth as pa
from ..services.common import get_settings
from ..system_models import Company

PICK_SECONDS = 600


def _companies():
    sdb = SystemSession()
    try:
        return [(c.db_key, c.slug, c.name) for c in sdb.query(Company).filter(Company.active.is_(True))
                .order_by(Company.name)]
    finally:
        sdb.close()


def _page(request, kind, name, **extra):
    # These pages serve every company, so they always use the generic app manifest (L1: never name a company).
    return render(request, f"portal_auth/{name}.html", s={"company_name": ""}, kind=kind, brand=None,
                  portal_title=f"{kind.label} portal", find=True, pwa_manifest="/manifest.webmanifest", **extra)


def _continue(request, kind: pa.Kind, db_key: str, slug: str, email: str, matched_ids: list[int] | None = None):
    """Signed in with a verified password at this company: go on exactly as its own sign-in page would."""
    request.session[kind.company_key] = slug
    db = company_session(db_key, slug)
    try:
        people = [p for p in pa.records(db, kind, email)
                  if p.portal_password_hash and (matched_ids is None or p.id in matched_ids)]
        if not people:
            return redirect(f"{kind.prefix}/login?c={slug}")
        if pa.twofa_required(db, kind) and not pa.remembered(request, kind, email, company=slug,
                                                             pw_hash=people[0].portal_password_hash):
            if not pa.start_code(db, request, kind, people, company=slug):
                return redirect(f"{kind.prefix}/login?c={slug}")
            db.commit()
            return redirect(f"{kind.prefix}/verify?c={slug}")
        pa.start_session(db, request, kind, [p.id for p in people])
        db.commit()
        return redirect(f"{kind.prefix}/choose?c={slug}" if len(people) > 1 else f"{kind.prefix}?c={slug}")
    finally:
        db.close()


def make(kind: pa.Kind) -> APIRouter:
    router = APIRouter(prefix=f"{kind.prefix}/find")

    @router.get("")
    def find_page(request: Request):
        return _page(request, kind, "login", error="")

    @router.post("")
    async def find(request: Request):
        f = await request.form()
        email = (f.get("email") or "").strip().lower()
        password = f.get("password") or ""
        ek, ik = f"{kind.key}:{email}", f"ip:{pa.client_ip(request)}"
        locked = pa.lockout_message(ek, ik)
        if locked:
            return _page(request, kind, "login", error=locked, email=email)
        matches = []
        prev_co = current_company.get()
        try:
            for db_key, slug, name in _companies():
                db = company_session(db_key, slug)
                try:
                    if get_settings(db).get(kind.enabled_setting) == "1":
                        authed = pa.authenticate(db, kind, email, password)
                        if authed:
                            matches.append((db_key, slug, name, [p.id for p in authed]))
                finally:
                    db.close()
        finally:
            current_company.set(prev_co)
        if not matches:
            pa.per_email.fail(ek)
            pa.per_ip.fail(ik)
            return _page(request, kind, "login", error=pa.lockout_message(ek, ik) or "Invalid email or password",
                         email=email)
        pa.per_email.ok(ek)
        if len(matches) == 1:
            return _continue(request, kind, matches[0][0], matches[0][1], email, matched_ids=matches[0][3])
        request.session["portal_pick"] = {"kind": kind.key, "email": email, "slugs": [m[1] for m in matches],
                                          "ids": {m[1]: m[3] for m in matches}, "at": time.time()}
        return _page(request, kind, "pick", companies=[(slug, name) for _, slug, name, _ in matches])

    @router.post("/pick")
    async def pick(request: Request):
        f = await request.form()
        pend = request.session.get("portal_pick") or {}
        slug = f.get("slug") or ""
        if pend.get("kind") != kind.key or slug not in (pend.get("slugs") or []) or \
                time.time() - float(pend.get("at") or 0) > PICK_SECONDS:
            request.session.pop("portal_pick", None)
            return redirect(f"{kind.prefix}/find")
        request.session.pop("portal_pick", None)
        comp = next((c for c in _companies() if c[1] == slug), None)
        if comp is None:
            return redirect(f"{kind.prefix}/find")
        matched_ids = (pend.get("ids") or {}).get(slug)
        return _continue(request, kind, comp[0], comp[1], pend["email"], matched_ids=matched_ids)

    @router.get("/forgot")
    def forgot_page(request: Request):
        return _page(request, kind, "forgot", sent=False)

    @router.post("/forgot")
    async def forgot(request: Request):
        f = await request.form()
        email = (f.get("email") or "").strip().lower()
        ip = pa.client_ip(request)
        if email and not pa.per_ip.locked(f"forgot:{ip}") and not pa.per_ip.locked(f"ip:{ip}"):
            pa.per_ip.fail(f"forgot:{ip}")
            prev_co = current_company.get()
            try:
                for db_key, slug, _name in _companies():  # a reset link from each company where this email has access
                    db = company_session(db_key, slug)
                    try:
                        if get_settings(db).get(kind.enabled_setting) == "1":
                            pa.send_reset(db, kind, email, ip)
                            db.commit()
                    finally:
                        db.close()
            finally:
                current_company.set(prev_co)
        return _page(request, kind, "forgot", sent=True, email=email, minutes=pa.RESET_HOURS * 60)

    return router


borrower_router = make(pa.BORROWER)
investor_router = make(pa.INVESTOR)
