"""Sign-in for the borrower and investor portals.

- Invite links (7 days) and "forgot password" reset links (1 hour), single use.
- One email address can reach several borrower or investor records (one owner, several LLCs); after signing in
  the person picks which one to view and can switch.
- Repeated failed sign-ins lock that email (and, more loosely, that address) out for a while. Staff sign-in uses
  the same limiter.
- Optional two-step verification: a 6-digit code emailed at sign-in, with "remember this device for 30 days".
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func

from .. import config
from ..db import current_company
from ..models import Borrower, Investor, now
from ..security import check_password, hash_password, token
from . import email_templates as et
from .common import audit, get_settings, smtp_configured
from .parties import party_ctx

INVITE_DAYS = 7
RESET_HOURS = 1
CODE_MINUTES = 10
REMEMBER_DAYS = 30


@dataclass(frozen=True)
class Kind:
    key: str
    model: type
    prefix: str  # URL prefix
    label: str
    id_key: str  # session: the record being viewed
    ids_key: str  # session: every record this sign-in may view
    company_key: str
    enabled_setting: str
    twofa_setting: str
    templates: str
    invite_template: str
    reset_template: str
    code_template: str


BORROWER = Kind("borrower", Borrower, "/portal", "Borrower", "borrower_id", "borrower_ids", "portal_company",
                "portal_enabled", "portal_2fa", "portal", "portal_invite", "portal_password_reset", "portal_login_code")
INVESTOR = Kind("investor", Investor, "/investor", "Investor", "investor_id", "investor_ids", "investor_company",
                "investor_portal_enabled", "investor_2fa", "investor_portal", "investor_portal_invite",
                "investor_password_reset", "investor_login_code")
KINDS = {"borrower": BORROWER, "investor": INVESTOR}


def link(kind: Kind, path: str) -> str:
    url = config.portal_url(path)
    return url.replace("/portal", kind.prefix, 1) if kind.prefix != "/portal" else url


# ------------------------------------------------------------------ failed sign-in limiter
class Limiter:
    """In-memory: N failures within the window locks the key for `lock` seconds."""

    def __init__(self, limit: int, window: int, lock: int):
        self.limit, self.window, self.lock = limit, window, lock
        self._fails: dict[str, list[float]] = {}
        self._until: dict[str, float] = {}
        self._mx = threading.Lock()

    def locked(self, key: str) -> int:
        """Seconds left on a lock-out (0 = not locked)."""
        with self._mx:
            left = self._until.get(key, 0) - time.monotonic()
            return int(left) + 1 if left > 0 else 0

    def fail(self, key: str):
        t = time.monotonic()
        with self._mx:
            if len(self._fails) > 2000:
                self._fails = {k: [x for x in vs if t - x < self.window] for k, vs in self._fails.items()}
                self._fails = {k: vs for k, vs in self._fails.items() if vs}
            if len(self._until) > 2000:
                self._until = {k: u for k, u in self._until.items() if u > t}
            hits = [x for x in self._fails.get(key, []) if t - x < self.window] + [t]
            self._fails[key] = hits
            if len(hits) >= self.limit:
                self._until[key] = t + self.lock
                self._fails[key] = []

    def ok(self, key: str):
        with self._mx:
            self._fails.pop(key, None)
            self._until.pop(key, None)

    def reset(self):
        with self._mx:
            self._fails.clear()
            self._until.clear()


per_email = Limiter(limit=5, window=15 * 60, lock=15 * 60)
per_ip = Limiter(limit=30, window=15 * 60, lock=15 * 60)
sends = Limiter(limit=3, window=60 * 60, lock=60 * 60)  # reset / code emails per address per hour
twofa_fails = Limiter(limit=5, window=CODE_MINUTES * 60, lock=15 * 60)

_challenges: dict[str, dict] = {}
_challenges_mx = threading.Lock()


def lockout_message(email_key: str, ip_key: str) -> str:
    left = max(per_email.locked(email_key), per_ip.locked(ip_key))
    if not left:
        return ""
    return f"Too many failed sign-in attempts. Try again in {max(1, round(left / 60))} minute{'s' if left > 90 else ''}."


def client_ip(request) -> str:
    from .ledger import _client_ip
    return _client_ip(request) or "?"


_DUMMY_PW_HASH = hash_password("loanserv-portal-dummy-timing-guard")


# ------------------------------------------------------------------ records
def records(db, kind: Kind, email: str):
    email = (email or "").strip().lower()
    if not email:
        return []
    # exact, case-insensitive match — never LIKE/ILIKE, where "%" or "_" in a typed email would match other people
    return db.query(kind.model).filter(func.lower(kind.model.email) == email).order_by(kind.model.name).all()


def authenticate(db, kind: Kind, email: str, password: str) -> list:
    """Every record for this email whose portal password matches."""
    recs = records(db, kind, email)
    with_pw = [p for p in recs if p.portal_password_hash]
    if not with_pw:
        check_password(password, _DUMMY_PW_HASH)
        return []
    return [p for p in with_pw if check_password(password, p.portal_password_hash)]


def issue_link(db, kind: Kind, people: list, purpose: str) -> str:
    """Store one single-use token on these records and return the portal link for it."""
    tok = token()
    exp = now() + (timedelta(days=INVITE_DAYS) if purpose == "invite" else timedelta(hours=RESET_HOURS))
    for p in people:
        p.portal_invite_token, p.portal_token_expires = tok, exp
    return link(kind, f"/invite/{tok}")


def by_token(db, kind: Kind, tok: str) -> list:
    if len(tok or "") < 20:
        return []
    people = db.query(kind.model).filter(kind.model.portal_invite_token == tok).all()
    return [p for p in people if not p.portal_token_expires or p.portal_token_expires > now()]


def send_invite(db, kind: Kind, p) -> tuple[bool, str, str]:
    url = issue_link(db, kind, [p], "invite")
    ok, err = et.send_system(db, kind.invite_template, p.email, {**party_ctx(p), "invite_link": url,
                                                                 "expires_days": INVITE_DAYS})
    return ok, err, url


def send_reset(db, kind: Kind, email: str, ip: str = "") -> bool:
    """Email a reset link if this address has portal access. Callers always show the same message, so the
    page can't be used to find out which emails have accounts."""
    people = [p for p in records(db, kind, email)
              if p.portal_password_hash or (p.portal_invite_token and p.portal_token_expires and p.portal_token_expires > now())]
    key = f"{kind.key}:{email.strip().lower()}"
    if not people or sends.locked(key):
        return False
    sends.fail(key)
    url = issue_link(db, kind, people, "reset")
    et.send_system(db, kind.reset_template, people[0].email, {**party_ctx(people[0]), "reset_link": url,
                                                              "expires_minutes": RESET_HOURS * 60,
                                                              "account_count": len(people)})
    audit(db, f"{kind.key} portal:{email}", "portal.reset_requested", kind.key, people[0].id, ip)
    return True


def set_password(db, kind: Kind, people: list, password: str):
    h = hash_password(password)
    for p in people:
        p.portal_password_hash, p.portal_invite_token, p.portal_token_expires = h, "", None
        audit(db, f"{kind.key} portal:{p.email}", "portal.password_set", kind.key, p.id)


# ------------------------------------------------------------------ two-step verification
def twofa_required(db, kind: Kind) -> bool:
    return get_settings(db).get(kind.twofa_setting) == "1" and smtp_configured()


def _code_hash(code: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), code.encode(), hashlib.sha256).hexdigest()


def start_code(db, request, kind: Kind, people: list, company: str = "") -> bool:
    """Email a sign-in code and park the half-finished sign-in server-side (bound to company)."""
    company = company or current_company.get() or ""
    email = people[0].email.strip().lower()
    key = f"code:{company}:{kind.key}:{email}"
    if sends.locked(key) or twofa_fails.locked(f"2fa:{company}:{kind.key}:{email}"):
        return False
    sends.fail(key)
    code = f"{secrets.randbelow(1_000_000):06d}"
    cid = secrets.token_urlsafe(24)
    now_ts = time.time()
    exp = now_ts + CODE_MINUTES * 60
    with _challenges_mx:
        if len(_challenges) > 1000:
            for k in [k for k, v in _challenges.items() if v["exp"] <= now_ts]:
                _challenges.pop(k, None)
        _challenges[cid] = {"kind": kind.key, "company": company, "ids": [p.id for p in people],
                            "email": email, "hash": _code_hash(code), "exp": exp, "tries": 0}
    request.session["pending_2fa"] = {"cid": cid, "kind": kind.key, "company": company, "email": email}
    et.send_system(db, kind.code_template, people[0].email, {**party_ctx(people[0]), "code": code,
                                                             "expires_minutes": CODE_MINUTES})
    return True


def check_code(request, kind: Kind, code: str, company: str = "") -> list[int] | str:
    """Returns the record ids on success, or an error message. Attempts are tracked server-side."""
    company = company or current_company.get() or ""
    pend = request.session.get("pending_2fa") or {}
    cid = pend.get("cid") or ""
    if pend.get("kind") != kind.key or (company and pend.get("company") != company) or not cid:
        request.session.pop("pending_2fa", None)
        return "Please sign in again."
    with _challenges_mx:
        ch = _challenges.get(cid)
        if not ch or ch["kind"] != kind.key or (company and ch["company"] != company):
            request.session.pop("pending_2fa", None)
            return "Please sign in again."
        if time.time() > ch["exp"]:
            _challenges.pop(cid, None)
            request.session.pop("pending_2fa", None)
            return "That code expired. Please sign in again."
        fail_key = f"2fa:{ch['company']}:{kind.key}:{ch['email']}"
        if twofa_fails.locked(fail_key) or ch["tries"] >= 5:
            _challenges.pop(cid, None)
            request.session.pop("pending_2fa", None)
            return "Too many wrong codes. Please sign in again."
        ch["tries"] += 1
        if not hmac.compare_digest(_code_hash((code or "").strip().replace(" ", "")), ch["hash"]):
            twofa_fails.fail(fail_key)
            if ch["tries"] >= 5 or twofa_fails.locked(fail_key):
                _challenges.pop(cid, None)
                request.session.pop("pending_2fa", None)
                return "Too many wrong codes. Please sign in again."
            return "That code isn't right — check the latest email from us."
        _challenges.pop(cid, None)
        twofa_fails.ok(fail_key)
        ids = list(ch["ids"])
    request.session.pop("pending_2fa", None)
    return ids


def remember_cookie_name(kind: Kind) -> str:
    return f"ls_device_{kind.key}"


def _pwv(pw_hash: str) -> str:
    return hashlib.sha256((pw_hash or "").encode("utf-8")).hexdigest()[:16]


def remember_value(kind: Kind, email: str, company: str = "", pw_hash: str = "") -> str:
    company = company or current_company.get() or ""
    exp = int(time.time()) + REMEMBER_DAYS * 86400
    pv = _pwv(pw_hash) if pw_hash else ""
    body = f"{kind.key}|{company}|{email.strip().lower()}|{exp}|{pv}"
    sig = hmac.new(config.SECRET_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}|{sig}"


def remembered(request, kind: Kind, email: str, company: str = "", pw_hash: str = "") -> bool:
    company = company or current_company.get() or ""
    raw = request.cookies.get(remember_cookie_name(kind)) or ""
    parts = raw.split("|")
    if len(parts) != 6:
        return False
    k, c, e, exp, pv, sig = parts
    good = hmac.compare_digest(sig, hmac.new(config.SECRET_KEY.encode(), f"{k}|{c}|{e}|{exp}|{pv}".encode(),
                                             hashlib.sha256).hexdigest())
    if not (good and k == kind.key and c == company and e == email.strip().lower() and int(exp) > time.time()):
        return False
    if pw_hash and pv != _pwv(pw_hash):
        return False
    return True


# ------------------------------------------------------------------ session
def start_session(db, request, kind: Kind, ids: list[int]):
    """Sign in to the portal without touching a staff session in the same browser."""
    for k in (BORROWER.id_key, BORROWER.ids_key, f"{BORROWER.key}_session_company", f"{BORROWER.key}_pwv",
              INVESTOR.id_key, INVESTOR.ids_key, f"{INVESTOR.key}_session_company", f"{INVESTOR.key}_pwv",
              "pending_2fa"):
        request.session.pop(k, None)
    request.session[kind.ids_key] = list(ids)
    request.session[kind.id_key] = ids[0]
    request.session[f"{kind.key}_session_company"] = current_company.get() or ""
    people = db.query(kind.model).filter(kind.model.id.in_(ids)).all()
    first = next((p for p in people if p.id == ids[0]), people[0] if people else None)
    if first and first.portal_password_hash:
        request.session[f"{kind.key}_pwv"] = _pwv(first.portal_password_hash)
    for p in people:
        p.portal_last_login = now()
        audit(db, f"{kind.key} portal:{p.email}", "portal.login", kind.key, p.id)


def end_session(request, kind: Kind):
    for k in (kind.id_key, kind.ids_key, f"{kind.key}_session_company", f"{kind.key}_pwv", "pending_2fa"):
        request.session.pop(k, None)


# ------------------------------------------------------------------ inviting many people at once
def status(p) -> str:
    if p.portal_password_hash:
        return "active"
    if p.portal_invite_token and p.portal_token_expires and p.portal_token_expires > now():
        return "invited"
    if p.portal_invite_token:
        return "expired"
    return "none"


def bulk_invite(db, kind: Kind, people: list, actor: str):
    """Invite everyone listed who has an email and no portal access yet, as one tracked notification (sent in
    the background, with per-person delivery status and retry on the Notifications page)."""
    from . import notifications as nt
    todo = [p for p in people if p.email and not p.portal_password_hash]
    if not todo:
        return None, 0
    t = et.template(db, kind.invite_template)
    base = nt.company_ctx(db)
    recips = []
    for p in todo:
        url = issue_link(db, kind, [p], "invite")
        recips.append({kind.key: p, "ctx": {**base, **party_ctx(p), "invite_link": url, "expires_days": INVITE_DAYS}})
    n = nt.create(db, kind="invite", audience=kind.key, subject=t.subject, body=t.body, recipients=recips,
                  actor=actor, audience_desc=f"Portal invites ({len(todo)})", show_in_portal=False)
    audit(db, actor, "portal.bulk_invite", kind.key, None, f"{len(todo)} invites")
    nt.start(db, n)
    return n, len(todo)
