"""Installable app: manifests, service worker, offline page, icons and head tags."""
import json
import os
import sys
import uuid

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from fastapi.testclient import TestClient  # noqa: E402

from app import __version__  # noqa: E402
from app.db import SystemSession  # noqa: E402
from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.system_models import Company, User  # noqa: E402


def test_staff_manifest_and_assets():
    c = TestClient(app)
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/manifest+json")
    data = json.loads(m.text)
    assert data["start_url"] == "/" and data["display"] == "standalone" and data["name"] == "LoanServ"
    purposes = {(i["sizes"], i["purpose"]) for i in data["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= purposes
    for icon in data["icons"]:
        assert c.get(icon["src"]).status_code == 200, icon["src"]
    for path in ("/static/icons/apple-touch-icon.png", "/favicon.ico", "/offline"):
        assert c.get(path).status_code == 200, path
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert f"loanserv-{__version__}" in sw.text and "/offline" in sw.text


def test_portal_manifests_open_the_portal():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"pwa-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"pwa-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Harbor {tag}", "then": "setup"})
        s = SystemSession()
        slug = s.query(Company).filter(Company.name == f"Harbor {tag}").one().slug
        s.close()
        home = staff.get("/").text
        assert 'rel="manifest" href="/manifest.webmanifest"' in home and "/sw.js" in home
    c = TestClient(app)
    for prefix, label in (("portal", "Borrower portal"), ("investor", "Investor portal")):
        d = json.loads(c.get(f"/{prefix}/manifest.webmanifest?c={slug}").text)
        assert d["start_url"] == f"/{prefix}?c={slug}" and d["scope"] == f"/{prefix}"
        assert d["name"] == f"Harbor {tag} — {label}"
        page = c.get(f"/{prefix}/login?c={slug}").text
        assert f'rel="manifest" href="/{prefix}/manifest.webmanifest?c={slug}"' in page
    # unknown company: a generic portal app, never another company's name
    d = json.loads(c.get("/portal/manifest.webmanifest?c=nope").text)
    assert d["name"] == "Borrower portal" and d["start_url"] == "/portal"
