"""Authenticator-app codes (TOTP, RFC 6238: SHA-1, 6 digits, 30 seconds) and one-time recovery codes."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import quote, urlencode

STEP = 30
DIGITS = 6
WINDOW = 1  # also accept the code before and after, for phones whose clock is a little off
RECOVERY_CODES = 10
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    n = struct.unpack(">I", digest[o:o + 4])[0] & 0x7FFFFFFF
    return str(n % 10 ** DIGITS).zfill(DIGITS)


def current_step(at: float | None = None) -> int:
    return int((time.time() if at is None else at) // STEP)


def matching_step(secret: str, code: str, last_used: int = 0, at: float | None = None) -> int | None:
    """The time step this code belongs to, or None. Steps up to `last_used` were spent and never match again."""
    code = re.sub(r"\s", "", code or "")
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    now = current_step(at)
    found = None
    for step in range(now - WINDOW, now + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, step), code) and step > last_used:
            found = step
    return found


def uri(secret: str, email: str, issuer: str) -> str:
    return f"otpauth://totp/{quote(issuer)}:{quote(email)}?" + urlencode(
        {"secret": secret, "issuer": issuer, "digits": DIGITS, "period": STEP}, quote_via=quote)


def qr_svg(text: str) -> str:
    import segno
    return segno.make(text, error="m").svg_inline(scale=5, border=3, dark="#000", light="#fff")


# ------------------------------------------------------------------ recovery codes
def new_recovery_codes() -> list[str]:
    return ["-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(3))
            for _ in range(RECOVERY_CODES)]


def clean_recovery(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def hash_recovery(code: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", clean_recovery(code).encode(), salt.encode(), 100_000).hex()
