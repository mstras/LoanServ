"""Staff sign-in: two-factor, forced password changes, sessions, and confirming it's you before sensitive actions.

Sign-in happens in steps. After the password is right, `next_step` says what is still missing — a two-factor code, a
new password, setting up two-factor — and only then is a session opened. Sessions are rows in the system database
(staff_sessions), so signing out, "sign out everywhere" and timeouts take effect on the server.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import time
from dataclasses import replace
from datetime import timedelta

from sqlalchemy import delete, select, update

from .. import config
from ..db import SystemSession, company_session, current_company
from ..security import check_password, decrypt, encrypt, hash_password
from ..system_models import Company, RecoveryCode, StaffSession, SystemSetting, User, now
from . import totp
from .portal_auth import Limiter

log = logging.getLogger("loanserv.auth")

PENDING_MINUTES = 15  # to finish signing in after the password
REQUIRE_2FA = "require_staff_2fa"
BOOTSTRAP_DEFAULT = "change-me"
code_fails = Limiter(limit=5, window=15 * 60, lock=15 * 60)
confirm_fails = Limiter(limit=5, window=15 * 60, lock=15 * 60)


def pw_version(password_hash: str | None) -> str:
    """Short fingerprint of a password hash so changing a password invalidates older sessions."""
    return hashlib.sha256((password_hash or "").encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ server-wide settings
def system_setting(sdb, key: str, default: str = "") -> str:
    row = sdb.get(SystemSetting, key)
    return row.value if row else default


def set_system_setting(sdb, key: str, value: str):
    row = sdb.get(SystemSetting, key)
    if row:
        row.value = value
    else:
        sdb.add(SystemSetting(key=key, value=value))


def twofa_required(sdb, user: User | None = None) -> bool:
    return system_setting(sdb, REQUIRE_2FA) == "1"


# ------------------------------------------------------------------ passwords
def uses_bootstrap_password(typed: str) -> bool:
    return typed in (BOOTSTRAP_DEFAULT, config.ADMIN_PASSWORD)


def password_problem(user: User, new: str) -> str:
    from .passwords import problem
    if check_password(new, user.password_hash):
        return "Choose a password that's different from your current one."
    return problem(new, user.email, forbidden=(BOOTSTRAP_DEFAULT, config.ADMIN_PASSWORD))


def set_password(sdb, user: User, new: str, *, must_change: bool = False):
    """Saves the password and signs the person out everywhere."""
    user.password_hash = hash_password(new)
    user.must_change_password = must_change
    end_all_sessions(sdb, user.id)


# ------------------------------------------------------------------ two-factor
def start_enrollment(sdb, user: User, *, fresh: bool = False) -> str:
    """The secret to show while setting up. Kept until it's confirmed, so reloading the page keeps the QR code."""
    if user.totp_pending_enc and not fresh:
        return decrypt(user.totp_pending_enc)
    secret = totp.new_secret()
    user.totp_pending_enc = encrypt(secret)
    sdb.commit()
    return secret


def finish_enrollment(sdb, user: User, code: str) -> list[str] | None:
    """Turns two-factor on when the code matches. Returns the recovery codes, shown once."""
    if not user.totp_pending_enc:
        return None
    step = totp.matching_step(decrypt(user.totp_pending_enc), code)
    if step is None:
        return None
    user.totp_secret_enc, user.totp_pending_enc = user.totp_pending_enc, ""
    user.totp_enabled, user.totp_last_step = True, step
    codes = new_recovery_codes(sdb, user)
    sdb.commit()
    return codes


def new_recovery_codes(sdb, user: User) -> list[str]:
    sdb.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    codes, salt = totp.new_recovery_codes(), secrets.token_hex(8)
    sdb.add_all([RecoveryCode(user_id=user.id, salt=salt, code_hash=totp.hash_recovery(c, salt)) for c in codes])
    return codes


def recovery_left(sdb, user: User) -> int:
    return sdb.query(RecoveryCode).filter(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)).count()


def reset_twofa(sdb, user: User):
    """Turns two-factor off and signs the person out everywhere."""
    user.totp_enabled, user.totp_secret_enc, user.totp_pending_enc = False, "", ""
    sdb.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    end_all_sessions(sdb, user.id)


def use_code(sdb, user: User, code: str) -> str:
    """Spends an authenticator or recovery code. Returns 'code', 'recovery', or '' when it's wrong or already used.

    The updates carry their own condition, so two requests with the same code can't both win."""
    if not user.totp_enabled:
        return ""
    step = totp.matching_step(decrypt(user.totp_secret_enc), code, user.totp_last_step or 0)
    if step is not None:
        done = sdb.execute(update(User).where(User.id == user.id, User.totp_last_step < step)
                           .values(totp_last_step=step).execution_options(synchronize_session=False))
        sdb.commit()
        sdb.refresh(user)
        return "code" if done.rowcount == 1 else ""
    if len(totp.clean_recovery(code)) != 12:
        return ""
    rows = sdb.query(RecoveryCode).filter(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)).all()
    if not rows:
        return ""
    hashes = {salt: totp.hash_recovery(code, salt) for salt in {r.salt for r in rows}}
    for r in rows:
        if secrets.compare_digest(r.code_hash, hashes[r.salt]):
            done = sdb.execute(update(RecoveryCode).where(RecoveryCode.id == r.id, RecoveryCode.used_at.is_(None))
                               .values(used_at=now()).execution_options(synchronize_session=False))
            sdb.commit()
            return "recovery" if done.rowcount == 1 else ""
    return ""


# ------------------------------------------------------------------ signing in, step by step
def begin(request, user: User, nxt: str):
    """The password was right: remember that (not a session yet) while the remaining steps are done."""
    request.session.clear()
    request.session["signin"] = {"uid": user.id, "pwv": pw_version(user.password_hash), "at": int(time.time()),
                                 "code": False, "next": nxt[:300]}


def pending(request, sdb) -> tuple[dict, User] | tuple[None, None]:
    p = request.session.get("signin")
    if not isinstance(p, dict) or time.time() - p.get("at", 0) > PENDING_MINUTES * 60:
        request.session.pop("signin", None)
        return None, None
    user = sdb.get(User, p.get("uid"))
    if not user or not user.active or p.get("pwv") != pw_version(user.password_hash):
        request.session.pop("signin", None)
        return None, None
    return p, user


def next_step(sdb, p: dict, user: User) -> str:
    """What is still missing before this person can come in: 'verify', 'password', 'enroll' or '' (nothing)."""
    if user.totp_enabled and not p.get("code"):
        return "verify"
    if user.must_change_password:
        return "password"
    if not user.totp_enabled and twofa_required(sdb, user):
        return "enroll"
    return ""


# ------------------------------------------------------------------ sessions
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(request, sdb, user: User):
    from .ledger import _client_ip
    purge_expired(sdb)
    token = secrets.token_urlsafe(32)
    sdb.add(StaffSession(token_hash=_hash(token), user_id=user.id, confirmed_at=now(),
                         ip=(_client_ip(request) or "")[:64], device=(request.headers.get("user-agent") or "")[:300]))
    request.session["uid"] = user.id
    request.session["pwv"] = pw_version(user.password_hash)
    request.session["sid"] = token


def find_session(request, sdb) -> tuple[User, StaffSession] | tuple[None, None]:
    """The signed-in staff user and their session, or (None, None) when there's none, it ended or it timed out."""
    uid, token = request.session.get("uid"), request.session.get("sid")
    if not uid or not token:
        return None, None
    user = sdb.get(User, uid)
    ses = sdb.query(StaffSession).filter(StaffSession.token_hash == _hash(token), StaffSession.user_id == uid).first()
    if not user or not user.active or not ses or request.session.get("pwv") != pw_version(user.password_hash):
        return None, None
    t = now()
    if t - ses.last_seen > timedelta(minutes=config.SESSION_IDLE_MINUTES):
        request.session["signed_out"] = "idle"
        return None, None
    if t - ses.created_at > timedelta(hours=config.SESSION_MAX_HOURS):
        request.session["signed_out"] = "expired"
        return None, None
    if t - ses.last_seen > timedelta(seconds=30):  # not on every request
        sdb.execute(update(StaffSession).where(StaffSession.id == ses.id).values(last_seen=t)
                    .execution_options(synchronize_session=False))
        sdb.commit()
    return user, ses


def forget(request):
    """Drop the staff part of the cookie (a portal session in the same browser stays)."""
    for k in ("uid", "pwv", "sid", "company", "signin"):
        request.session.pop(k, None)


def close_session(request, sdb):
    token = request.session.get("sid")
    if token:
        sdb.execute(delete(StaffSession).where(StaffSession.token_hash == _hash(token)))
        sdb.commit()


def end_all_sessions(sdb, user_id: int, keep: int | None = None):
    q = delete(StaffSession).where(StaffSession.user_id == user_id)
    if keep:
        q = q.where(StaffSession.id != keep)
    sdb.execute(q.execution_options(synchronize_session=False))


def purge_expired(sdb):
    t = now()
    sdb.execute(delete(StaffSession).where(
        (StaffSession.last_seen < t - timedelta(minutes=config.SESSION_IDLE_MINUTES))
        | (StaffSession.created_at < t - timedelta(hours=config.SESSION_MAX_HOURS)))
        .execution_options(synchronize_session=False))


# ------------------------------------------------------------------ confirming it's you
def recently_confirmed(ses: StaffSession) -> bool:
    return bool(ses.confirmed_at) and now() - ses.confirmed_at < timedelta(minutes=config.CONFIRM_MINUTES)


def confirm(request, sdb, user: User, ses: StaffSession, password: str, code: str) -> str:
    """Checks the password (and two-factor code) again. Returns '' or what went wrong."""
    key = f"confirm:{user.id}"
    if confirm_fails.locked(key):
        return "Too many wrong attempts. Try again in 15 minutes."
    ok = check_password(password, user.password_hash)
    if ok and user.totp_enabled:
        ok = bool(use_code(sdb, user, code))
    if not ok:
        confirm_fails.fail(key)
        record(request, user.email, "staff.confirm_failed", user=user)
        return ("The password or code wasn't right. Each code works once, so wait for a new one if you just used it."
                if user.totp_enabled else "That password wasn't right.")
    confirm_fails.ok(key)
    ses.confirmed_at = now()
    sdb.commit()
    return ""


# ------------------------------------------------------------------ activity ledger
def _companies_for(sdb, user: User | None) -> list[Company]:
    """Whose ledgers hear about this person: every company they're a member of. A super admin without memberships,
    or an address nobody has, goes to the only company when there's just one."""
    if user is not None:
        comps = [m.company for m in user.memberships if m.company.active]
        if comps:
            return comps
        if user.is_superadmin:
            last = sdb.query(Company).filter(Company.slug == user.last_company, Company.active.is_(True)).first()
            first = last or sdb.query(Company).filter(Company.active.is_(True)).order_by(Company.id).first()
            return [first] if first else []
    actives = sdb.scalars(select(Company).where(Company.active.is_(True)).limit(2)).all()
    return list(actives) if len(actives) == 1 else []


def record(request, email: str, action: str, detail: str = "", *, user: User | None = None, by: str = ""):
    """Write a sign-in or security event to the activity ledger of each company the person belongs to.

    `by` is whoever did it when that's someone else (an admin resetting a colleague's two-factor)."""
    from . import ledger
    from .common import audit
    log.info("%s %s%s%s", action, email, f" by {by}" if by else "", f" ({detail})" if detail else "")
    actor = ledger.from_request(request) if request is not None else ledger.current()
    failed = action.endswith("_failed") and action != "staff.confirm_failed"
    actor = replace(actor, name=f"{email} (staff sign-in)" if failed else (by or email),
                    kind="visitor" if failed else "staff" if request is not None else "system", id="" if failed or by or not user else str(user.id),
                    request_id=secrets.token_hex(16))
    prev = current_company.get()
    state = getattr(request, "state", None)
    open_db, open_slug = getattr(state, "db", None), getattr(getattr(state, "company", None), "slug", None)
    sdb = SystemSession()
    try:
        comps = [(c.db_key, c.slug) for c in _companies_for(sdb, sdb.get(User, user.id) if user is not None else None)]
    finally:
        sdb.close()
    for db_key, slug in comps:
        try:
            if open_db is not None and slug == open_slug:  # this request already holds that company's write lock
                audit(open_db, by or email, action, "user", user.id if user else "", detail)
                open_db.commit()
                continue
            db = company_session(db_key, slug)
            tok = ledger._actor.set(actor)
            try:
                audit(db, by or email, action, "user", user.id if user else "", detail)
                db.commit()
            finally:
                ledger._actor.reset(tok)
                db.close()
        except Exception:  # noqa: BLE001 — a ledger that can't be written must not lock people out
            log.exception("could not record %s in %s", action, slug)
        finally:
            current_company.set(prev)

