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
