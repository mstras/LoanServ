"""Regression tests for v1.9 code review security fixes (C1, C2, C7, H2, H3, H10, M4, L1)."""
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import config
from app.db import SystemSession, company_session
from app.main import app
from app.models import Borrower, Investor, Loan
from app.security import hash_password
from app.services import branding, email_templates as et
from app.services import portal_auth as pa
from app.services.boarding import board_loan
from app.system_models import Company, Membership, User
from app.templating import _pdf_url_fetcher, render_string


@pytest.fixture
def sec_env():
    pa.per_email.reset()
    pa.per_ip.reset()
    pa.sends.reset()
    pa.twofa_fails.reset()
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    admin = User(email=f"v19-admin-{tag}@example.com", password_hash=hash_password("admin-pass-1"), is_superadmin=True)
    staff_u = User(email=f"v19-staff-{tag}@example.com", password_hash=hash_password("staff-pass-1"))
    ro_u = User(email=f"v19-ro-{tag}@example.com", password_hash=hash_password("ro-pass-1234"))
    s.add_all([admin, staff_u, ro_u])
    s.commit()
    aid, sid, rid = admin.id, staff_u.id, ro_u.id
    s.close()
    with TestClient(app) as c_admin:
        c_admin.post("/login", data={"email": f"v19-admin-{tag}@example.com", "password": "admin-pass-1"})
        c_admin.post("/admin/companies", data={"name": f"ReviewCo {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"ReviewCo {tag}").one()
        slug, key, cid = comp.slug, comp.db_key, comp.id
        s.add(Membership(user_id=sid, company_id=cid, role="staff"))
        s.add(Membership(user_id=rid, company_id=cid, role="readonly"))
        s.commit()
        s.close()
        c_admin.post("/switch-company", data={"slug": slug})
        yield {
            "admin": c_admin, "tag": tag, "slug": slug, "key": key, "cid": cid,
            "admin_email": f"v19-admin-{tag}@example.com",
            "staff_email": f"v19-staff-{tag}@example.com",
            "ro_email": f"v19-ro-{tag}@example.com",
        }


def test_c1_template_sandbox_and_admin_only_editing(sec_env):
    # |attr filter and __dunder__ access are blocked in email_templates
    with pytest.raises(et.TemplateError):
        et.check("{{ ''|attr('__class__') }}")
    with pytest.raises(et.TemplateError):
        et.check("{{ x.__class__ }}")
    assert "attr" not in et.env.filters and "format" not in et.env.filters

    # Non-admin staff cannot edit system or custom templates
    with TestClient(app) as staff:
        staff.post("/login", data={"email": sec_env["staff_email"], "password": "staff-pass-1"})
        assert staff.get("/notifications/templates/auto/portal_login_code").status_code == 403
        assert staff.post("/notifications/templates/save",
                          data={"key": "portal_login_code", "subject": "Hi", "body": "Body"}).status_code == 403


def test_c2_pdf_html_escaping_url_fetcher_and_svg_validation(sec_env, tmp_path):
    # PDF templates escape raw HTML in company settings instead of emitting unescaped markup
    html = render_string(
        "pdf/payoff.html",
        s={"company_name": "TestCo", "company_address": '<link rel="attachment" href="file:///etc/passwd">\nLine 2',
           "payoff_wire_instructions": "<script>alert(1)</script>", "payoff_disclosures": "<img src=http://evil/>"},
        loan=Loan(loan_number="L-1", note_rate=0, maturity_date=date(2027, 1, 1), next_due_date=date(2026, 2, 1),
                  interest_method="30/360", accrual_from=date(2026, 1, 1)),
        b=Borrower(name="B"), brand=None, issued=date(2026, 1, 1), payoff_date=date(2026, 1, 15),
        expires=date(2026, 1, 30), interest_from=date(2026, 1, 1), interest_new=0, interest_prior=0,
        q={"items": {"principal": 0, "interest": 0, "prepayment_penalty": 0, "late_fees": 0, "fees": 0,
                     "suspense_credit": 0, "escrow_credit": 0}},
        charges=[], extra=[], charge_total=0, total=0, per_diem=0, late_warning=None, terms=[],
        payable_to="TestCo", signer="Dept", properties=[],
    )
    assert '<link rel="attachment"' not in html and "&lt;link rel=" in html
    assert "<script>" not in html and "<img src=http://evil/>" not in html

    # Custom WeasyPrint url_fetcher blocks network URLs and local files outside company branding/
    allowed = tmp_path / "branding"
    allowed.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("top-secret")
    fetcher = _pdf_url_fetcher(allowed)
    with pytest.raises(ValueError):
        fetcher("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ValueError):
        fetcher(secret.resolve().as_uri())

    # SVG logo validation rejects <image>, <foreignObject>, external href, and @import
    with pytest.raises(ValueError):
        branding.save(sec_env["slug"], "logo", b'<svg><image href="file:///etc/passwd"/></svg>')
    with pytest.raises(ValueError):
        branding.save(sec_env["slug"], "logo", b'<svg><foreignObject><body/></foreignObject></svg>')
    with pytest.raises(ValueError):
        branding.save(sec_env["slug"], "logo", b'<svg><style>@import url("http://evil/x.css");</style></svg>')


def test_c7_secrets_not_leaked_to_readonly_or_ledger(sec_env):
    from app.models import AchBatch, ActivityChange, EmailLog
    from app.services.common import send_email

    db = company_session(sec_env["key"], sec_env["slug"])
    b = Borrower(name="Secret Borr", email=f"secb-{sec_env['tag']}@example.com")
    db.add(b)
    db.flush()
    # 2FA code subject is redacted in EmailLog and ActivityChange
    send_email(db, b.email, "Your Co sign-in code: 987654", "Code 987654", "portal_login_code")
    batch = AchBatch(kind="debit", effective_date=date(2026, 3, 1), content="101 SECRETACCT123456789",
                     entry_count=1, total=100, created_by="admin", file_name="test.txt")
    db.add(batch)
    db.commit()
    bid, batch_id = b.id, batch.id
    logs = db.query(EmailLog).filter(EmailLog.kind == "portal_login_code").all()
    assert logs and all("987654" not in l.subject for l in logs)
    changes = db.query(ActivityChange).all()
    blob = " ".join(c.fields for c in changes)
    assert "SECRETACCT123456789" not in blob and "987654" not in blob
    db.close()

    # Readonly cannot download raw NACHA batch or see raw NACHA content
    with TestClient(app) as ro:
        ro.post("/login", data={"email": sec_env["ro_email"], "password": "ro-pass-1234"})
        assert ro.get(f"/ach/batches/{batch_id}/download").status_code == 403
        page = ro.get(f"/ach/batches/{batch_id}").text
        assert "SECRETACCT123456789" not in page

    # Invite fallback renders directly without storing live token in session cookie
    r = sec_env["admin"].post(f"/borrowers/{bid}/portal", data={"action": "invite"}, follow_redirects=False)
    assert r.status_code == 200 and "/portal/invite/" in r.text


def test_h2_notification_attachment_and_portal_storage_boundaries(sec_env):
    from app.models import InvestorStatement, Notification

    db = company_session(sec_env["key"], sec_env["slug"])
    b = Borrower(name="Boundary Borr", email=f"hb-{sec_env['tag']}@example.com")
    inv = Investor(name="Boundary Inv", email=f"hi-{sec_env['tag']}@example.com",
                   portal_password_hash=hash_password("inv-good-pass1"))
    db.add_all([b, inv])
    db.flush()
    st = InvestorStatement(investor_id=inv.id, period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
                           pdf_path="")
    db.add(st)
    db.commit()
    bid, st_id, iemail = b.id, st.id, inv.email
    db.close()

    # Create a private file outside notifications/ (inside documents/)
    priv = config.STORAGE_DIR / sec_env["slug"] / "documents" / "1" / "private.pdf"
    priv.parent.mkdir(parents=True, exist_ok=True)
    priv.write_bytes(b"%PDF-1.4 secret")

    sec_env["admin"].post(
        "/notifications/send",
        data={"audience": "borrower", "mode": "selected", f"pick_{bid}": "1", f"r_{bid}": "1",
              "subject": "Hi", "body": "Body", "attachment_path": str(priv)},
    )
    db = company_session(sec_env["key"], sec_env["slug"])
    n = db.query(Notification).order_by(Notification.id.desc()).first()
    assert n is not None and n.attachment_path == ""
    db.close()

    # Empty pdf_path on InvestorStatement returns 404 (not 500 IsADirectoryError)
    with TestClient(app) as ip:
        ip.get(f"/investor/login?c={sec_env['slug']}")
        ip.post("/investor/login", data={"email": iemail, "password": "inv-good-pass1"})
        assert ip.get(f"/investor/statements/{st_id}.pdf").status_code == 404


def test_h3_company_admin_cannot_demote_superadmin_or_overwrite_backup_pw(sec_env):
    from app.services.common import get_settings

    # Create a non-superadmin company admin
    s = SystemSession()
    ca = User(email=f"cadmin-{sec_env['tag']}@example.com", password_hash=hash_password("cadmin-pass-1"))
    s.add(ca)
    s.flush()
    s.add(Membership(user_id=ca.id, company_id=sec_env["cid"], role="admin"))
    s.commit()
    s.close()

    with TestClient(app) as cadmin:
        cadmin.post("/login", data={"email": f"cadmin-{sec_env['tag']}@example.com", "password": "cadmin-pass-1"})
        cadmin.post("/settings/users", data={"email": sec_env["admin_email"], "role": "readonly"})
        # Superadmin must still have full admin access in this company
        assert sec_env["admin"].get("/settings").status_code == 200
        # POST /settings must not overwrite backup_password_enc
        cadmin.post("/settings", data={"section": "company", "backup_password_enc": "corrupted-value",
                                       "section_keys": "investor_portal_enabled"})
        db = company_session(sec_env["key"], sec_env["slug"])
        st = get_settings(db)
        assert st.get("backup_password_enc") == ""
        assert st.get("portal_enabled") == "1"  # substring match must not toggle portal_enabled off
        db.close()


def test_h10_proxy_ip_isolation_and_secure_remember_cookie(sec_env, monkeypatch):
    pa.per_ip.reset()
    pa.per_email.reset()
    # Different X-Forwarded-For client IPs behind a trusted proxy must not lock each other out
    for i in range(pa.per_ip.limit + 2):
        sec_env["admin"].post("/login", data={"email": f"x{i}@example.com", "password": "bad"},
                              headers={"x-forwarded-for": "198.51.100.10"})
    assert pa.per_ip.locked("ip:198.51.100.10") > 0
    assert pa.per_ip.locked("ip:198.51.100.20") == 0

    # Remember cookie respects config.SECURE_COOKIES behind HTTP upstream proxy
    db = company_session(sec_env["key"], sec_env["slug"])
    inv = Investor(name="Sec Cookie Inv", email=f"sc-{sec_env['tag']}@example.com",
                   portal_password_hash=hash_password("good-inv-pass1"))
    db.add(inv)
    db.commit()
    iemail = inv.email
    db.close()
    codes = []
    monkeypatch.setattr(pa, "smtp_configured", lambda: True)
    monkeypatch.setattr(pa.et, "send_system", lambda db_, k, to, ctx, **kw: (codes.append(ctx.get("code")), (True, ""))[1])
    monkeypatch.setattr(config, "SECURE_COOKIES", True)
    with TestClient(app) as p:
        p.get(f"/investor/login?c={sec_env['slug']}")
        p.post("/investor/login", data={"email": iemail, "password": "good-inv-pass1"})
        r = p.post("/investor/verify", data={"code": codes[-1], "remember": "1"}, follow_redirects=False)
        set_cookies = [v for k, v in r.headers.multi_items() if k.lower() == "set-cookie" and "ls_device_investor=" in v]
        assert set_cookies and "secure" in set_cookies[0].lower()


def test_m4_portal_password_change_invalidates_other_sessions_and_l1_no_slug_leak(sec_env):
    db = company_session(sec_env["key"], sec_env["slug"])
    b = Borrower(name="PwRotate LLC", email=f"pwr-{sec_env['tag']}@example.com",
                 portal_password_hash=hash_password("old-portal-pass1"))
    db.add(b)
    db.commit()
    bemail = b.email
    db.close()

    with TestClient(app) as p1, TestClient(app) as p2:
        p1.get(f"/portal/login?c={sec_env['slug']}")
        p1.post("/portal/login", data={"email": bemail, "password": "old-portal-pass1"})
        p2.get(f"/portal/login?c={sec_env['slug']}")
        p2.post("/portal/login", data={"email": bemail, "password": "old-portal-pass1"})
        assert p1.get("/portal").status_code == 200 and p2.get("/portal").status_code == 200
        # p1 changes password -> p1 stays signed in, p2 is immediately signed out
        p1.post("/portal/password", data={"current": "old-portal-pass1", "new": "new-portal-pass2"})
        assert p1.get("/portal").status_code == 200
        r2 = p2.get("/portal", follow_redirects=False)
        assert r2.status_code == 303 and "/portal/login" in r2.headers["location"]

    # L1: failed /portal/find must not leak an active company slug in manifest link
    with TestClient(app) as anon:
        r = anon.post("/portal/find", data={"email": "nobody-anywhere@example.com", "password": "wrong-password1"})
        assert f"?c={sec_env['slug']}" not in r.text
