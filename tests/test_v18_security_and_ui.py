"""v1.8 security hardening and UI/UX regression tests."""
import base64
import json
import struct
import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.db import SystemSession, company_session
from app.main import app
from app.models import Borrower, Investor, Participation, Setting
from app.security import hash_password
from app.services import backup_crypto as bc
from app.services import portal_auth as pa
from app.services import updates
from app.services.boarding import board_loan
from app.system_models import Company, Membership, User

PW_A = "first-pass-1234"
PW_B = "bravo-pass-5678"


@pytest.fixture
def two_cos():
    pa.per_email.reset()
    pa.per_ip.reset()
    pa.sends.reset()
    pa.twofa_fails.reset()
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"v18-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    cos = {}
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"v18-{tag}@example.com", "password": "pw"})
        for label in ("A", "B"):
            staff.post("/admin/companies", data={"name": f"SecCo {label} {tag}", "then": "setup"})
            s = SystemSession()
            comp = s.query(Company).filter(Company.name == f"SecCo {label} {tag}").one()
            cos[label] = (comp.db_key, comp.slug, comp.id)
            s.close()
        yield staff, tag, cos
    pa.per_email.reset()
    pa.per_ip.reset()
    pa.sends.reset()
    pa.twofa_fails.reset()


def test_cross_company_switch_and_session_isolation(two_cos):
    staff, tag, cos = two_cos
    key_a, slug_a, _ = cos["A"]
    key_b, slug_b, _ = cos["B"]
    email = f"shared-{tag}@example.com"
    db_a = company_session(key_a, slug_a)
    ba1 = Borrower(name="Harbor One LLC", email=email, portal_password_hash=hash_password(PW_A))
    ba2 = Borrower(name="Harbor Two LLC", email=email, portal_password_hash=hash_password(PW_A))
    db_a.add_all([ba1, ba2])
    db_a.commit()
    ba2_id = ba2.id
    db_a.close()

    db_b = company_session(key_b, slug_b)
    bb1 = Borrower(name="Victim B1 LLC", email=f"vic1-{tag}@example.com", portal_password_hash=hash_password(PW_B))
    bb2 = Borrower(name="Victim B2 LLC", email=f"vic2-{tag}@example.com", portal_password_hash=hash_password(PW_B))
    db_b.add_all([bb1, bb2])
    db_b.commit()
    db_b.close()

    with TestClient(app) as p:
        p.get(f"/portal/login?c={slug_a}")
        r = p.post("/portal/login", data={"email": email, "password": PW_A})
        assert "Choose an account" in r.text
        # Attempting to switch across companies via ?c=slug_b must fail (404) and never expose Victim B2.
        r = p.get(f"/portal/switch/{ba2_id}?c={slug_b}")
        assert r.status_code == 404
        assert "Victim B2" not in r.text


def test_2fa_cookie_replay_and_cross_company_blocked(two_cos, monkeypatch):
    staff, tag, cos = two_cos
    key_a, slug_a, _ = cos["A"]
    key_b, slug_b, _ = cos["B"]
    iemail = f"inv2fa-{tag}@example.com"

    db_a = company_session(key_a, slug_a)
    db_a.add(Investor(name="Inv A", email=iemail, portal_password_hash=hash_password(PW_A)))
    db_a.commit()
    db_a.close()

    db_b = company_session(key_b, slug_b)
    db_b.add(Investor(name="Inv B Secret", email=f"other-{tag}@example.com", portal_password_hash=hash_password(PW_B)))
    db_b.commit()
    db_b.close()

    codes = []
    monkeypatch.setattr(pa, "smtp_configured", lambda: True)
    monkeypatch.setattr(pa.et, "send_system", lambda db_, k, to, ctx, **kw: (codes.append(ctx.get("code")), (True, ""))[1])

    with TestClient(app) as p:
        p.get(f"/investor/login?c={slug_a}")
        r = p.post("/investor/login", data={"email": iemail, "password": PW_A})
        assert "Check your email" in r.text and codes
        code = codes[-1]
        saved_cookie = p.cookies.get("loanserv")
        assert saved_cookie

        # Cross-company verify attempt must not sign into Company B
        r_cross = p.post(f"/investor/verify?c={slug_b}", data={"code": code})
        assert "Inv B Secret" not in r_cross.text

        # Replaying the pre-verify cookie after 5 wrong guesses must be rejected server-side
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            p.cookies.set("loanserv", saved_cookie)
            p.post(f"/investor/verify?c={slug_a}", data={"code": wrong})
        p.cookies.set("loanserv", saved_cookie)
        r_after = p.post(f"/investor/verify?c={slug_a}", data={"code": code})
        assert "Inv A" not in r_after.text


def test_portal_find_only_grants_password_matched_records(two_cos):
    staff, tag, cos = two_cos
    key_a, slug_a, _ = cos["A"]
    email = f"multi-{tag}@example.com"
    db_a = company_session(key_a, slug_a)
    b1 = Borrower(name="Allowed LLC", email=email, portal_password_hash=hash_password(PW_A))
    b2 = Borrower(name="Different Password LLC", email=email, portal_password_hash=hash_password(PW_B))
    db_a.add_all([b1, b2])
    db_a.commit()
    b2_id = b2.id
    db_a.close()

    with TestClient(app) as p:
        r = p.post("/portal/find", data={"email": email, "password": PW_A})
        assert "Allowed LLC" in r.text
        assert "Different Password LLC" not in r.text
        assert p.get(f"/portal/switch/{b2_id}").status_code == 404


def test_backup_crypto_rejects_oom_scrypt_params(tmp_path):
    bad = tmp_path / "oom.lsbackup"
    header = {
        "encryption": {
            "cipher": "AES-256-GCM",
            "kdf": "scrypt",
            "n": 2 ** 20,
            "r": 32,
            "p": 16,
            "salt": base64.b64encode(b"0" * 16).decode(),
            "nonce_prefix": base64.b64encode(b"1" * 8).decode(),
        }
    }
    raw = json.dumps(header).encode()
    bad.write_bytes(bc.MAGIC + struct.pack(">I", len(raw)) + raw)
    with pytest.raises(bc.Damaged, match="unsupported settings"):
        bc.decrypt_file(bad, tmp_path / "out.zip", "correct horse battery")


def test_activity_csv_neutralizes_formula_injection(two_cos):
    staff, tag, cos = two_cos
    _, slug_a, _ = cos["A"]
    staff.post("/switch-company", data={"slug": slug_a})
    staff.post("/borrowers/save", data={"name": "=CMD|' /C calc'!A0", "email": f"csv-{tag}@example.com"},
               headers={"user-agent": "=HYPERLINK(\"http://evil\",\"click\")"})
    csv_resp = staff.get("/activity.csv")
    assert csv_resp.status_code == 200
    assert "'=HYPERLINK" in csv_resp.text


def test_security_headers_and_csrf_origin_checks(two_cos):
    staff, tag, cos = two_cos
    r = staff.get("/healthz")
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("referrer-policy") == "same-origin"

    # Cross-origin POST must be blocked with 403
    r_bad_origin = staff.post("/switch-company", data={"slug": cos["A"][1]},
                              headers={"origin": "https://evil.example"})
    assert r_bad_origin.status_code == 403

    r_bad_sfs = staff.post("/switch-company", data={"slug": cos["A"][1]},
                           headers={"sec-fetch-site": "cross-site"})
    assert r_bad_sfs.status_code == 403


def test_staff_session_invalidated_on_password_change(two_cos):
    staff, tag, cos = two_cos
    _, slug_a, cid_a = cos["A"]
    email = f"worker-{tag}@example.com"
    s = SystemSession()
    u = User(email=email, password_hash=hash_password("initial-pw1"))
    s.add(u)
    s.flush()
    s.add(Membership(user_id=u.id, company_id=cid_a, role="staff"))
    s.commit()
    uid = u.id
    s.close()

    with TestClient(app) as worker:
        assert worker.post("/login", data={"email": email, "password": "initial-pw1"}).status_code == 200
        assert worker.get("/").status_code == 200
        # Superadmin resets worker's password
        staff.post("/admin/users", data={"id": str(uid), "email": email, "password": "rotated-lantern-orchid",
                                         "active": "1", f"role_{cid_a}": "staff"})
        # Old worker session must be kicked back to /login
        r = worker.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_forgot_password_rate_limit_blocks_after_threshold(two_cos, monkeypatch):
    _, tag, cos = two_cos
    _, slug_a, _ = cos["A"]
    sent = []
    monkeypatch.setattr(pa, "send_reset", lambda db, kind, email, ip="": sent.append(email) or True)
    with TestClient(app) as p:
        p.get(f"/portal/login?c={slug_a}")
        for i in range(pa.per_ip.limit + 3):
            p.post("/portal/forgot", data={"email": f"u{i}@example.com"})
    assert len(sent) == pa.per_ip.limit


def test_updates_rejects_non_github_url(monkeypatch):
    monkeypatch.setattr(updates, "ENABLED", True)
    updates._state.update(latest="v99.0.0", url="javascript:alert(1)", next=9e12, running=False)
    info = updates.available()
    assert info is not None and info["url"].startswith("https://github.com/")


def test_ui_search_json_dashboard_loan_and_portals_render(two_cos):
    staff, tag, cos = two_cos
    key_a, slug_a, _ = cos["A"]
    staff.post("/switch-company", data={"slug": slug_a})
    db = company_session(key_a, slug_a)
    b = Borrower(name=f"UI Borrower {tag}", email=f"uib-{tag}@example.com", portal_password_hash=hash_password(PW_A))
    inv = Investor(name=f"UI Investor {tag}", email=f"uii-{tag}@example.com", portal_password_hash=hash_password(PW_A))
    db.add_all([b, inv])
    db.flush()
    loan = board_loan(db, loan_number=f"UI-{tag}", borrower_id=b.id, original_principal="250000",
                      note_rate="0.11", term_months=12, funding_date=date(2026, 1, 1),
                      first_payment_date=date(2026, 2, 1), commitment="400000")
    db.add(Participation(loan_id=loan.id, investor_id=inv.id, pct=Decimal("0.6")))
    for k in ("portal_enabled", "investor_portal_enabled"):
        db.merge(Setting(key=k, value="1"))
    db.commit()
    lid = loan.id
    db.close()

    # Search JSON endpoint for Command Palette
    js = staff.get(f"/search?format=json&q=UI-{tag}")
    assert js.status_code == 200
    payload = js.json()
    assert payload["loans"] and payload["loans"][0]["loan_number"] == f"UI-{tag}"

    # Dashboard renders new aging bar, attention queue, and 6-month collections
    dash = staff.get("/")
    assert dash.status_code == 200
    assert "Portfolio aging" in dash.text and "Needs attention" in dash.text and "6-month collections" in dash.text

    # Loan overview renders commitment bar, quick-fill chips, and syndicate coverage bar
    ov = staff.get(f"/loans/{lid}")
    assert ov.status_code == 200
    assert "Construction commitment" in ov.text and "Syndicate coverage" in ov.text and "data-fill-amount" in ov.text

    # Borrower portal renders hero action card
    with TestClient(app) as bp:
        bp.get(f"/portal/login?c={slug_a}")
        r = bp.post("/portal/login", data={"email": f"uib-{tag}@example.com", "password": PW_A})
        assert r.status_code == 200 and "portal-hero" in r.text

    # Investor portal renders capital allocation bar and blended yield
    with TestClient(app) as ip:
        ip.get(f"/investor/login?c={slug_a}")
        r = ip.post("/investor/login", data={"email": f"uii-{tag}@example.com", "password": PW_A})
        assert r.status_code == 200 and "Capital allocation" in r.text and "blended" in r.text
