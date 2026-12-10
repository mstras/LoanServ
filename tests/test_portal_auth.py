"""Portal sign-in: invites and resets with expiry, several records per email, lock-outs, two-step codes."""
import os
import re
import sys
import uuid
from datetime import timedelta

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import SystemSession, company_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Borrower, Investor, now  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services import portal_auth as pa  # noqa: E402
from app.system_models import Company, User  # noqa: E402


@pytest.fixture
def env():
    pa.per_email.reset(), pa.per_ip.reset(), pa.sends.reset()
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"boss-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"boss-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Portal {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"Portal {tag}").one()
        slug, key = comp.slug, comp.db_key
        s.close()
        staff.post("/switch-company", data={"slug": slug})
        db = company_session(key, slug)
        email = f"owner-{tag}@example.com"
        b1, b2 = Borrower(name="Maple Street LLC", email=email), Borrower(name="Beta Road LLC", email=email.upper())
        inv = Investor(name="Pat Investor", email=f"inv-{tag}@example.com")
        db.add_all([b1, b2, inv])
        db.commit()
        ids = b1.id, b2.id, inv.id
        db.close()
        yield staff, slug, key, email, ids
    pa.per_email.reset(), pa.per_ip.reset(), pa.sends.reset()


def _link(text, prefix):
    m = re.search(prefix + r"/invite/([A-Za-z0-9_\-]+)", text)
    assert m, text[:400]
    return m.group(1)


def test_invite_reset_multi_account_and_disable(env):
    staff, slug, key, email, (b1, b2, inv) = env
    # staff can only send links now (no SMTP in tests -> the page shows the link)
    tok = _link(staff.post(f"/borrowers/{b1}/portal", data={"action": "invite"}).text, "/portal")
    assert staff.post(f"/borrowers/{b1}/portal", data={"action": "password", "password": "x" * 12}).status_code == 200
    with TestClient(app) as p:
        assert p.get(f"/portal/login?c={slug}").status_code == 200
        r = p.post(f"/portal/invite/{tok}", data={"password": "short", "confirm": "short"})
        assert "at least 10" in r.text
        r = p.post(f"/portal/invite/{tok}", data={"password": "a-good-pass1", "confirm": "a-good-pass1"})
        assert "Maple Street LLC" in r.text
        assert "expired" in p.get(f"/portal/invite/{tok}").text  # single use
    # second LLC on the same email: invite + set, then sign-in reaches both with a picker
    tok2 = _link(staff.post(f"/borrowers/{b2}/portal", data={"action": "invite"}).text, "/portal")
    with TestClient(app) as p:
        p.get(f"/portal/login?c={slug}")
        p.post(f"/portal/invite/{tok2}", data={"password": "a-good-pass1", "confirm": "a-good-pass1"})
        p.get("/portal/logout")
        r = p.post("/portal/login", data={"email": email, "password": "a-good-pass1"})
        assert "Choose an account" in r.text and "Beta Road LLC" in r.text
        assert "Beta Road LLC" in p.get(f"/portal/switch/{b2}").text
        assert p.get("/portal/switch/999999").status_code == 404
        # removing access signs them out immediately
        staff.post(f"/borrowers/{b2}/portal", data={"action": "disable"})
        r = p.get("/portal")
        assert "Borrower sign in" in r.text or r.url.path.endswith("/login")


def test_forgot_password_and_expiry(env):
    staff, slug, key, email, (b1, b2, inv) = env
    db = company_session(key, slug)
    b = db.get(Borrower, b1)
    b.portal_password_hash = hash_password("old-password1")
    db.commit()
    sent = {}
    real = pa.et.send_system
    pa.et.send_system = lambda db_, k, to, ctx, **kw: (sent.update(ctx) or (True, ""))
    try:
        with TestClient(app) as p:
            p.get(f"/portal/login?c={slug}")
            r = p.post("/portal/forgot", data={"email": email})
            assert "If" in r.text and "emailed a link" in r.text
            tok = _link(sent["reset_link"], "/portal")
            assert sent["account_count"] == 1  # only records that already have portal access
            r = p.post("/portal/forgot", data={"email": "nobody@example.com"})
            assert "emailed a link" in r.text  # same answer either way
            r = p.post(f"/portal/invite/{tok}", data={"password": "new-password1", "confirm": "new-password1"})
            assert "Maple Street LLC" in r.text
    finally:
        pa.et.send_system = real
    # an expired link is refused
    db.expire_all()
    b = db.get(Borrower, b1)
    b.portal_invite_token, b.portal_token_expires = "x" * 43, now() - timedelta(minutes=1)
    db.commit()
    db.close()
    with TestClient(app) as p:
        p.get(f"/portal/login?c={slug}")
        assert "expired" in p.get("/portal/invite/" + "x" * 43).text


def test_lockout_after_failed_sign_ins(env):
    staff, slug, key, email, (b1, b2, inv) = env
    with TestClient(app) as p:
        p.get(f"/portal/login?c={slug}")
        for _ in range(5):
            r = p.post("/portal/login", data={"email": email, "password": "wrong"})
        assert "Too many failed" in r.text
        r = p.post("/portal/login", data={"email": email, "password": "anything"})
        assert "Too many failed" in r.text


def test_investor_two_step(env, monkeypatch):
    staff, slug, key, email, (b1, b2, inv) = env
    db = company_session(key, slug)
    i = db.get(Investor, inv)
    i.portal_password_hash = hash_password("investor-pass1")
    db.commit()
    iemail = i.email
    db.close()
    codes = []
    monkeypatch.setattr(pa, "smtp_configured", lambda: True)
    monkeypatch.setattr(pa.et, "send_system", lambda db_, k, to, ctx, **kw: (codes.append(ctx.get("code")), (True, ""))[1])
    with TestClient(app) as p:
        p.get(f"/investor/login?c={slug}")
        r = p.post("/investor/login", data={"email": iemail, "password": "investor-pass1"})
        assert "Check your email" in r.text and codes[-1]
        assert "t right" in p.post("/investor/verify", data={"code": "000000" if codes[-1] != "000000" else "111111"}).text
        r = p.post("/investor/verify", data={"code": codes[-1], "remember": "1"})
        assert "Pat Investor" in r.text
        assert p.cookies.get("ls_device_investor")
        p.get("/investor/logout")
        n = len(codes)
        r = p.post("/investor/login", data={"email": iemail, "password": "investor-pass1"})
        assert "Pat Investor" in r.text and len(codes) == n  # remembered device: no new code


def test_email_lookup_is_exact_not_a_pattern(env):
    """A typed "%" or "_" must not match other people's records (a reset sent to many accounts)."""
    staff, slug, key, email, (b1, b2, inv) = env
    db = company_session(key, slug)
    try:
        assert {b.id for b in pa.records(db, pa.BORROWER, email)} == {b1, b2}  # case-insensitive, exact
        local, domain = email.split("@")
        for typed in ("%", f"%@{domain}", f"{local[:-1]}_@{domain}", f"{local}%"):
            assert pa.records(db, pa.BORROWER, typed) == [], typed
    finally:
        db.close()
