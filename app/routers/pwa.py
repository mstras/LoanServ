"""Install LoanServ as an app (PWA): web app manifests, the service worker, an offline page and the favicon.

Three installable apps share one service worker:
- staff:     /manifest.webmanifest            → opens /
- borrowers: /portal/manifest.webmanifest?c=  → opens that company's borrower portal
- investors: /investor/manifest.webmanifest?c= → opens that company's investor portal

The service worker never stores pages or data (they are private and change constantly): it only keeps the
stylesheet and icons, and shows a small offline page when a page can't load.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, Response

from .. import __version__
from ..db import SystemSession
from ..system_models import Company

router = APIRouter()
STATIC = Path(__file__).resolve().parent.parent / "static"
THEME = "#152536"

ICONS = [
    {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
    {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
    {"src": "/static/icons/icon-maskable-192.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
    {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    {"src": "/static/icons/mark.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
]

PORTALS = {"portal": "Borrower portal", "investor": "Investor portal"}


def manifest_url(path: str, slug: str | None) -> str:
    """The manifest a page links to: the portal's own for portal pages, so the installed app opens the portal."""
    for prefix in PORTALS:
        if path == f"/{prefix}" or path.startswith(f"/{prefix}/"):
            return f"/{prefix}/manifest.webmanifest" + (f"?c={slug}" if slug else "")
    return "/manifest.webmanifest"


def _manifest(**kw) -> Response:
    body = {"lang": "en", "dir": "ltr", "display": "standalone", "theme_color": THEME, "background_color": THEME,
            "icons": ICONS, **kw}
    return Response(json.dumps(body), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache"})


@router.get("/manifest.webmanifest")
def staff_manifest():
    return _manifest(id="/", name="LoanServ", short_name="LoanServ", start_url="/", scope="/",
                     description="Loan servicing", shortcuts=SHORTCUTS)


_SC_ICON = [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"}]
# Shown when you press and hold (or right-click) the installed app's icon.
SHORTCUTS = [
    {"name": "Search", "short_name": "Search", "url": "/search", "description": "Find a loan, borrower or investor"},
    {"name": "Loans", "short_name": "Loans", "url": "/loans", "description": "All loans"},
    {"name": "Requests", "short_name": "Requests", "url": "/requests", "description": "Borrower and investor requests"},
    {"name": "New loan", "short_name": "New loan", "url": "/loans/new", "description": "Set up a new loan"},
]
for _sc in SHORTCUTS:
    _sc["icons"] = _SC_ICON


def _company(slug: str | None) -> Company | None:
    if not slug:
        return None
    sdb = SystemSession()
    try:
        return sdb.query(Company).filter(Company.slug == slug, Company.active.is_(True)).first()
    finally:
        sdb.close()


@router.get("/portal/manifest.webmanifest")
def borrower_manifest(c: str | None = None):
    return _portal_manifest("portal", c)


@router.get("/investor/manifest.webmanifest")
def investor_manifest(c: str | None = None):
    return _portal_manifest("investor", c)


def _portal_manifest(prefix: str, slug: str | None):
    comp = _company(slug)
    label = PORTALS[prefix]
    start = f"/{prefix}" + (f"?c={comp.slug}" if comp else "")
    name = f"{comp.name} — {label}" if comp else label
    short = (comp.name if comp and len(comp.name) <= 14 else label.split()[0])
    return _manifest(id=start, name=name, short_name=short, start_url=start, scope=f"/{prefix}",
                     description=label)


SW = """// LoanServ service worker. Pages and data are never stored: only the stylesheet and icons, plus an offline page.
const CACHE = "loanserv-%(version)s";
const SHELL = ["/offline", "/static/style.css", "/static/app.js", "/static/icons/mark.svg", "/static/icons/icon-192.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith("loanserv-") && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (req.mode === "navigate") {
    e.respondWith(fetch(req).catch(() => caches.match("/offline")));
    return;
  }
  if (url.pathname.startsWith("/static/")) {
    // stale-while-revalidate: instant from cache, refreshed in the background
    e.respondWith(caches.open(CACHE).then((c) => c.match(req).then((hit) => {
      const fresh = fetch(req).then((res) => { if (res.ok) c.put(req, res.clone()); return res; }).catch(() => hit);
      return hit || fresh;
    })));
  }
});
"""


@router.get("/sw.js")
def service_worker():
    return Response(SW % {"version": __version__}, media_type="text/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


OFFLINE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#152536">
<title>Offline — LoanServ</title><link rel="stylesheet" href="/static/style.css"></head>
<body><div class="center card" style="text-align:center">
<img src="/static/icons/mark.svg" alt="" width="56" height="56" style="display:block;margin:0 auto 14px">
<h1>You're offline</h1><p class="sub">This page needs a connection. Check your internet and try again.</p>
<button class="btn" onclick="location.reload()">Try again</button></div></body></html>"""


@router.get("/offline")
def offline():
    return HTMLResponse(OFFLINE, headers={"Cache-Control": "no-cache"})


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC / "favicon.ico", media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=604800"})
