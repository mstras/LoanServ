"""The activity ledger: every change recorded with who and when, secrets kept out, and tampering detected."""
import json
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import SystemSession, company_session
from app.main import app
from app.models import ActivityChange, ActivityEvent, Borrower
from app.security import hash_password
from app.services import ledger
from app.services.boarding import board_loan
from app.system_models import Company, Membership, User


@pytest.fixture
def env():
    tag = uuid.uuid4().hex[:6]
    s = SystemSession()
    s.add(User(email=f"ac-{tag}@example.com", password_hash=hash_password("pw"), is_superadmin=True))
    s.commit()
    s.close()
    with TestClient(app) as staff:
        staff.post("/login", data={"email": f"ac-{tag}@example.com", "password": "pw"})
        staff.post("/admin/companies", data={"name": f"Ledger Co {tag}", "then": "setup"})
        s = SystemSession()
        comp = s.query(Company).filter(Company.name == f"Ledger Co {tag}").one()
        slug, key, cid = comp.slug, comp.db_key, comp.id
        s.close()
        staff.post("/switch-company", data={"slug": slug})
        db = company_session(key, slug)
        b = Borrower(name="Ledger Borrower LLC", email=f"lb-{tag}@example.com",
                     portal_password_hash=hash_password("a-good-pass1"))
        db.add(b)
        db.flush()
        loan = board_loan(db, loan_number=f"LG-{tag}", borrower_id=b.id, original_principal="100000",
                          note_rate="0.12", term_months=60, funding_date=date(2026, 1, 1),
                          first_payment_date=date(2026, 2, 1))
        db.commit()
        lid, bid = loan.id, b.id
        db.close()
        yield {"staff": staff, "slug": slug, "key": key, "tag": tag, "lid": lid, "bid": bid, "cid": cid}


def _db(e):
    return company_session(e["key"], e["slug"])


def test_staff_change_is_recorded_with_who_when_and_where(env):
    staff = env["staff"]
    db = _db(env)
    n0 = db.query(ActivityEvent).count()
    db.close()
    staff.post(f"/loans/{env['lid']}/payment", data={"amount": "750", "effective_date": "2026-03-01",
                                                      "method": "check", "reference": "991"},
               headers={"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/120.0 Safari/537.36",
                        "x-forwarded-for": "203.0.113.9"})
    db = _db(env)
    evs = db.query(ActivityEvent).filter(ActivityEvent.id > n0).order_by(ActivityEvent.id).all()
    assert evs and {e.actor for e in evs} == {f"ac-{env['tag']}@example.com"}
    assert {e.actor_kind for e in evs} == {"staff"} and {e.ip for e in evs} == {"203.0.113.9"}
    assert len({e.request_id for e in evs}) == 1 and evs[0].request == f"POST /loans/{env['lid']}/payment"
    assert any(f"Payment posted on loan LG-{env['tag']}: $750.00 by check" in e.summary for e in evs)
    assert all(e.loan_id == env["lid"] for e in evs if e.loan_id)
    chs = db.query(ActivityChange).filter(ActivityChange.event_id.in_([e.id for e in evs])).all()
    pay = next(c for c in chs if c.entity == "transactions" and c.op == "create")
    assert json.loads(pay.fields)["amount"] == [None, "750.00"] and pay.label.startswith("Payment $750.00")
    loan_edit = next(c for c in chs if c.entity == "loans" and c.op == "update")
    assert json.loads(loan_edit.fields)["last_payment_amount"] == ["0.00", "750.00"]
    db.close()
    page = staff.get(f"/activity?loan={env['lid']}").text
    assert "Payment posted on loan" in page and "203.0.113.9" in page and "Chrome on Windows" in page
    assert "Last payment amount" in page


def test_rolled_back_changes_leave_no_entry(env):
    db = _db(env)
    n0 = db.query(ActivityEvent).count()
    db.add(Borrower(name="Never Saved"))
    db.flush()  # written in the transaction…
    db.rollback()  # …and gone with it
    assert db.query(ActivityEvent).count() == n0
    db.close()


def test_secrets_are_never_written(env):
    db = _db(env)
    n0 = db.query(ActivityEvent).count()
    b = db.get(Borrower, env["bid"])
    b.portal_password_hash = hash_password("another-pass1")
    b.portal_invite_token = "secret-token-value"
    b.tin_enc = "gAAAAencryptedvalue"
    db.commit()
    rows = db.query(ActivityChange).join(ActivityEvent).filter(ActivityEvent.id > n0).all()
    blob = " ".join(r.fields for r in rows)
    assert "secret-token-value" not in blob and "gAAAA" not in blob and "$2b$" not in blob and "pbkdf2" not in blob
    fields = json.loads(rows[0].fields)
    assert fields["portal_password_hash"] == ["(hidden)", "(changed)"] and fields["tin_enc"] == ["(hidden)", "(changed)"]
    db.close()


def test_portal_changes_belong_to_the_borrower(env):
    db = _db(env)
    email = db.get(Borrower, env["bid"]).email
    n0 = db.query(ActivityEvent).count()
    db.close()
    with TestClient(app) as p:
        p.get(f"/portal/login?c={env['slug']}")
        p.post("/portal/login", data={"email": email, "password": "a-good-pass1"})
        p.post("/portal/password", data={"current": "a-good-pass1", "new": "a-better-pass2"})
    db = _db(env)
    signin = db.query(ActivityEvent).filter(ActivityEvent.id > n0, ActivityEvent.summary == "Portal sign-in").first()
    assert signin.actor == f"{email} (borrower portal)" and signin.actor_kind == "visitor"
    ev = db.query(ActivityEvent).filter(ActivityEvent.id > n0, ActivityEvent.actor_kind == "borrower").first()
    assert ev is not None and ev.actor == "Ledger Borrower LLC (borrower portal)" and ev.actor_id == str(env["bid"])
    db.close()


def test_background_work_and_bulk_imports(env):
    db = _db(env)
    n0 = db.query(ActivityEvent).count()
    with ledger.acting_as("System (nightly job)"):
        db.get(Borrower, env["bid"]).phone = "(555) 010-1111"
        db.commit()
    with ledger.acting_as("someone@example.com", "staff", bulk=True, request="TMO import"):
        for i in range(30):
            db.add(Borrower(name=f"Imported {i}"))
            db.flush()
        ledger.finish_bulk(db, "Test import")
        db.commit()
    evs = db.query(ActivityEvent).filter(ActivityEvent.id > n0).order_by(ActivityEvent.id).all()
    assert evs[0].actor == "System (nightly job)" and evs[0].actor_kind == "system"
    assert len(evs) == 2 and evs[-1].summary == "Test import" and evs[-1].changes_count == 1
    assert db.query(ActivityChange).filter_by(event_id=evs[-1].id).one().label == "30 borrower records created"
    db.close()


def test_tampering_is_detected(env):
    staff = env["staff"]
    db = _db(env)
    for i in range(3):
        db.get(Borrower, env["bid"]).phone = f"(555) 010-000{i}"
        db.commit()
    assert ledger.verify(db)["ok"]
    ev = db.query(ActivityEvent).order_by(ActivityEvent.id.desc()).offset(1).first()
    actor = ev.actor
    # someone edits an old entry directly in the database
    db.execute(text("UPDATE activity_events SET actor = 'someone else' WHERE id = :i"), {"i": ev.id})
    db.commit()
    res = ledger.verify(db)
    assert not res["ok"] and res["bad_id"] == ev.id and "changed after" in res["reason"]
    page = staff.post("/activity/verify", follow_redirects=True).text
    assert "The ledger has been tampered with." in page and f"entry #{ev.id}" in page
    # put it back, then remove a whole entry instead
    db.execute(text("UPDATE activity_events SET actor = :a WHERE id = :i"), {"a": actor, "i": ev.id})
    db.commit()
    assert ledger.verify(db)["ok"]
    db.execute(text("DELETE FROM activity_changes WHERE event_id = :i"), {"i": ev.id})
    db.execute(text("DELETE FROM activity_events WHERE id = :i"), {"i": ev.id})
    db.commit()
    res = ledger.verify(db)
    assert not res["ok"] and res["bad_id"] > ev.id and "removed" in res["reason"]
    db.close()


def test_changing_a_field_value_breaks_the_chain(env):
    db = _db(env)
    db.get(Borrower, env["bid"]).phone = "(555) 010-2222"
    db.commit()
    ch = db.query(ActivityChange).order_by(ActivityChange.id.desc()).first()
    db.execute(text("UPDATE activity_changes SET fields = :f WHERE id = :i"),
               {"f": ch.fields.replace("2222", "3333"), "i": ch.id})
    db.commit()
    assert not ledger.verify(db)["ok"]
    db.close()


def test_pages_export_and_access(env):
    staff = env["staff"]
    t = staff.get("/activity").text
    assert "Verify the ledger" in t and "Latest fingerprint" in t
    assert staff.get(f"/activity?record=borrowers:{env['bid']}").status_code == 200
    assert "No activity matches these filters." in staff.get("/activity?q=zzzz-no-such-thing").text
    csv_ = staff.get(f"/activity.csv?loan={env['lid']}")
    assert csv_.status_code == 200 and csv_.text.startswith("Entry,Time (UTC)")
    assert staff.get("/reports/audit", follow_redirects=False).headers["location"] == "/activity"
    # staff without the admin role can't see it
    s = SystemSession()
    u = User(email=f"ro-{env['tag']}@example.com", password_hash=hash_password("pw"))
    s.add(u)
    s.flush()
    s.add(Membership(user_id=u.id, company_id=env["cid"], role="staff"))
    s.commit()
    s.close()
    with TestClient(app) as c:
        c.post("/login", data={"email": f"ro-{env['tag']}@example.com", "password": "pw"})
        assert c.get("/activity").status_code == 403
        assert "/activity" not in c.get("/").text

