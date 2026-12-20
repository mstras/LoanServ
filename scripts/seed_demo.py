"""Seed a fictional demo portfolio (used for the README screenshots).

    DATA_DIR=/tmp/demo python scripts/seed_demo.py ["Company name"] [--with-tmo]

--with-tmo also imports a small made-up TMO company into it (see demo_tmo.py), as archived loans.

Every name, address and account number here is made up.
"""
import os
import sys
from datetime import date, timedelta
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.companies import bootstrap, create_company  # noqa: E402
from app.db import SystemSession, company_session  # noqa: E402
from app.models import (AchAuthorization, Borrower, EscrowItem, InsurancePolicy, Investor, Property,  # noqa: E402
                        TrustAccount)
from app.security import encrypt, hash_password  # noqa: E402
from app.system_models import Company, Membership, User  # noqa: E402
from app.services import draws, servicing  # noqa: E402
from app.services.boarding import board_loan  # noqa: E402
from app.services.common import set_setting  # noqa: E402

TODAY = date.today()


def months_ago(n):
    return servicing.add_months(TODAY.replace(day=1), -n)


def main(name="Harborline Capital LLC", with_tmo=False):
    bootstrap()
    sdb = SystemSession()
    user = sdb.query(User).filter(User.email == "demo@example.com").first()
    if not user:
        user = User(email="demo@example.com", name="Demo", password_hash=hash_password("demo"), is_superadmin=True)
        sdb.add(user)
        sdb.flush()
    comp = sdb.query(Company).filter(Company.name == name).first()
    blank = sdb.query(Company).filter(Company.slug == "default", Company.name == "My Company").first()
    if comp is None and blank is not None:  # reuse the empty company created on first start
        blank.name, comp = name, blank
    comp = comp or create_company(sdb, name)
    if not sdb.query(Membership).filter_by(user_id=user.id, company_id=comp.id).first():
        sdb.add(Membership(user_id=user.id, company_id=comp.id, role="admin"))
    sdb.commit()
    db = company_session(comp.db_key, comp.slug)
    for k, v in {
        "company_name": name, "company_phone": "(555) 010-2040",
        "company_email": "servicing@harborline.example", "company_address": "100 Example Way\nSpringfield, NJ 07000",
        "nacha_immediate_destination": "021000021", "nacha_destination_name": "DEMO BANK",
        "nacha_immediate_origin": "1999999999", "nacha_origin_name": "HARBORLINE CAPITAL",
        "nacha_company_name": "HARBORLINE CAP", "nacha_company_id": "1999999999",
        "company_license": "NMLS # 0000000", "company_hours": "Mon–Fri 9:00 a.m.–5:00 p.m. ET",
        "payoff_charges": "Payoff statement fee | 50.00\nRecording fee — release of mortgage | 130.00",
    }.items():
        set_setting(db, k, v)
    db.add(TrustAccount(name="Loan Servicing Trust", bank_name="Demo Bank", account_last4="4410", is_default=True,
                        opening_balance=D("250000")))
    db.flush()

    investors = {}
    for name, rate in [("Keystone Income Fund I", "0.09"), ("Coastal Note Partners", "0.095"),
                       ("R. Alvarez IRA (Custodian)", "0.10"), ("Bluestone Family Trust", "0.085")]:
        inv = Investor(name=name, email=f"{name.split()[0].lower()}@example.com", routing="011000015",
                       account_enc=encrypt("123456789"), account_last4="6789", tin_last4="1234")
        db.add(inv)
        db.flush()
        investors[name] = (inv, D(rate))

    borrowers = ["Maple Street Builders LLC", "Northgate Renovations", "Oak & Iron Homes LLC", "Pinecrest Holdings",
                 "Riverbend Flips LLC", "Summit Rehab Group", "Tidewater Properties", "Westfield Equity LLC",
                 "Brightline Development", "Cedar Hollow Partners"]
    streets = ["14 Birch Ln", "220 Harbor Rd", "9 Mill Pond Ct", "77 Station Ave", "31 Ridge St", "505 Shore Dr",
               "18 Elm Terrace", "402 Union Pl", "66 Lakeview Blvd", "123 Orchard Way"]
    plans = [  # principal, rate, commitment, months ago funded, investor mix, pays (months to pay), adb
        (325000, "0.115", 450000, 9, ["Keystone Income Fund I", "Coastal Note Partners"], "all", True),
        (180000, "0.12", 240000, 7, ["Coastal Note Partners"], "all", True),
        (510000, "0.11", 680000, 10, ["Keystone Income Fund I", "Bluestone Family Trust", "R. Alvarez IRA (Custodian)"], "all", True),
        (95000, "0.13", 0, 5, ["R. Alvarez IRA (Custodian)"], "late1", True),
        (240000, "0.12", 320000, 6, ["Keystone Income Fund I"], "all", True),
        (415000, "0.105", 0, 11, ["Bluestone Family Trust", "Coastal Note Partners"], "all", True),
        (150000, "0.14", 210000, 4, [], "late2", True),
        (620000, "0.10", 800000, 8, ["Keystone Income Fund I", "Coastal Note Partners", "Bluestone Family Trust"], "all", True),
        (275000, "0.095", 0, 12, ["Bluestone Family Trust"], "all", False),
        (88000, "0.125", 0, 3, [], "late3", True),
    ]
    for n, (bname, street, plan) in enumerate(zip(borrowers, streets, plans), start=1):
        prin, rate, commit, ago, mix, pays, adb = plan
        b = Borrower(name=bname, email=f"ap@{bname.split()[0].lower()}.example", phone=f"(555) 01{n:02d}-3300",
                     address1=street, city="Springfield", state="NJ", zip="07081")
        db.add(b)
        db.flush()
        funded = months_ago(ago)
        loan = board_loan(db, loan_number=f"HL-{2400 + n}", borrower_id=b.id, original_principal=prin, note_rate=rate,
                          term_months=12 if adb else 60, amort_months=12 if adb else 360,
                          amort_type="interest_only" if adb else "amortizing", interest_method="actual/360",
                          funding_date=funded, first_payment_date=servicing.add_months(funded, 1),
                          billing_method="adb" if adb else "scheduled", commitment=D(commit),
                          loan_type="Construction" if commit else ("Bridge" if adb else "Commercial"),
                          collateral=f"{street}, Springfield NJ", grace_days=10, late_fee_value=D("0.05"),
                          escrow_payment=D("0") if adb else D("1050"))
        db.add(Property(loan_id=loan.id, street=street, city="Springfield", state="NJ", zip="07081",
                        county="Union", property_type="SFR" if n % 3 else "2-4 family", value=D(prin) * D("1.6")))
        exp = TODAY + timedelta(days=[12, 45, 200, -6, 90, 300, 20, 150, 260, 75][n - 1])
        db.add(InsurancePolicy(loan_id=loan.id, kind="Builders risk" if commit else "Hazard", carrier="Example Mutual",
                               policy_number=f"EM-{88100 + n}", expiration=exp, coverage=D(prin) * D("1.2"),
                               agent_name="Pat Agent", agent_email="agent@example.com"))
        if not adb:
            db.add(EscrowItem(loan_id=loan.id, kind="Property tax", payee="Springfield Tax Collector",
                              amount=D("3150"), frequency="quarterly", next_due=months_ago(-2) + timedelta(days=9)))
        share = (D(prin) / len(mix)).quantize(D("0.01"), rounding="ROUND_DOWN") if mix else 0
        for k, name in enumerate(mix):
            inv, irate = investors[name]
            amt = D(prin) - share * (len(mix) - 1) if k == len(mix) - 1 else share  # pennies to the last one
            draws.add_funding(db, loan, inv.id, amt, funded, "seed", memo="Initial funding", lender_rate=irate)
        if commit:
            for cat, frac in [("Demolition & site", "0.12"), ("Framing & structure", "0.28"), ("Roofing", "0.14"),
                              ("Mechanical / electrical / plumbing", "0.24"), ("Kitchen & baths", "0.22")]:
                draws.add_budget_line(db, loan, cat, "", (D(commit) - D(prin)) * D(frac))
            db.flush()
            db.refresh(loan)
        db.add(AchAuthorization(loan_id=loan.id, account_name=bname[:40], routing="011000015",
                                account_enc=encrypt("000123456"), account_last4="3456", draft_day=1))
        # month by month: bills, payments, a draw now and then
        for m in range(ago, 0, -1):
            month_end = servicing.add_months(TODAY.replace(day=1), -m + 1) - timedelta(days=1)
            if adb:
                servicing.generate_bills(db, loan, month_end + timedelta(days=1), "seed")
            if commit and m in (ago - 2, ago - 4) and loan.budget_lines:
                lines = loan.budget_lines
                alloc = {lines[(ago - m) // 2].id: lines[(ago - m) // 2].amount * D("0.8")}
                req = draws.create_request(db, loan, alloc, month_end - timedelta(days=10), "Inspection OK", "seed",
                                           inspector="Lee Inspections", pct_complete=D("0.35"))
                draws.fund(db, loan, req.amount, month_end - timedelta(days=8), "seed",
                           funding="prorata" if mix else "house", request=req)
            due = month_end + timedelta(days=1)
            skip = {"late1": 1, "late2": 2, "late3": 3}.get(pays, 0)
            if m <= skip:
                continue
            servicing.rebuild(db, loan)
            if adb:
                amt = loan.accrued_interest
            else:
                amt = servicing.amount_due(loan, loan.next_due_date)["total"]
            if amt > 0:
                servicing.post(db, loan, "seed", type="payment", amount=amt, effective_date=due + timedelta(days=2),
                               method="ach", reference=f"ACH {due:%m%y}")
        if not adb:  # the quarterly tax bills already paid from escrow
            for back in (7, 4, 1):
                if back < ago:
                    servicing.post(db, loan, "seed", type="escrow_disbursement", amount=D("3150"),
                                   effective_date=months_ago(back) + timedelta(days=9), reference=f"Check {7700 + back}",
                                   memo="Property tax — Springfield Tax Collector")
        servicing.assess_late_fees(db, loan, TODAY, "seed")
        if commit and loan.budget_lines:
            lines = loan.budget_lines
            draws.create_request(db, loan, {lines[-1].id: lines[-1].amount * D("0.5")}, TODAY - timedelta(days=2),
                                 "Cabinets delivered", "seed", inspector="Lee Inspections", pct_complete=D("0.6"))
    from app.services.documents import run_statements
    run_statements(db, TODAY - timedelta(days=8), email=False)
    db.flush()
    _extras(db, {k: v[0] for k, v in investors.items()})
    db.commit()
    db.close()
    if with_tmo:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from demo_tmo import import_demo
        rid = import_demo(comp, user)
        print(f"made-up TMO company imported (import run {rid})")
    print("demo data ready — sign in as demo@example.com / demo "
          "(borrower portal: ap@maple.example / demo, investor portal: coastal@example.com / demo)")


def _extras(db, inv):
    """Portal logins, payout schedules, a lock-up, notifications and open requests, so every screen has something."""
    from app.models import Borrower, Loan, Notification
    from app.services import ach, notifications as nt, requests as rq
    maple = db.query(Borrower).filter(Borrower.name == "Maple Street Builders LLC").one()
    maple.portal_password_hash = hash_password("demo")
    coastal = inv["Coastal Note Partners"]
    coastal.portal_password_hash = hash_password("demo")
    inv["Keystone Income Fund I"].distribution_frequency = "quarterly"
    inv["R. Alvarez IRA (Custodian)"].distribution_frequency = "weekly"
    first = db.query(Loan).filter(Loan.loan_number == "HL-2401").one()
    for p in first.participations:
        if p.investor_id == coastal.id:
            p.locked_until = servicing.add_months(TODAY, 9)
    db.flush()

    # a mass notice and an investor ACH credit file with deposit notices (marked delivered: demo data, no SMTP)
    base = nt.company_ctx(db)
    rows = nt.borrower_audience(db, "active")
    n = nt.create(db, kind="mass", audience="borrower", subject="Holiday office hours",
                  body="Hello {{ first_name }},\n\nOur office will be closed December 24–25. Payments received those days "
                       "post the next business day with no late charge.\n\n{{ company_name }}\n",
                  recipients=[{"borrower": b, "ctx": nt.borrower_ctx(db, b, ls, base)} for b, ls in rows],
                  actor="demo@example.com", audience_desc=nt.BORROWER_FILTERS["active"])
    paid_now = {inv["Bluestone Family Trust"].id, coastal.id}  # the rest stay due on the Distributions page
    due = [r["investor"].id for r in ach.pending_distributions(db) if r["net"] > 0 and r["investor"].id in paid_now]
    batch = ach.create_credit_batch(db, TODAY + timedelta(days=1), due, "demo@example.com")
    d = nt.send_deposit_notices(db, batch, "demo@example.com", background=False)
    for note in (n, d):
        note.status = "done"
        for r in note.recipients:
            r.status, r.error, r.sent_at = "sent", "", note.created_at
    db.query(Notification).filter(Notification.id.in_([n.id, d.id])).all()

    from app.services import investor_statements
    investor_statements.run_batch(db, *investor_statements.previous_month(TODAY), send=False, actor="demo@example.com")

    # requests waiting for staff
    rq.create_payoff(db, maple, first, TODAY + timedelta(days=14), "Sale of the property", contact_name="Liberty Title",
                     contact_email="closing@title.example", ip="203.0.113.10")
    rq.create_capital_return(db, inv["Bluestone Family Trust"], None, D("50000"), "ach", TODAY + timedelta(days=30),
                             notes="Rebalancing into a new fund.", ip="203.0.113.22")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--with-tmo"]
    main(*args[:1], with_tmo="--with-tmo" in sys.argv[1:])
