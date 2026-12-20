import os
import sqlite3
import sys
import uuid

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ.setdefault("ENABLE_SCHEDULER", "false")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.db import SystemSession  # noqa: E402
from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.system_models import Company, Membership, User  # noqa: E402


def _user(email, pw, super_=False):
    s = SystemSession()
    u = User(email=email, password_hash=hash_password(pw), is_superadmin=super_)
    s.add(u)
    s.commit()
    uid = u.id
    s.close()
    return uid


def _login(c, email, pw):
    r = c.post("/login", data={"email": email, "password": pw})
    assert r.status_code == 200
    return r


@pytest.fixture(scope="module")
def env():
    tag = uuid.uuid4().hex[:6]
    with TestClient(app) as c:
        admin = f"boss-{tag}@example.com"
        _user(admin, "pw", super_=True)
        _login(c, admin, "pw")
        for name in (f"Acme {tag}", f"Bravo {tag}"):
            r = c.post("/admin/companies", data={"name": name, "then": "setup"})
            assert r.status_code == 200
        s = SystemSession()
        a = s.query(Company).filter(Company.name == f"Acme {tag}").one()
        b = s.query(Company).filter(Company.name == f"Bravo {tag}").one()
        ids = (a.id, a.slug, b.id, b.slug)
        s.close()
        yield c, tag, admin, ids


def test_companies_are_isolated_and_switchable(env):
    c, tag, admin, (aid, aslug, bid, bslug) = env
    c.post("/switch-company", data={"slug": aslug})
    r = c.post("/loans/new", data={"b_name": "Iso Borrower", "loan_number": f"ISO-{tag}", "original_principal": "1000",
                                   "note_rate": "10", "term_months": "12", "funding_date": "2026-01-01",
                                   "first_payment_date": "2026-02-01", "boarding": "new"})
    assert "boarded" in r.text
    assert f"ISO-{tag}" in c.get("/loans").text
    c.post("/switch-company", data={"slug": bslug})
    page = c.get("/loans").text
    assert f"ISO-{tag}" not in page and f"Bravo {tag}" in page
    assert f"Acme {tag}" in page  # in the switcher
    # settings are per company
    c.post("/settings", data={"section": "company", "company_name": f"Bravo Lending {tag}"})
    c.post("/switch-company", data={"slug": aslug})
    assert f"Bravo Lending {tag}" not in c.get("/settings").text


def test_roles_per_company(env):
    c, tag, admin, (aid, aslug, bid, bslug) = env
    staff = f"staff-{tag}@example.com"
    uid = _user(staff, "pw2")
    s = SystemSession()
    s.add(Membership(user_id=uid, company_id=bid, role="readonly"))
    s.commit()
    s.close()
    with TestClient(app) as c2:
        _login(c2, staff, "pw2")
        page = c2.get("/loans").text
        assert f"Bravo {tag}" in page and f"Acme {tag}" not in page
        c2.post("/switch-company", data={"slug": aslug})  # not allowed: ignored
        assert f"ISO-{tag}" not in c2.get("/loans").text
        r = c2.post("/borrowers/save", data={"name": "Nope"})
        assert r.status_code == 403
        assert c2.get("/admin/companies").status_code == 403
        assert c2.get("/settings").status_code == 403


def test_company_admin_adds_member(env):
    c, tag, admin, (aid, aslug, bid, bslug) = env
    c.post("/switch-company", data={"slug": aslug})
    new = f"new-{tag}@example.com"
    r = c.post("/settings/users", data={"email": new, "password": "violet-canoe-marble", "role": "staff"})
    assert "can now access" in r.text
    s = SystemSession()
    u = s.query(User).filter(User.email == new).one()
    assert [m.company_id for m in u.memberships] == [aid]
    s.close()


def test_portal_uses_company_from_link(env):
    c, tag, admin, (aid, aslug, bid, bslug) = env
    with TestClient(app) as p:
        assert p.get(f"/portal/login?c={aslug}").status_code == 200
        assert p.get("/portal/login?c=does-not-exist").status_code in (200, 404)


def test_legacy_single_company_migration(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import companies
    from app.db import SystemBase

    legacy = tmp_path / "loanserv.db"
    con = sqlite3.connect(legacy)
    con.execute("create table users (id integer primary key, email text, name text, password_hash text, role text, active int)")
    con.execute("insert into users values (1,'old@example.com','Old','x','admin',1),(2,'clerk@example.com','C','y','staff',1)")
    con.execute("create table settings (key text primary key, value text)")
    con.execute("insert into settings values ('company_name','Legacy Lending LLC')")
    con.commit()
    con.close()
    monkeypatch.setattr(config, "LEGACY_DB", legacy)
    monkeypatch.setattr(config, "COMPANIES_DIR", tmp_path / "companies")
    eng = create_engine("sqlite://")
    SystemBase.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    companies._migrate_legacy(s)
    s.flush()
    comp = s.query(Company).one()
    assert comp.name == "Legacy Lending LLC" and comp.db_key == "default"
    assert (tmp_path / "companies" / "default.db").exists() and not legacy.exists()
    roles = {m.user.email: (m.role, m.user.is_superadmin) for m in comp.memberships}
    assert roles == {"old@example.com": ("admin", True), "clerk@example.com": ("staff", False)}


def test_company_context_reaches_routes(env):
    """Portal links and file folders must know the current company inside route code."""
    c, tag, admin, (aid, aslug, bid, bslug) = env
    c.post("/switch-company", data={"slug": bslug})
    r = c.post("/borrowers/save", data={"name": "Ctx Borrower", "email": "ctx@example.com"})
    bid_ = r.url.path.rsplit("/", 1)[1]
    r = c.post(f"/borrowers/{bid_}/portal", data={"action": "invite"})
    assert "/portal/invite/" in r.text and f"?c={bslug}" in r.text
