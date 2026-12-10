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
    assert "Uploaded 1 file" in r.text and "Skipped" in r.text and "big.pdf" in r.text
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
