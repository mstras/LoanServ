"""Is a newer LoanServ release out? Checked against GitHub releases in the background, at most every few hours.

Never blocks a page: the first page after start-up kicks off the check and later pages show the result.
Turn it off with LOANSERV_UPDATE_CHECK=false (e.g. on servers without internet access).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.request

from .. import __version__

REPO = os.getenv("LOANSERV_UPDATE_REPO", "mstras/LoanServ")
ENABLED = os.getenv("LOANSERV_UPDATE_CHECK", "true").lower() not in ("0", "false", "no", "off")
EVERY = 6 * 3600          # seconds between successful checks
RETRY = 30 * 60           # seconds before retrying after a failed check

log = logging.getLogger("loanserv")
_lock = threading.Lock()
_state = {"checked": 0.0, "next": 0.0, "latest": None, "url": "", "running": False}


def parse(v: str) -> tuple[int, ...] | None:
    m = re.match(r"^v?(\d+(?:\.\d+)*)$", (v or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def newer(latest: str, current: str = __version__) -> bool:
    a, b = parse(latest), parse(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def fetch() -> tuple[str, str]:
    """Latest published (non-draft, non-prerelease) release: (tag, page url)."""
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json",
                                          "User-Agent": f"LoanServ/{__version__}"})
    with urllib.request.urlopen(req, timeout=8) as r:  # noqa: S310 — fixed https URL
        data = json.load(r)
    return str(data.get("tag_name") or ""), str(data.get("html_url") or "")


def _run():
    try:
        tag, url = fetch()
        with _lock:
            _state.update(latest=tag, url=url, checked=time.time(), next=time.time() + EVERY)
    except Exception as e:  # noqa: BLE001 — offline, rate-limited, no releases yet…
        log.info("update check failed: %s", e)
        with _lock:
            _state["next"] = time.time() + RETRY
    finally:
        with _lock:
            _state["running"] = False


def available() -> dict | None:
    """{'version': '1.5.0', 'url': …} when a newer release is out, else None. Starts a check when one is due."""
    if not ENABLED:
        return None
    with _lock:
        due = not _state["running"] and time.time() >= _state["next"]
        if due:
            _state["running"] = True
        latest, url = _state["latest"], _state["url"]
    if due:
        threading.Thread(target=_run, daemon=True, name="update-check").start()
    if latest and newer(latest):
        safe_url = url if isinstance(url, str) and url.startswith("https://github.com/") else ""
        return {"version": latest.lstrip("v"), "url": safe_url or f"https://github.com/{REPO}/releases/latest"}
    return None
