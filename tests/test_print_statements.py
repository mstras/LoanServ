"""Borrower statements: one combined PDF for printing and mailing."""
import io
import uuid
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.db import SystemSession, company_session
from app.main import app
from app.models import AuditLog, Borrower, Statement
from app.security import hash_password
from app.services import documents
from app.services.boarding import board_loan
from app.system_models import Company, User

ON = date(2026, 12, 15)


@pytest.fixture
def env():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"pr-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"pr-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Print Co {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"Print Co {tag}").one()
        slug, key = comp.slug, comp.db_key
        s.close()
        staff.post("/switch-company", data={"slug": slug})
        db = company_session(key, slug)
        for i, name in enumerate(["Zephyr Holdings", "Acorn Builders", "Maple Street LLC"]):
            b = Borrower(name=name, email=f"b{i}-{tag}@example.com")
            db.add(b)
            db.flush()
            board_loan(db, loan_number=f"P{i}-{tag}", borrower_id=b.id, original_principal="100000",
                       note_rate="0.10", term_months=24, funding_date=date(2026, 1, 1),
                       first_payment_date=date(2026, 2, 1))
        db.commit()
        db.close()
        yield staff, slug, key, tag


def _run(staff):
    staff.post("/statements/run", data={"statement_date": ON.isoformat()})  # no SMTP in tests: none emailed


def _pages(pdf: bytes):
    return PdfReader(io.BytesIO(pdf)).pages


def test_one_pdf_sorted_by_borrower(env):
    staff, slug, key, tag = env
    _run(staff)
    db = company_session(key, slug)
    sts = db.query(Statement).filter(Statement.statement_date == ON).all()
    per = {st.loan.borrower.name: len(PdfReader(st.pdf_path).pages) for st in sts}
    db.close()
    page = staff.get("/statements").text
    assert "Download as one PDF" in page and "3 statements, 3 not emailed" in page
    r = staff.get(f"/statements/print.pdf?on={ON.isoformat()}&only=all")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.headers["x-statements"] == "3" and "statements-2026-12-15.pdf" in r.headers["content-disposition"]
    pages = _pages(r.content)
    assert len(pages) == sum(per.values())
    text = [p.extract_text() for p in pages]
    order = [n for n in ("Acorn Builders", "Maple Street LLC", "Zephyr Holdings")
             for i, t in enumerate(text) if n in t and (i == 0 or n not in text[i - 1])]
    assert order == ["Acorn Builders", "Maple Street LLC", "Zephyr Holdings"]
    db = company_session(key, slug)
    assert db.query(AuditLog).filter(AuditLog.action == "statement.print").count() == 1
    db.close()


def test_only_not_emailed_and_newest_per_loan(env):
    staff, slug, key, tag = env
    _run(staff)
    _run(staff)  # ran twice: each loan has two statements for the date; only the newest is printed
    db = company_session(key, slug)
    from app.models import now
    acorn = [st for st in db.query(Statement) if st.loan.borrower.name == "Acorn Builders"]
    for st in acorn:
        st.emailed_at = now()
    db.commit()
    db.close()
    r = staff.get(f"/statements/print.pdf?on={ON.isoformat()}&only=paper")
    assert r.headers["x-statements"] == "2" and "not-emailed" in r.headers["content-disposition"]
    text = " ".join(p.extract_text() for p in _pages(r.content))
    assert "Acorn Builders" not in text and "Maple Street LLC" in text
    assert staff.get(f"/statements/print.pdf?on={ON.isoformat()}&only=all").headers["x-statements"] == "3"


def test_duplex_starts_each_statement_on_a_new_sheet(env):
    staff, slug, key, tag = env
    _run(staff)
    plain = _pages(staff.get(f"/statements/print.pdf?on={ON.isoformat()}&only=all").content)
    duplex = _pages(staff.get(f"/statements/print.pdf?on={ON.isoformat()}&only=all&duplex=1").content)
    db = company_session(key, slug)
    counts = [len(PdfReader(st.pdf_path).pages) for st in db.query(Statement)]
    db.close()
    assert len(plain) == sum(counts) and len(duplex) == sum(c + c % 2 for c in counts) and len(duplex) % 2 == 0


def test_missing_files_and_empty_dates(env):
    staff, slug, key, tag = env
    _run(staff)
    db = company_session(key, slug)
    st = db.query(Statement).first()
    Path(st.pdf_path).unlink()
    db.close()
    r = staff.get(f"/statements/print.pdf?on={ON.isoformat()}&only=all")
    assert r.headers["x-statements"] == "2" and r.headers["x-statements-missing"] == "1"
    r = staff.get("/statements/print.pdf?on=2001-01-01&only=all")
    assert "No statements to print" in r.text
    assert "Choose a statement date" in staff.get("/statements/print.pdf?on=").text
    assert documents.statement_batches(company_session(key, slug))[0]["count"] == 3
