"""Loan documents: multi-file upload with types, view/download, edit, delete, permissions."""
import os
import uuid
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import SystemSession, company_session
from app.main import app
from app.models import AuditLog, Borrower, Document
from app.security import hash_password
from app.services import loan_docs
from app.services.boarding import board_loan
from app.system_models import Company, Membership, User

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


@pytest.fixture
def env():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"docs-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.add(User(email=f"ro-{tag}@example.com", password_hash=hash_password("pw")))
    s.commit()
    s.close()
    staff = TestClient(app)
    staff.__enter__()
    staff.post("/login", data={"email": f"docs-{tag}@example.com", "password": "pw"})
    staff.post("/admin/companies", data={"name": f"Docs Co {tag}", "then": "setup"})
    s = SystemSession()
    comp = s.query(Company).filter(Company.name == f"Docs Co {tag}").one()
    ro = s.query(User).filter(User.email == f"ro-{tag}@example.com").one()
    s.add(Membership(user_id=ro.id, company_id=comp.id, role="readonly"))
    s.commit()
    slug, key = comp.slug, comp.db_key
    s.close()
    staff.post("/switch-company", data={"slug": slug})
    db = company_session(key, slug)
    b = Borrower(name="Doc Borrower LLC", email=f"b-{tag}@example.com")
    db.add(b)
    db.flush()
    loan = board_loan(db, loan_number=f"D-{tag}", borrower_id=b.id, original_principal="100000", note_rate="0.10",
                      term_months=12, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1))
    db.commit()
    lid = loan.id
    db.close()
    yield staff, slug, key, tag, lid
    staff.__exit__(None, None, None)


def _docs(key, slug, lid):
    db = company_session(key, slug)
    try:
        return db.query(Document).filter(Document.loan_id == lid).order_by(Document.id).all()
    finally:
        db.close()


def test_upload_several_files_with_a_type(env):
    staff, slug, key, tag, lid = env
    r = staff.post(f"/loans/{lid}/documents", data={"category": "title", "doc_date": "2026-03-04"},
                   files=[("files", ("title_policy.pdf", PDF, "application/pdf")),
                          ("files", ("Survey-map.png", b"\x89PNG\r\n\x1a\n" + b"0" * 50, "image/png"))])
    assert "Uploaded 2 files to Title &amp; escrow" in r.text
    docs = _docs(key, slug, lid)
    assert [(d.description, d.category, d.doc_date, d.size) for d in docs] == [
        ("Title policy", "title", date(2026, 3, 4), len(PDF)), ("Survey map", "title", date(2026, 3, 4), 58)]
    assert all(Path(d.path).exists() and d.uploaded_by.startswith("docs-") for d in docs)
    page = staff.get(f"/loans/{lid}?tab=documents").text
    assert "Title policy" in page and "Survey map" in page and 'class="count">2<' in page
    assert "Title &amp; escrow <span>2</span>" in page
    db = company_session(key, slug)
    assert db.query(AuditLog).filter(AuditLog.action == "document.upload").count() == 2
    db.close()


def test_same_name_twice_keeps_both_files(env):
    staff, slug, key, tag, lid = env
    for body in (b"%PDF first", b"%PDF second"):
        staff.post(f"/loans/{lid}/documents", data={"category": "note", "description": "Note"},
                   files={"files": ("note.pdf", body, "application/pdf")})
    docs = _docs(key, slug, lid)
    assert len(docs) == 2 and docs[0].path != docs[1].path
    assert [Path(d.path).read_bytes() for d in docs] == [b"%PDF first", b"%PDF second"]


def test_view_inline_only_for_safe_types(env):
    staff, slug, key, tag, lid = env
    staff.post(f"/loans/{lid}/documents", files=[("files", ("deed.pdf", PDF, "application/pdf")),
                                                  ("files", ("page.html", b"<script>alert(1)</script>", "text/html")),
                                                  ("files", ("logo.svg", b"<svg onload=alert(1)/>", "image/svg+xml"))])
    pdf, html, svg = _docs(key, slug, lid)
    r = staff.get(f"/loans/documents/{pdf.id}?view=1")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")
    for d in (html, svg):
        r = staff.get(f"/loans/documents/{d.id}?view=1")
        assert r.headers["content-type"] == "application/octet-stream"
        assert r.headers["content-disposition"].startswith("attachment")
        assert r.headers["x-content-type-options"] == "nosniff"
    page = staff.get(f"/loans/{lid}?tab=documents").text
    assert f"/loans/documents/{pdf.id}?view=1" in page and f"/loans/documents/{html.id}?view=1" not in page


def test_edit_and_delete(env):
    staff, slug, key, tag, lid = env
    staff.post(f"/loans/{lid}/documents", files={"files": ("scan.pdf", PDF, "application/pdf")})
    (d,) = _docs(key, slug, lid)
    staff.post(f"/loans/documents/{d.id}/edit", data={"description": "Recorded deed of trust",
                                                      "category": "security", "doc_date": "2025-12-01"})
    (d2,) = _docs(key, slug, lid)
    assert (d2.description, d2.category, d2.doc_date) == ("Recorded deed of trust", "security", date(2025, 12, 1))
    path = Path(d2.path)
    r = staff.post(f"/loans/documents/{d.id}/delete")
    assert "Deleted scan.pdf" in r.text and not path.exists() and _docs(key, slug, lid) == []
    assert staff.get(f"/loans/documents/{d.id}").status_code == 404


def test_limits_and_bad_input(env, monkeypatch):
    staff, slug, key, tag, lid = env
    assert "Choose one or more files" in staff.post(f"/loans/{lid}/documents", data={}).text
    monkeypatch.setattr(loan_docs, "MAX_BYTES", 10)
    r = staff.post(f"/loans/{lid}/documents", files=[("files", ("big.pdf", b"x" * 11, "application/pdf")),
                                                      ("files", ("ok.pdf", b"x" * 5, "application/pdf"))])
    assert "Uploaded 1 file" in r.text and "skipped" in r.text and "big.pdf" in r.text
    assert [d.file_name for d in _docs(key, slug, lid)] == ["ok.pdf"]
    assert not any("big.pdf" in p.name for p in Path(_docs(key, slug, lid)[0].path).parent.iterdir())
    staff.post(f"/loans/{lid}/documents", data={"category": "nonsense"},
               files={"files": ("../../evil name;.pdf", b"x", "application/pdf")})
    d = _docs(key, slug, lid)[-1]
    assert d.category == "other" and d.file_name == "evil name_.pdf" and "/documents/" in d.path
    assert staff.post("/loans/999999/documents", files={"files": ("a.pdf", b"x", "application/pdf")}).status_code == 404


def test_read_only_can_view_but_not_change(env):
    staff, slug, key, tag, lid = env
    staff.post(f"/loans/{lid}/documents", files={"files": ("note.pdf", PDF, "application/pdf")})
    (d,) = _docs(key, slug, lid)
    ro = TestClient(app)
    ro.post("/login", data={"email": f"ro-{tag}@example.com", "password": "pw"})
    page = ro.get(f"/loans/{lid}?tab=documents").text
    assert "Note" in page and "Drop files here" not in page and "/delete" not in page
    assert ro.get(f"/loans/documents/{d.id}").status_code == 200
    assert ro.post(f"/loans/{lid}/documents", files={"files": ("x.pdf", b"x", "application/pdf")}).status_code == 403
    assert ro.post(f"/loans/documents/{d.id}/delete").status_code == 403
    assert len(_docs(key, slug, lid)) == 1


def test_helpers():
    assert loan_docs.describe("deed_of-trust.pdf") == "Deed of trust"
    assert loan_docs.describe("Promissory Note - signed.pdf") == "Promissory Note - signed"
    assert loan_docs.safe_name("C:\\Users\\x\\My Note!.PDF") == "My Note_.PDF"
    assert loan_docs.kind("a.XLSX") == "sheet" and loan_docs.inline_type("a.svg") is None
    assert os.path.basename(str(loan_docs.safe_name(""))) == "file"


def test_type_detected_from_file_name(env):
    staff, slug, key, tag, lid = env
    names = ["Recorded_Deed_of_Trust.pdf", "Promissory Note - signed.pdf", "Hazard insurance binder.pdf",
             "ALTA settlement statement.pdf", "Personal Guaranty.pdf", "Draw 3 inspection.jpg", "photo.jpg"]
    r = staff.post(f"/loans/{lid}/documents", data={"category": "auto"},
                   files=[("files", (n, PDF, "application/pdf")) for n in names])
    assert "Uploaded 7 files<" in r.text or "Uploaded 7 files" in r.text
    got = {d.file_name: d.category for d in _docs(key, slug, lid)}
    assert got == {"Recorded_Deed_of_Trust.pdf": "security", "Promissory Note - signed.pdf": "note",
                   "Hazard insurance binder.pdf": "insurance", "ALTA settlement statement.pdf": "closing",
                   "Personal Guaranty.pdf": "guaranty", "Draw 3 inspection.jpg": "construction",
                   "photo.jpg": "other"}


# ------------------------------------------------------------------ sharing in the portals
def _portal_people(key, slug, lid, tag):
    from app.models import Investor, Loan, Participation
    from app.services import portal_auth as pa
    pa.per_email.reset(), pa.per_ip.reset()
    db = company_session(key, slug)
    loan = db.get(Loan, lid)
    owner = loan.borrower
    owner.email = f"own-{tag}@example.com"
    other = Borrower(name="Other Borrower LLC", email=f"other-{tag}@example.com")
    inv = Investor(name="In The Loan", email=f"in-{tag}@example.com")
    outsider = Investor(name="Not In The Loan", email=f"out-{tag}@example.com")
    db.add_all([other, inv, outsider])
    db.flush()
    db.add(Participation(loan_id=lid, investor_id=inv.id, balance="50000"))
    for p in (owner, other, inv, outsider):
        p.portal_password_hash = hash_password("a-good-pass1")
    db.commit()
    db.close()
    return owner.email, other.email, inv.email, outsider.email


def _signin(prefix, slug, email):
    c = TestClient(app)
    c.get(f"/{prefix}/login?c={slug}")
    r = c.post(f"/{prefix}/login", data={"email": email, "password": "a-good-pass1"})
    assert r.status_code == 200 and "Sign in" not in r.text[:2000], r.text[:500]
    return c


def test_share_with_borrower_and_investors(env):
    staff, slug, key, tag, lid = env
    owner, other, inv, outsider = _portal_people(key, slug, lid, tag)
    staff.post(f"/loans/{lid}/documents", data={"category": "security", "share_borrower": "1"},
               files={"files": ("Recorded Deed of Trust.pdf", PDF, "application/pdf")})
    staff.post(f"/loans/{lid}/documents", data={"category": "appraisal", "share_investors": "1"},
               files={"files": ("Appraisal.pdf", PDF, "application/pdf")})
    staff.post(f"/loans/{lid}/documents", data={"category": "entity"},
               files={"files": ("Borrower ID.pdf", PDF, "application/pdf")})
    deed, appraisal, private = _docs(key, slug, lid)
    assert (deed.share_borrower, deed.share_investors, deed.shared_at is not None) == (True, False, True)
    page = staff.get(f"/loans/{lid}?tab=documents").text
    assert "Shared in portals <span>2</span>" in page and page.count(">Borrower</span>") == 1

    b = _signin("portal", slug, owner)
    home = b.get("/portal").text
    assert "Recorded Deed of Trust" in home and "Appraisal" not in home and "Borrower ID" not in home
    r = b.get(f"/portal/documents/{deed.id}?view=1")
    assert r.status_code == 200 and r.content == PDF and r.headers["content-disposition"].startswith("inline")
    assert b.get(f"/portal/documents/{appraisal.id}").status_code == 404   # investors only
    assert b.get(f"/portal/documents/{private.id}").status_code == 404     # not shared
    nb = _signin("portal", slug, other)
    assert "Recorded Deed of Trust" not in nb.get("/portal").text
    assert nb.get(f"/portal/documents/{deed.id}").status_code == 404       # someone else's loan

    i = _signin("investor", slug, inv)
    home = i.get("/investor").text
    assert "Loan documents" in home and "Appraisal" in home and "Recorded Deed of Trust" not in home
    assert i.get(f"/investor/documents/{appraisal.id}").status_code == 200
    assert i.get(f"/investor/documents/{deed.id}").status_code == 404
    o = _signin("investor", slug, outsider)
    assert "Appraisal" not in o.get("/investor").text
    assert o.get(f"/investor/documents/{appraisal.id}").status_code == 404

    # stop sharing: gone from the portal at once; logged
    staff.post(f"/loans/documents/{deed.id}/edit", data={"description": deed.description, "category": "security"})
    assert b.get(f"/portal/documents/{deed.id}").status_code == 404
    assert "Recorded Deed of Trust" not in b.get("/portal").text
    db = company_session(key, slug)
    assert db.query(AuditLog).filter(AuditLog.action == "document.share").count() == 1
    assert db.query(AuditLog).filter(AuditLog.action == "portal.document").count() >= 2
    db.close()


def test_save_payoff_statement_and_share(env):
    staff, slug, key, tag, lid = env
    owner, *_ = _portal_people(key, slug, lid, tag)
    page = staff.get(f"/loans/{lid}/payoff?on=2026-06-15").text
    assert "Save to loan documents" in page
    r = staff.post(f"/loans/{lid}/payoff/save", data={"on": "2026-06-15", "share_borrower": "1"})
    assert "Payoff statement saved" in r.text and "shared with borrower" in r.text
    (d,) = _docs(key, slug, lid)
    assert d.category == "payoff" and d.share_borrower and Path(d.path).read_bytes()[:4] == b"%PDF"
    assert d.description == "Payoff statement — payoff date 06/15/2026"
    b = _signin("portal", slug, owner)
    assert "Payoff statement" in b.get("/portal").text
    assert b.get(f"/portal/documents/{d.id}").content[:4] == b"%PDF"


def test_portal_off_hides_investor_documents(env):
    staff, slug, key, tag, lid = env
    owner, other, inv, outsider = _portal_people(key, slug, lid, tag)
    staff.post(f"/loans/{lid}/documents", data={"share_investors": "1"},
               files={"files": ("Appraisal.pdf", PDF, "application/pdf")})
    (d,) = _docs(key, slug, lid)
    i = _signin("investor", slug, inv)
    assert i.get(f"/investor/documents/{d.id}").status_code == 200
    db = company_session(key, slug)
    from app.services.common import set_setting
    set_setting(db, "investor_portal_enabled", "0")
    db.commit()
    db.close()
    assert i.get(f"/investor/documents/{d.id}").status_code == 404
    page = staff.get(f"/loans/{lid}?tab=documents").text
    assert "the investor portal is off" in page


# ------------------------------------------------------------------ "email them that it's ready"
@pytest.fixture
def outbox(monkeypatch):
    from app.services import email_templates as et
    sent = []

    def fake(db, to, subject, body, kind, loan_id=None, attachments=None, html=None):
        sent.append({"to": to, "subject": subject, "body": body, "kind": kind, "attachments": attachments})
        return True, ""
    monkeypatch.setattr(et, "send_email", fake)
    return sent


def test_email_when_shared(env, outbox):
    staff, slug, key, tag, lid = env
    owner, other, inv, outsider = _portal_people(key, slug, lid, tag)
    from app.models import Investor, Participation
    db = company_session(key, slug)
    no_account = Investor(name="No Portal Yet", email=f"np-{tag}@example.com")
    db.add(no_account)
    db.flush()
    db.add(Participation(loan_id=lid, investor_id=no_account.id, balance="10000"))
    db.commit()
    db.close()
    # not ticked: no email
    staff.post(f"/loans/{lid}/documents", data={"share_borrower": "1"},
               files={"files": ("Recorded Deed of Trust.pdf", PDF, "application/pdf")})
    assert outbox == []
    # borrower, ticked
    r = staff.post(f"/loans/{lid}/documents", data={"share_borrower": "1", "notify": "1", "category": "payoff"},
                   files={"files": ("Release of lien.pdf", PDF, "application/pdf")})
    assert "emailed 1 person" in r.text
    (m,) = outbox
    assert m["to"] == owner and m["kind"] == "document_shared" and m["attachments"] is None
    assert "A new document for loan" in m["subject"] and "Release of lien (Payoff & release)" in m["body"]
    assert "/portal?c=" in m["body"] and "Recorded Deed" not in m["body"]
    outbox.clear()
    # two files to investors: one email each, both files listed; no portal account -> skipped, outsider never
    r = staff.post(f"/loans/{lid}/documents", data={"share_investors": "1", "notify": "1"},
                   files=[("files", ("Appraisal 2026.pdf", PDF, "application/pdf")),
                          ("files", ("Draw 2 inspection.pdf", PDF, "application/pdf"))])
    assert [x["to"] for x in outbox] == [inv]
    assert outbox[0]["subject"].startswith("New documents") and "Appraisal 2026" in outbox[0]["body"] \
        and "Draw 2 inspection" in outbox[0]["body"] and "/investor?c=" in outbox[0]["body"]
    assert "No Portal Yet" in r.text  # told who wasn't emailed
    outbox.clear()
    # editing: saving an already-shared document again emails nobody; newly sharing emails only the new audience
    deed = [d for d in _docs(key, slug, lid) if d.file_name.startswith("Recorded")][0]
    staff.post(f"/loans/documents/{deed.id}/edit", data={"description": deed.description, "category": "security",
                                                         "share_borrower": "1", "notify": "1"})
    assert outbox == []
    staff.post(f"/loans/documents/{deed.id}/edit", data={"description": deed.description, "category": "security",
                                                         "share_borrower": "1", "share_investors": "1", "notify": "1"})
    assert [(x["to"], x["kind"]) for x in outbox] == [(inv, "document_shared_investor")]
    db = company_session(key, slug)
    assert db.query(AuditLog).filter(AuditLog.action == "document.notify").count() == 3
    db.close()


def test_no_email_when_the_portal_is_off(env, outbox):
    staff, slug, key, tag, lid = env
    _portal_people(key, slug, lid, tag)
    db = company_session(key, slug)
    from app.services.common import set_setting
    set_setting(db, "portal_enabled", "0")
    db.commit()
    db.close()
    staff.post(f"/loans/{lid}/payoff/save", data={"on": "2026-06-15", "share_borrower": "1", "notify": "1"})
    assert outbox == []
    assert len(_docs(key, slug, lid)) == 1


def test_shared_email_templates_are_editable(env):
    staff, slug, key, tag, lid = env
    page = staff.get("/notifications/templates").text
    assert "Document shared with borrower" in page and "Document shared with investor" in page
    assert staff.get("/notifications/templates/auto/document_shared").status_code == 200
