"""Staff sign-in security: forced password change, two-factor, password rules, sessions, confirming it's you, ledger."""
import html
import os
import re
import sys
import uuid
from datetime import timedelta
from types import SimpleNamespace

os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ["ENABLE_SCHEDULER"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.db import SystemSession, company_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ActivityEvent, Investor, Setting  # noqa: E402
from app.security import check_password, hash_password  # noqa: E402
from app.services import passwords, portal_auth, staff_auth as sa, totp  # noqa: E402
from app.system_models import Company, Membership, RecoveryCode, StaffSession, User, now  # noqa: E402

PW = "copper-lantern-orchid"
NEW = "violet-canoe-marble"


@pytest.fixture(autouse=True)
def _clean_limits():
    for lim in (portal_auth.per_email, portal_auth.per_ip, sa.code_fails, sa.confirm_fails):
        lim.reset()
    yield
    s = SystemSession()
    sa.set_system_setting(s, sa.REQUIRE_2FA, "0")
    s.commit()
    s.close()


@pytest.fixture
def co():
    """A company with an admin, a staff user and a super admin."""
    from app.companies import create_company
    tag = uuid.uuid4().hex[:8]
    s = SystemSession()
    comp = create_company(s, f"Signin {tag}")
    out = SimpleNamespace(tag=tag, slug=comp.slug, key=comp.db_key, cid=comp.id, name=comp.name)
    for role in ("admin", "staff", "boss"):
        u = User(email=f"{role}-{tag}@example.com", password_hash=hash_password(PW), is_superadmin=role == "boss", last_company=comp.slug)
        s.add(u)
        s.flush()
        s.add(Membership(user_id=u.id, company_id=comp.id, role="staff" if role == "staff" else "admin"))
        setattr(out, role, SimpleNamespace(id=u.id, email=u.email))
    s.commit()
    s.close()
    return out


def sign_in(c, who, pw=PW):
    return c.post("/login", data={"email": who.email, "password": pw})


def user_of(who):
    s = SystemSession()
    try:
        return s.get(User, who.id)
    finally:
        s.close()


def edit_user(who, **kw):
    s = SystemSession()
    u = s.get(User, who.id)
    for k, v in kw.items():
        setattr(u, k, v)
    s.commit()
    s.close()


def edit_sessions(who, **kw):
    s = SystemSession()
    s.query(StaffSession).filter(StaffSession.user_id == who.id).update(kw)
    s.commit()
    s.close()


def ledger(co):
    db = company_session(co.key, co.slug)
    try:
        return [(e.actor, e.summary) for e in db.query(ActivityEvent).order_by(ActivityEvent.id)]
    finally:
        db.close()


def enable_2fa(who):
    """Turns two-factor on directly. Returns (secret, recovery codes); no code has been spent yet."""
    from app.security import encrypt
    s = SystemSession()
    u = s.get(User, who.id)
    secret = totp.new_secret()
    u.totp_secret_enc, u.totp_enabled, u.totp_last_step = encrypt(secret), True, 0
    codes = sa.new_recovery_codes(s, u)
    s.commit()
    s.close()
    return secret, codes


def code(secret, ahead=0):
    return totp.code_at(secret, totp.current_step() + ahead)


def wrong(secret):
    good = {code(secret, n) for n in (-2, -1, 0, 1, 2)}
    return next(c for c in ("000000", "111111", "222222", "333333", "444444", "555555") if c not in good)


# ------------------------------------------------------------------ password rules
def test_password_rules():
    ok = passwords.problem
    assert ok(PW, "a@example.com") == "" and ok("my dog eats 4 tacos", "a@example.com") == ""
    assert "at least 12" in ok("short-one", "")
    for weak in ("password1234", "P@ssw0rd2026!!", "Welcome2026!!", "qwertyuiop12", "123456789012", "monkeymonkey12",
                 "aaaaaaaaaaaaaa", "LoanServ2026!", "changeme12345", "1qaz2wsx3edc"):
        assert "too easy" in ok(weak, ""), weak
    assert "email" in ok("michelle-2026-loans", "michelle@example.com")
    assert "email" in ok("xx Jo@Example.com xx", "jo@example.com")
    assert "at most" in ok("x1-" * 30, "")


# ------------------------------------------------------------------ codes
def test_totp_matches_the_rfc_vectors():
    import base64
    secret = base64.b32encode(b"12345678901234567890").decode()
    for at, want in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert totp.code_at(secret, totp.current_step(at)) == want
        assert totp.matching_step(secret, want, 0, at) == totp.current_step(at)
    step = totp.current_step(59)
    assert totp.matching_step(secret, "287082", step, 59) is None  # spent
    assert totp.matching_step(secret, "287082", 0, 59 + 30) == step  # a slow clock
    assert totp.matching_step(secret, "287082", 0, 59 + 90) is None
    for junk in ("", "28708", "2870822", "abcdef", "２８７０８２"):
        assert totp.matching_step(secret, junk, 0, 59) is None


# ------------------------------------------------------------------ forced password change
def test_bootstrap_password_must_be_replaced(co, monkeypatch):
    for boot in ("change-me", "from-the-env-file"):
        monkeypatch.setattr(config, "ADMIN_PASSWORD", boot)
        edit_user(co.admin, password_hash=hash_password(boot), must_change_password=False)
        with TestClient(app) as c:
            r = sign_in(c, co.admin, boot)
            assert "Choose a new password" in r.text
            assert c.get("/loans", follow_redirects=False).headers["location"].startswith("/login")  # not signed in yet
            for bad in (boot, "short", "password123456"):
                r = c.post("/login/password", data={"password": bad, "confirm": bad})
                assert "flash err" in r.text
            assert "don&#39;t match" in c.post("/login/password", data={"password": NEW, "confirm": PW}).text
            r = c.post("/login/password", data={"password": NEW, "confirm": NEW})
            assert r.url.path == "/" and "Portfolio" in r.text
        u = user_of(co.admin)
        assert check_password(NEW, u.password_hash) and not u.must_change_password
        with TestClient(app) as c:
            assert sign_in(c, co.admin, NEW).url.path == "/"


def test_first_start_flags_the_first_admin():
    s = SystemSession()
    first = s.query(User).order_by(User.id).first()
    s.close()
    assert first.email == config.ADMIN_EMAIL and first.must_change_password


def test_admins_can_ask_for_a_new_password(co):
    email = f"temp-{co.tag}@example.com"
    with TestClient(app) as c:
        sign_in(c, co.boss)
        weak = c.post("/admin/users", data={"email": email, "password": "short", "active": "1"})
        assert "at least 12" in weak.text
        c.post("/admin/users", data={"email": email, "password": PW, "active": "1", "must_change_password": "1",
                                     f"role_{co.cid}": "staff"})
    with TestClient(app) as c:
        assert "Choose a new password" in c.post("/login", data={"email": email, "password": PW}).text


# ------------------------------------------------------------------ two-factor
def test_set_up_sign_in_and_replay(co):
    with TestClient(app) as c:
        sign_in(c, co.staff)
        page = c.get("/account/two-factor")
        assert "<svg" in page.text and page.headers["cache-control"] == "no-store"
        secret = re.search(r"<code[^>]*>([A-Z2-7 ]+)</code>", page.text).group(1).replace(" ", "")
        assert "isn&#39;t right" in c.post("/account/two-factor", data={"code": wrong(secret)}).text
        assert not user_of(co.staff).totp_enabled
        used = code(secret)
        done = c.post("/account/two-factor", data={"code": used})
        codes = re.search(r'<pre id="codes"[^>]*>(.*?)</pre>', done.text, re.S).group(1).split()
        assert len(codes) == 10 == len(set(codes)) and user_of(co.staff).totp_enabled
    s = SystemSession()
    stored = [r.code_hash for r in s.query(RecoveryCode).filter_by(user_id=co.staff.id)]
    assert len(stored) == 10 and not any(x in stored for x in codes)
    assert secret not in (s.get(User, co.staff.id).totp_secret_enc or "")
    s.close()

    with TestClient(app) as c:
        assert sign_in(c, co.staff).url.path == "/login/verify"
        assert c.get("/", follow_redirects=False).status_code == 303  # the password alone opens nothing
        assert "already used" in c.post("/login/verify", data={"code": used}).text  # spent while setting up
        assert c.post("/login/verify", data={"code": code(secret, 1)}).url.path == "/"
    with TestClient(app) as c:  # the code that just signed someone in doesn't work a second time
        sign_in(c, co.staff)
        assert "already used" in c.post("/login/verify", data={"code": code(secret, 1)}).text
        # recovery codes work once, however they're typed
        assert c.post("/login/verify", data={"code": codes[0].lower().replace("-", " ")}).url.path == "/"
        assert "9 left" in c.get("/account").text or "9 recovery codes left" in c.get("/account").text
    with TestClient(app) as c:
        sign_in(c, co.staff)
        assert "already used" in c.post("/login/verify", data={"code": codes[0]}).text


def test_wrong_codes_lock_the_account_even_with_a_replayed_cookie(co):
    secret, _ = enable_2fa(co.staff)
    with TestClient(app) as c:
        sign_in(c, co.staff)
        cookie = c.cookies.get("loanserv")
        for _ in range(5):
            c.cookies.clear()
            c.cookies.set("loanserv", cookie)
            r = c.post("/login/verify", data={"code": wrong(secret)})
        assert "Too many wrong codes" in r.text
        assert "Too many wrong codes" in c.post("/login/verify", data={"code": code(secret)}).text


def test_unfinished_sign_in_expires_and_dies_with_the_password(co, monkeypatch):
    secret, _ = enable_2fa(co.staff)
    with TestClient(app) as c:
        sign_in(c, co.staff)
        edit_user(co.staff, password_hash=hash_password(NEW))
        assert c.post("/login/verify", data={"code": code(secret)}).url.path == "/login"
        sign_in(c, co.staff, NEW)
        monkeypatch.setattr(sa, "PENDING_MINUTES", -1)
        assert c.post("/login/verify", data={"code": code(secret)}).url.path == "/login"


def test_required_for_all_staff(co):
    with TestClient(app) as boss, TestClient(app) as c:
        sign_in(boss, co.boss)
        assert "now required" in boss.post("/admin/users/require-2fa", data={"require": "1"}).text
        r = sign_in(c, co.staff)
        assert r.url.path == "/login/enroll" and "requires it for all staff" in r.text
        assert c.get("/loans", follow_redirects=False).headers["location"].startswith("/login")
        assert c.post("/login/continue", follow_redirects=False).headers["location"] == "/login/enroll"
        secret = re.search(r"<code[^>]*>([A-Z2-7 ]+)</code>", r.text).group(1).replace(" ", "")
        assert "Save your recovery codes" in c.post("/login/enroll", data={"code": code(secret)}).text
        assert c.post("/login/continue").url.path == "/"
        assert "can&#39;t be turned off" in c.post("/account/two-factor/off").text and user_of(co.staff).totp_enabled
        # only super admins change the rule
        assert c.post("/admin/users/require-2fa", data={}).status_code == 403


def test_admin_resets_and_their_limits(co):
    enable_2fa(co.staff)
    enable_2fa(co.boss)
    other = f"two-{co.tag}@example.com"
    s = SystemSession()
    from app.companies import create_company
    b = create_company(s, f"Other {co.tag}")
    u = User(email=other, password_hash=hash_password(PW))
    stranger = User(email=f"str-{co.tag}@example.com", password_hash=hash_password(PW))
    s.add_all([u, stranger])
    s.flush()
    s.add_all([Membership(user_id=u.id, company_id=co.cid, role="staff"), Membership(user_id=u.id, company_id=b.id, role="staff"),
               Membership(user_id=stranger.id, company_id=b.id, role="staff")])
    s.commit()
    both, strange = SimpleNamespace(id=u.id, email=other), SimpleNamespace(id=stranger.id, email=stranger.email)
    s.close()
    enable_2fa(both)
    enable_2fa(strange)
    with TestClient(app) as c:
        sign_in(c, co.admin)
        assert "super admin has to" in c.post(f"/settings/users/{both.id}/reset-2fa").text
        assert "super admin has to" in c.post(f"/settings/users/{co.boss.id}/reset-2fa").text
        assert c.post(f"/settings/users/{strange.id}/reset-2fa").status_code == 404
        assert "reset for" in c.post(f"/settings/users/{co.staff.id}/reset-2fa").text
    assert user_of(both).totp_enabled and user_of(co.boss).totp_enabled and user_of(strange).totp_enabled
    assert not user_of(co.staff).totp_enabled
    assert any(who == co.admin.email and "Two-factor sign-in reset" in what and co.staff.email in what for who, what in ledger(co))


def test_command_line_rescue(co, capsys):
    from app.staff import main
    enable_2fa(co.boss)
    assert main(["reset-2fa", co.boss.email.upper()]) == 0 and not user_of(co.boss).totp_enabled
    assert main(["reset-password", co.boss.email]) == 0
    temp = re.search(r": (\S+-\S+-\S+)\n", capsys.readouterr().out).group(1)
    with TestClient(app) as c:
        assert "Choose a new password" in sign_in(c, co.boss, temp).text
    assert main(["reset-2fa", "nobody@example.com"]) == 1
    assert any("command line" in who for who, _ in ledger(co))


# ------------------------------------------------------------------ sessions
def test_idle_and_absolute_timeouts(co):
    with TestClient(app) as c:
        sign_in(c, co.staff)
        edit_sessions(co.staff, last_seen=now() - timedelta(minutes=config.SESSION_IDLE_MINUTES - 1))
        assert c.get("/loans").url.path == "/loans"  # activity keeps it open
        edit_sessions(co.staff, last_seen=now() - timedelta(minutes=config.SESSION_IDLE_MINUTES + 1))
        r = c.get("/loans")
        assert r.url.path == "/login" and "no activity" in r.text and "next=/loans" in str(r.url)
        sign_in(c, co.staff)
        edit_sessions(co.staff, created_at=now() - timedelta(hours=config.SESSION_MAX_HOURS, minutes=1))
        assert "end after a set time" in c.get("/").text


def test_signing_out_ends_the_session_on_the_server(co):
    with TestClient(app) as c:
        sign_in(c, co.staff)
        cookie = c.cookies.get("loanserv")
        c.post("/logout")
        c.cookies.clear()
        c.cookies.set("loanserv", cookie)  # a copied cookie is worthless after signing out
        assert c.get("/", follow_redirects=False).headers["location"].startswith("/login")


def test_sign_out_everywhere_and_password_change(co):
    with TestClient(app) as a, TestClient(app) as b:
        sign_in(a, co.staff)
        sign_in(b, co.staff)
        assert a.get("/account").text.count("This device") == 1
        r = a.post("/account/password", data={"password": NEW, "confirm": NEW})
        assert "Password changed" in r.text  # still signed in here
        assert b.get("/", follow_redirects=False).status_code == 303
        sign_in(b, co.staff, NEW)
        b.post("/account/sign-out-everywhere")
        for c in (a, b):
            assert c.get("/", follow_redirects=False).status_code == 303


def test_read_only_people_can_look_after_their_account(co):
    s = SystemSession()
    s.query(Membership).filter_by(user_id=co.staff.id).update({"role": "readonly"})
    s.commit()
    s.close()
    with TestClient(app) as c:
        sign_in(c, co.staff)
        assert c.post("/borrowers/save", data={}).status_code == 403
        assert "Password changed" in c.post("/account/password", data={"password": NEW, "confirm": NEW}).text


# ------------------------------------------------------------------ confirming it's you
def stale(who):
    edit_sessions(who, confirmed_at=now() - timedelta(minutes=config.CONFIRM_MINUTES + 1))


def test_sensitive_actions_ask_again(co):
    """Every listed action is refused until the password is typed again, whatever the route."""
    db = company_session(co.key, co.slug)
    inv = Investor(name="Fund A", email="fund@example.com")
    db.add(inv)
    db.commit()
    iid = inv.id
    db.close()
    with TestClient(app) as c:
        sign_in(c, co.boss)
        stale(co.boss)
        for path, data in [
            ("/settings", {"section": "nacha", "nacha_company_id": "1"}),
            ("/settings", {"section": "company", "nacha_immediate_destination": "021000021"}),  # another section's name
            ("/ach/debit", {"eff": "2026-01-05"}), ("/ach/credit", {"eff": "2026-01-05"}),
            ("/settings/users", {"email": "x@example.com", "password": NEW}),
            (f"/settings/users/{co.staff.id}/remove", {}), (f"/settings/users/{co.staff.id}/reset-2fa", {}),
            ("/admin/users", {"id": str(co.staff.id), "email": co.staff.email}),
            ("/admin/users/require-2fa", {"require": "1"}), (f"/admin/users/{co.staff.id}/reset-2fa", {}),
            ("/settings/backups/x.zip/restore", {"mode": "replace"}),
            ("/investors/save", {"id": str(iid), "entity_name": "Fund A", "routing": "021000021", "account": "999"}),
            (f"/investors/{iid}/bank-pending", {"action": "approve"}),
            ("/account/password", {"password": NEW, "confirm": NEW}), ("/account/recovery-codes", {}),
            ("/account/two-factor/off", {}),
        ]:
            r = c.post(path, data=data)
            assert "Confirm it&#39;s you" in r.text or "Confirm it's you" in r.text, path
            assert r.headers["cache-control"] == "no-store"
        for path in ("/reports/1098?year=2026&fmt=csv", "/reports/1099?year=2026&fmt=csv", f"/investors/{iid}/1099-2026.pdf",
                     "/loans/1/interest-2026.pdf"):
            r = c.get(path, follow_redirects=False)
            assert r.status_code == 303 and r.headers["location"].startswith("/confirm?next="), path
        assert c.get("/reports/1098?year=2026").status_code == 200  # the page itself shows only the last four digits
        assert c.post("/settings", data={"section": "company", "company_phone": "555"}).url.path == "/settings"
    db = company_session(co.key, co.slug)
    assert db.get(Setting, "nacha_company_id") is None and db.get(Setting, "nacha_immediate_destination") is None
    db.close()
    assert check_password(PW, user_of(co.boss).password_hash)


def test_confirming_finishes_the_form_that_was_sent(co):
    secret, codes = enable_2fa(co.admin)
    with TestClient(app) as c:
        sign_in(c, co.admin)
        c.post("/login/verify", data={"code": codes[0]})
        stale(co.admin)
        r = c.post("/settings", data={"section": "nacha", "nacha_origin_name": 'A "quoted" <name>'})
        assert "_confirm_code" in r.text
        kept = {k: html.unescape(v).lstrip("\n") for k, v in
                re.findall(r'<textarea name="([^"]+)" hidden>(.*?)</textarea>', r.text, re.S)}
        assert kept == {"section": "nacha", "nacha_origin_name": 'A "quoted" <name>'}
        r = c.post("/settings", data={**kept, "_confirm_password": PW, "_confirm_code": wrong(secret)})
        assert "wasn&#39;t right" in r.text
        assert "wasn&#39;t right" in c.post("/settings", data={**kept, "_confirm_password": "no", "_confirm_code": code(secret)}).text
        r = c.post("/settings", data={**kept, "_confirm_password": PW, "_confirm_code": code(secret)})
        assert "Settings saved" in r.text
        assert "Settings saved" in c.post("/settings", data={"section": "nacha"}).text  # not asked again right away
    db = company_session(co.key, co.slug)
    assert db.get(Setting, "nacha_origin_name").value == 'A "quoted" <name>'
    db.close()
    assert any("Failed to confirm" in what for _, what in ledger(co))


def test_confirming_a_download(co):
    with TestClient(app) as c:
        sign_in(c, co.admin)
        stale(co.admin)
        page = c.get("/reports/1099?year=2026&fmt=csv")
        assert page.url.path == "/confirm"
        nxt = html.unescape(re.search(r'name="next" value="([^"]+)"', page.text).group(1))
        assert nxt == "/reports/1099?year=2026&fmt=csv"
        assert "file is opening" in c.post("/confirm", data={"next": nxt, "_confirm_password": PW}).text
        assert c.get(nxt).headers["content-type"].startswith("text/csv")
        stale(co.admin)
        r = c.post("/confirm", data={"next": "https://evil.example/", "_confirm_password": PW}, follow_redirects=False)
        assert r.headers["location"] == "/"
        stale(co.admin)
        for _ in range(5):
            r = c.post("/confirm", data={"_confirm_password": "nope"})
        assert "Too many" in c.post("/confirm", data={"_confirm_password": PW}).text


# ------------------------------------------------------------------ activity ledger
def test_ledger_records_sign_ins_and_failures(co):
    secret, _ = enable_2fa(co.staff)
    with TestClient(app) as c:
        sign_in(c, co.staff, "wrong-password")
        sign_in(c, co.staff)
        c.post("/login/verify", data={"code": wrong(secret)})
        c.post("/login/verify", data={"code": code(secret)})
        sign_in(c, co.boss)
        c.post("/admin/users", data={"id": str(co.staff.id), "email": co.staff.email, "active": "1", f"role_{co.cid}": "admin"})
        c.get("/reports/1098?year=2026&fmt=csv")
    rows = ledger(co)
    text = "\n".join(f"{who} | {what}" for who, what in rows)
    for want in (f"{co.staff.email} (staff sign-in) | Staff sign-in failed", "Wrong two-factor code",
                 f"{co.staff.email} | Staff sign-in: with two-factor", f"{co.boss.email} | User saved: {co.staff.email}",
                 "1098 CSV downloaded"):
        assert want in text, (want, text)
    assert secret not in text and "wrong-password" not in text
    from app.services.ledger import verify
    db = company_session(co.key, co.slug)
    assert verify(db)["ok"]
    db.close()


def test_old_databases_get_the_new_columns():
    from sqlalchemy import create_engine, text
    from app.db import SystemBase, add_missing_columns
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("create table users (id integer primary key, email varchar(200), password_hash varchar(200))"))
        c.execute(text("insert into users (id, email, password_hash) values (1, 'old@example.com', 'x')"))
    add_missing_columns(eng, SystemBase.metadata)
    with eng.connect() as c:
        row = c.execute(text("select must_change_password, totp_enabled, totp_secret_enc, totp_last_step from users")).one()
    assert tuple(row) == (0, 0, "", 0)
