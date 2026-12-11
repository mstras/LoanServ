"""Long lists: paging, sorting and search on Loans, Borrowers and Investors."""
import re
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.db import SystemSession, company_session
from app.main import app
from app.models import Borrower, Investor
from app.security import hash_password
from app.services import listing
from app.services.boarding import board_loan
from app.system_models import Company, User


@pytest.fixture(scope="module")
def big():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"ls-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    staff = TestClient(app)
    staff.__enter__()
    staff.post("/login", data={"email": f"ls-{tag}@example.com", "password": "pw"})
    staff.post("/admin/companies", data={"name": f"Big Co {tag}", "then": "setup"})
    s = SystemSession()
    comp = s.query(Company).filter(Company.name == f"Big Co {tag}").one()
    slug, key = comp.slug, comp.db_key
    s.close()
    staff.post("/switch-company", data={"slug": slug})
    db = company_session(key, slug)
    for i in range(120):
        b = Borrower(name=f"Borrower {i:03d}", email=f"b{i}-{tag}@example.com")
        db.add(b)
        db.flush()
        board_loan(db, loan_number=f"L{i:03d}", borrower_id=b.id, original_principal=str(10000 + i * 1000),
                   note_rate="0.10", term_months=24, funding_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1))
    for i in range(60):
        db.add(Investor(name=f"Investor {i:02d}", email=f"i{i}-{tag}@example.com"))
    db.commit()
    db.close()
    yield staff
    staff.__exit__(None, None, None)


def _loan_numbers(html):
    return re.findall(r'<a (?:class="loanno" )?href="/loans/\d+">(L\d{3})</a>', html)


def test_loans_are_paged(big):
    r = big.get("/loans").text
    assert "1–50 of 120 loans" in r and len(_loan_numbers(r)) == 50 and _loan_numbers(r)[0] == "L000"
    assert "120 loans</td>" in r  # the total row counts every matching loan
    r = big.get("/loans?page=3").text
    assert "101–120 of 120 loans" in r and _loan_numbers(r)[-1] == "L119"
    assert len(_loan_numbers(big.get("/loans?per=25").text)) == 25
    assert "101–120 of 120" in big.get("/loans?page=99").text  # past the end: the last page


def test_loans_sort_by_any_column(big):
    r = big.get("/loans?sort=principal&dir=desc").text
    assert _loan_numbers(r)[:2] == ["L119", "L118"] and 'aria-sort="descending"' in r
    assert _loan_numbers(big.get("/loans?sort=borrower").text)[0] == "L000"
    assert _loan_numbers(big.get("/loans?sort=nonsense").text)[0] == "L000"  # unknown: by loan number
    # page links keep the sort
    assert "sort=principal" in re.search(r'href="([^"]*page=2[^"]*)"', big.get("/loans?sort=principal&dir=desc").text).group(1)


def test_search_still_works(big):
    r = big.get("/loans?q=Borrower 007").text
    assert _loan_numbers(r) == ["L007"] and "1–1 of 1 loans" in r


def test_borrowers_and_investors_paged_and_sorted(big):
    r = big.get("/borrowers").text
    assert "1–50 of 120 borrowers" in r
    r = big.get("/borrowers?sort=name&dir=desc").text
    assert re.findall(r'>(Borrower \d{3})</a>', r)[0] == "Borrower 119"
    r = big.get("/investors?per=25&page=2").text
    assert "26–50 of 60 investors" in r
    r = big.get("/investors?q=Investor 05").text
    assert "1–1 of 1 investors" in r


def test_helpers():
    p = listing.page_of(list(range(7)), 2, 25)
    assert (p["page"], p["pages"], p["per"]) == (1, 1, 25)
    assert listing.page_of([], 1, 50)["first"] == 0
    assert listing.page_numbers(6, 40) == [1, None, 4, 5, 6, 7, 8, None, 40]
    rows, key, desc = listing.sort_rows([{"v": None}, {"v": 2}, {"v": 1}], "v", False, {"v": lambda r: r["v"]}, "v")
    assert [r["v"] for r in rows] == [1, 2, None]  # blanks last


def test_search(big):
    staff = big
    r = staff.get("/search?q=L007", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/loans/")
    page = staff.get("/search?q=Borrower 01").text
    assert "<h2>Loans</h2>" in page and "<h2>Borrowers</h2>" in page and "Borrower 012" in page
    page = staff.get("/search?q=Borrower").text
    assert "Showing the first 25 loans" in page and "See all matching borrowers" in page
    assert "Nothing matches" in staff.get("/search?q=zzzz-nothing").text
    assert 'role="search"' in staff.get("/loans").text  # in the sidebar on every page


def test_flash_wording_and_labels():
    from app.deps import group_problems
    from app.templating import label

    class Req:
        session: dict = {}
    from app.deps import flash
    r = Req()
    r.session = {}
    flash(r, "statement failed: smtp not configured")
    flash(r, "Saved.", details=["a", "b"])
    assert r.session["flash"][0][1] == "Statement failed: smtp not configured."
    assert r.session["flash"][1] == ["ok", "Saved.", ["a", "b"]]
    assert group_problems(["HL-1: no email", "HL-2: no email", "HL-3: bounced", "oops"]) == [
        "No email: HL-1, HL-2", "Bounced: HL-3", "oops"]
    assert label("paid_off") == "Paid off" and label("ach") == "ACH" and label("cancelled") == "Canceled"
