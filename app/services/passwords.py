"""Rules for staff passwords: long enough, not a common password, not built on the person's email."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

MIN_LENGTH = 12
MAX_BYTES = 72  # bcrypt ignores anything after this
_LEET = str.maketrans("@4301!5$7", "aaeoiisst")
_RUNS = ("abcdefghijklmnopqrstuvwxyz", "01234567890123456789", "qwertyuiopasdfghjklzxcvbnm")


@lru_cache(maxsize=1)
def _common() -> frozenset[str]:
    path = Path(__file__).resolve().parent / "common_passwords.txt"
    return frozenset(line.strip().lower() for line in path.read_text(encoding="utf-8").splitlines()
                     if line.strip() and not line.startswith("#"))


def _is_run(s: str) -> bool:
    return any(s in r or s in r[::-1] for r in _RUNS)


def _common_core(pw: str) -> bool:
    """'Password2026!!', 'P@ssw0rd1234' and 'monkeymonkey12' are still 'password' and 'monkey'."""
    low = pw.lower()
    common = _common()
    if low in common or _is_run(low):
        return True
    bare = re.sub(r"^[^a-z]+|[^a-z]+$", "", low)
    cores = {bare, re.sub(r"^[^a-z]+|[^a-z]+$", "", low.translate(_LEET)), bare.translate(_LEET)}
    for core in cores:
        if len(core) < 4:
            continue
        if core in common or _is_run(core):
            return True
        for n in range(4, len(core) // 2 + 1):  # one word repeated
            if len(core) % n == 0 and core == core[:n] * (len(core) // n) and core[:n] in common:
                return True
    return False


def problem(pw: str, email: str = "", forbidden: tuple[str, ...] = ()) -> str:
    """Why this password can't be used, or '' when it's fine."""
    pw = pw or ""
    if len(pw) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters. A few unrelated words work well."
    if len(pw.encode()) > MAX_BYTES:
        return f"Use at most {MAX_BYTES} characters."
    if any(f and pw == f for f in forbidden):
        return "Choose a password you haven't used here before."
    low, local = pw.lower(), (email or "").lower().split("@")[0]
    if email and (email.lower() in low or (len(local) >= 4 and local in low)):
        return "Don't use your email address in your password."
    if len(set(low)) < 5 or _common_core(pw):
        return "That password is too easy to guess. Try a few unrelated words."
    return ""
