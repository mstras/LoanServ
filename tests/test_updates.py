"""Sidebar "Update available" indicator."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from app import __version__  # noqa: E402
from app.services import updates  # noqa: E402
from app.templating import env  # noqa: E402


def test_version_compare():
    assert updates.newer("v99.0.0")
    assert updates.newer("1.4.1", "1.4.0") and updates.newer("1.10", "1.9.9")
    assert not updates.newer(f"v{__version__}") and not updates.newer("1.4", "1.4.0")
    assert not updates.newer("0.1.0") and not updates.newer("nightly") and not updates.newer("")


def test_background_check_and_indicator(monkeypatch):
    monkeypatch.setattr(updates, "ENABLED", True)
    monkeypatch.setattr(updates, "_state", {"checked": 0.0, "next": 0.0, "latest": None, "url": "", "running": False})
    monkeypatch.setattr(updates, "fetch", lambda: ("v99.1.0", "https://github.com/mstras/LoanServ/releases/tag/v99.1.0"))
    assert updates.available() is None  # first call only starts the check; it never blocks a page
    for _ in range(50):
        if not updates._state["running"]:
            break
        time.sleep(0.02)
    assert updates.available() == {"version": "99.1.0",
                                   "url": "https://github.com/mstras/LoanServ/releases/tag/v99.1.0"}
    updates._state["url"] = "https://evil.example.com/rel"  # only GitHub links are ever shown
    assert updates.available()["url"] == "https://github.com/mstras/LoanServ/releases/latest"
    html = env.from_string('{% set upd = update_available() %}{% if upd %}Update available: v{{ upd.version }}{% endif %}').render()
    assert "Update available: v99.1.0" in html


def test_failed_check_is_quiet_and_retries_later(monkeypatch):
    monkeypatch.setattr(updates, "ENABLED", True)
    monkeypatch.setattr(updates, "_state", {"checked": 0.0, "next": 0.0, "latest": None, "url": "", "running": False})

    def boom():
        raise OSError("offline")
    monkeypatch.setattr(updates, "fetch", boom)
    assert updates.available() is None
    for _ in range(50):
        if not updates._state["running"]:
            break
        time.sleep(0.02)
    assert updates.available() is None and updates._state["next"] > time.time() + 60


def test_disabled(monkeypatch):
    monkeypatch.setattr(updates, "ENABLED", False)
    monkeypatch.setattr(updates, "_state", {"checked": 0.0, "next": 0.0, "latest": "v99.0.0", "url": "", "running": False})
    assert updates.available() is None
