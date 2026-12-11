"""Company logo: uploaded in Settings, shown in the sidebar, the portals, sign-in pages and PDFs.

Each company keeps its own files under <storage>/<company>/branding/. Two variants:
  logo       — for light backgrounds (portals, PDFs, sign-in pages)
  logo-dark  — optional, for the dark sidebar; without it the main logo sits on a light tile there.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .. import config

MAX_BYTES = 2 * 1024 * 1024
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "svg": "image/svg+xml"}
VARIANTS = ("logo", "logo-dark")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def sniff(data: bytes) -> str:
    """Image type from the file's contents (never trust the extension)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    head = data[:1024].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:4096].lower()):
        return "svg"
    raise ValueError("Upload a PNG, JPG, WebP or SVG image.")


def _folder(slug: str) -> Path:
    if not SLUG.match(slug or ""):
        raise ValueError("bad company.")
    return config.STORAGE_DIR / slug / "branding"


def find(slug: str, variant: str = "logo") -> Path | None:
    if variant not in VARIANTS:
        return None
    try:
        folder = _folder(slug)
    except ValueError:
        return None
    for ext in TYPES:
        p = folder / f"{variant}.{ext}"
        if p.exists():
            return p
    return None


def save(slug: str, variant: str, data: bytes) -> str:
    if variant not in VARIANTS:
        raise ValueError("Unknown logo type.")
    if not data:
        raise ValueError("Choose an image file.")
    if len(data) > MAX_BYTES:
        raise ValueError("Logos must be 2 MB or smaller.")
    ext = sniff(data)
    if ext == "svg" and re.search(rb"<script|\bon[a-z]+\s*=|javascript:", data, re.I):
        raise ValueError("That SVG contains scripts — export it again as a plain SVG or PNG.")
    folder = _folder(slug)
    folder.mkdir(parents=True, exist_ok=True)
    remove(slug, variant)
    (folder / f"{variant}.{ext}").write_bytes(data)
    return ext


def remove(slug: str, variant: str):
    for ext in TYPES:
        p = _folder(slug) / f"{variant}.{ext}"
        if p.exists():
            p.unlink()


def version() -> str:
    return str(int(time.time()))


def context(slug: str | None, settings: dict | None) -> dict:
    """What templates need: URLs (with a cache-buster) and display options."""
    s = settings or {}
    v = s.get("logo_version") or "0"
    main = find(slug, "logo") if slug else None
    dark = find(slug, "logo-dark") if slug else None
    return {
        "logo": f"/branding/{slug}/logo?v={v}" if main else "",
        "logo_dark": f"/branding/{slug}/logo-dark?v={v}" if dark else "",
        "logo_file": main.resolve().as_uri() if main else "",  # for PDFs
        "show_name": s.get("logo_show_name") == "1" or not main,
        "name": s.get("company_name") or "",
    }
