"""/portal and /investor without a company in the link: sign in and find the company."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app.db import SystemSession, company_session
from app.main import app
from app.models import Borrower, Investor
from app.security import hash_password
from app.services import portal_auth as pa
from app.system_models import Company, User

PW = "a-good-pass1"


@pytest.fixture
def two():
    """Two companies (so the bare /portal can't guess), a borrower in each and one in both."""
    tag = uuid.uuid4().hex[:6]
    pa.per_email.reset(), pa.per_ip.reset()
    s = SystemSession()
    s.add(User(email=f"pf-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    out = {}
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"pf-{tag}@example.com", "password": "pw"})
        for label in ("North", "South"):
            staff.post("/admin/companies", data={"name": f"{label} Lending {tag}", "then": "setup"})
            s = SystemSession()
            comp = s.query(Company).filter(Company.name == f"{label} Lending {tag}").one()
            out[label] = (comp.db_key, comp.slug, comp.name)
            s.close()
            db = company_session(comp.db_key, comp.slug)
            db.add(Borrower(name=f"Only {label}", email=f"only-{label.lower()}-{tag}@example.com",
                            portal_password_hash=hash_password(PW)))
            db.add(Borrower(name="Both Places LLC", email=f"both-{tag}@example.com",
                            portal_password_hash=hash_password(PW)))
            db.add(Investor(name=f"Investor {label}", email=f"inv-{label.lower()}-{tag}@example.com",
                            portal_password_hash=hash_password(PW)))
            db.commit()
            db.close()
    yield tag, out


def test_bare_portal_shows_sign_in(two):
    c = TestClient(app)
    for prefix in ("/portal", "/investor"):
        r = c.get(prefix, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"{prefix}/find"
        page = c.get(f"{prefix}/find").text
        assert "sign in" in page and f'action="{prefix}/find"' in page and "Forgot your password" in page
        assert c.get(f"{prefix}/login", follow_redirects=False).headers["location"] == f"{prefix}/find"


def test_finds_the_one_company(two):
    tag, comps = two
    c = TestClient(app)
    c.get("/portal")
    r = c.post("/portal/find", data={"email": f"only-south-{tag}@example.com", "password": PW})
    assert r.status_code == 200 and "Only South" in r.text and comps["South"][2] in r.text
    assert c.get("/portal").status_code == 200  # stays signed in, at the right company
    i = TestClient(app)
    r = i.post("/investor/find", data={"email": f"inv-north-{tag}@example.com", "password": PW})
    assert "Investor North" in r.text


def test_choose_when_in_two_companies(two):
    tag, comps = two
    c = TestClient(app)
    r = c.post("/portal/find", data={"email": f"both-{tag}@example.com", "password": PW})
    assert "Choose a lender" in r.text and comps["North"][2] in r.text and comps["South"][2] in r.text
    assert "Both Places" not in r.text  # not signed in yet
    r = c.post("/portal/find/pick", data={"slug": comps["North"][1]})
    assert "Both Places LLC" in r.text and comps["North"][2] in r.text
    # a slug that wasn't offered goes nowhere
    c2 = TestClient(app)
    c2.post("/portal/find", data={"email": f"only-north-{tag}@example.com", "password": PW})
    r = c2.post("/portal/find/pick", data={"slug": comps["South"][1]}, follow_redirects=False)
    assert r.headers["location"] == "/portal/find"


def test_wrong_password_and_unknown_email_look_the_same(two):
    tag, comps = two
    c = TestClient(app)
    a = c.post("/portal/find", data={"email": f"only-north-{tag}@example.com", "password": "nope-nope-1"}).text
    b = c.post("/portal/find", data={"email": f"nobody-{tag}@example.com", "password": "nope-nope-1"}).text
    assert "Invalid email or password" in a and "Invalid email or password" in b
    for _ in range(6):
        r = c.post("/portal/find", data={"email": f"only-north-{tag}@example.com", "password": "nope-nope-1"})
    assert "Too many" in r.text or "try again" in r.text.lower()
    r = c.post("/portal/find", data={"email": f"only-north-{tag}@example.com", "password": PW})
    assert "Only North" not in r.text  # locked out even with the right password


def test_forgot_without_company(two, monkeypatch):
    tag, comps = two
    sent = []
    monkeypatch.setattr(pa, "send_reset", lambda db, kind, email, ip="": sent.append(email) or True)
    c = TestClient(app)
    r = c.post("/portal/find/forgot", data={"email": f"both-{tag}@example.com"})
    assert "we've emailed a link" in r.text and len(sent) >= 2  # asked in every company


def test_links_with_a_company_still_go_straight_there(two):
    tag, comps = two
    c = TestClient(app)
    page = c.get(f"/portal/login?c={comps['North'][1]}").text
    assert 'action="/portal/login"' in page and comps["North"][2] in page
