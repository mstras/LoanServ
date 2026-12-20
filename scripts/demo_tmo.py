"""A small, made-up TMO company for the demo, fed straight to the real TMO importer.

LoanServ reads a .TMO file (an Access database) with mdbtools, one table at a time. This module stands in
for that: it builds the handful of TMO tables the importer reads, with four fictional loans, two investors,
payment and distribution history, a trust account and notes, and runs the importer against them, the same way
an import started from Settings → Import from TMO runs. Every name, address and number here is made up.

    from scripts.demo_tmo import import_demo
    import_demo(company, user)   # a system Company and User
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

FILE_NAME = "Seaside Servicing.TMO"
CENT = Decimal("0.01")


class Row(defaultdict):
    """A TMO row: columns the demo doesn't fill read as empty, as mdb-export gives them."""

    def __init__(self, **cols):
        super().__init__(str, {k: "" if v is None else str(v) for k, v in cols.items()})


def _d(x: date) -> str:
    return f"{x:%Y-%m-%d} 00:00:00"


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def _money(x) -> Decimal:
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


# loan RecID, number, borrower, street, rate %, funded, draws [(months after funding, amount)], months of history,
# paydowns [(month, amount)], paid off in the last month, investors [(lender RecID, share)]
LOANS = [
    ("L1", "SB-1001", "Harrow Lane Homes LLC", "41 Gull Point Rd", "12.0", date(2024, 2, 9), [(0, 210000)], 14,
     [], True, [("V1", 1)]),
    ("L2", "SB-1002", "Dunmore Street Partners", "8 Quarry Hill Ave", "11.5", date(2024, 6, 14), [(0, 365000)], 18,
     [(9, 40000)], False, [("V1", Decimal("0.6")), ("V2", Decimal("0.4"))]),
    ("L3", "SB-1003", "Kestrel Build Co.", "120 Saltmarsh Way", "12.5", date(2024, 9, 3),
     [(0, 150000), (3, 45000), (6, 30000)], 15, [], False, [("V2", 1)]),
    ("L4", "SB-1004", "J. Okafor", "3 Beacon Ct", "10.75", date(2024, 1, 22), [(0, 98000)], 11,
     [], True, [("V1", 1)]),
]
LENDERS = [
    ("V1", "HPC-01", "Harbor Point Capital Partners", "harborpoint@example.com", "12-3456781", "Coastal Fund Mgmt"),
    ("V2", "MCT-02", "M. Chen Retirement Trust", "mchen@example.com", "98-7654321", ""),
]


def build() -> dict[str, list[Row]]:
    t: dict[str, list[Row]] = defaultdict(list)
    for rec, acct, name, email, tin, contact in LENDERS:
        t["TDS Lenders"].append(Row(RecID=rec, Account=acct, FullName=name, SortName=name, EmailAddress=email,
                                    Street="500 Example Blvd", City="Seaside Park", State="NJ", ZipCode="08752",
                                    PhoneMain="(555) 014-7700", TIN=tin, Send1099=1, ACH_RoutingNumber="011000015",
                                    ACH_AccountNumber="5550001234", ACH_AccountType=0,
                                    FirstName=contact.split()[0] if contact else "",
                                    LastName=" ".join(contact.split()[1:]) if contact else ""))
    t["TFA Accounts"].append(Row(RecID="T1", AccountName="Seaside Servicing Trust", BankName="Demo Bank",
                                 BankRoutingNumber="011000015", BankAccount="7770004410", Active=1, ACH_Use=1))
    hid = 0
    trust_n = 0
    for (rec, number, borrower, street, rate, funded, draws, months, paydowns, paid_off, lenders) in LOANS:
        r = Decimal(rate) / 100
        first_due = _add_months(funded, 1)
        bal = Decimal(0)
        hist = t["TDS Loan History"]
        last_paid = None

        def add(rec=rec, hist=hist, **cols):
            nonlocal hid
            hid += 1
            hist.append(Row(RecID=f"H{hid}", LoanRecID=rec, SysCreatedBy="tmo.user",
                            SysCreatedDate=cols.get("DateRec"), **cols))

        def lender_split(amount_int, when, check, rec=rec, lenders=lenders):
            for k, (lid, share) in enumerate(lenders):
                part = _money(amount_int * Decimal(share))
                fee = _money(part * Decimal("0.0833"))  # about a 1% servicing spread on 12%
                t["TDS Lender History"].append(Row(
                    RecID=f"LH{hid}-{k}", LenderRecID=lid, LoanRecID=rec, PmtDateRec=_d(when),
                    CheckDate=_d(when + timedelta(days=3)), CheckNo=f"{check}{k}", ToInterest=part,
                    ToServiceFee=fee, ToPrincipal=0, SysCreatedDate=_d(when), PmtCode="RegPmt"))

        for m in range(months + 1):
            for at, amt in draws:
                if at == m:
                    day = funded if m == 0 else _add_months(funded, m) + timedelta(days=4)
                    bal += amt
                    add(SourceTyp="Fundin", DateRec=_d(day), DateDue=_d(day), ToPrincipal=-amt, LoanBalance=bal,
                        Reference="Funding" if m == 0 else "Draw", Notes="" if m == 0 else "Construction draw")
                    for k, (lid, share) in enumerate(lenders):
                        t["TDS Funding"].append(Row(RecID=f"F{rec}{m}{k}", LoanRecID=rec, LenderRecID=lid,
                                                    FundControl=_money(amt * Decimal(share)), EffRateType=1))
            if m == months:
                break
            due = _add_months(first_due, m)
            interest = _money(bal * r / 12)
            add(SourceTyp="FinChg", DateRec=_d(due - timedelta(days=1)), DateDue=_d(due), ToUnpaidInterest=-interest,
                LoanBalance=bal, Notes="Finance charge")
            paid = due + timedelta(days=2 if m % 5 else 13)
            if m % 5 == 4:  # paid late now and then
                fee = _money(interest * Decimal("0.05"))
                add(SourceTyp="LateCh", DateRec=_d(due + timedelta(days=11)), DateDue=_d(due), LateCharge=fee,
                    LoanBalance=bal, Notes="Late charge")
                add(SourceTyp="RegPmt", DateRec=_d(paid), DateDue=_d(due), ToInterest=interest, ToLateCharge=fee,
                    LoanBalance=bal, PayMethod=2, Reference=f"Check {4100 + hid}")
            else:
                add(SourceTyp="RegPmt", DateRec=_d(paid), DateDue=_d(due), ToInterest=interest, LoanBalance=bal,
                    ACH_TraceNumber=f"0110000150{hid:05d}", Reference="ACH")
            lender_split(interest, paid, f"{rec}{m}")
            trust_n += 1
            t["TFA Transactions"].append(Row(RecID=f"TT{trust_n}", AccountRecID="T1", DateDeposited=_d(paid),
                                             EntryType=1, Amount=interest, Reference=number, PayName=borrower,
                                             Memo="Borrower payment", ClearStatus="C"))
            last_paid = due
            for at, amt in paydowns:
                if at == m:
                    bal -= amt
                    add(SourceTyp="PayDwn", DateRec=_d(paid + timedelta(days=6)), DateDue=_d(due), ToPrincipal=amt,
                        LoanBalance=bal, PayMethod=6, Reference="Wire", Notes="Sale of one unit")
                    for k, (lid, share) in enumerate(lenders):  # passed through to the investors
                        part = _money(amt * Decimal(share))
                        t["TDS Funding"].append(Row(RecID=f"F{rec}P{m}{k}", LoanRecID=rec, LenderRecID=lid,
                                                    FundControl=-part, EffRateType=1))
                        t["TDS Lender History"].append(Row(
                            RecID=f"LHD{rec}{m}{k}", LenderRecID=lid, LoanRecID=rec,
                            PmtDateRec=_d(paid + timedelta(days=6)), CheckDate=_d(paid + timedelta(days=8)),
                            ToPrincipal=part, PmtCode="PayDwn", SysCreatedDate=_d(paid + timedelta(days=6))))
        paid_off_date = None
        if paid_off:
            paid_off_date = _add_months(first_due, months - 1) + timedelta(days=9)
            add(SourceTyp="Payoff", DateRec=_d(paid_off_date), DateDue=_d(paid_off_date), ToPrincipal=bal,
                LoanBalance=0, PayMethod=6, Reference="Wire", Notes="Payoff — sale of property")
            for k, (lid, share) in enumerate(lenders):
                t["TDS Lender History"].append(Row(
                    RecID=f"LHP{rec}{k}", LenderRecID=lid, LoanRecID=rec, PmtDateRec=_d(paid_off_date),
                    CheckDate=_d(paid_off_date + timedelta(days=2)), ToPrincipal=_money(bal * Decimal(share)),
                    PmtCode="Payoff", SysCreatedDate=_d(paid_off_date)))
            bal = Decimal(0)
        maturity = _add_months(funded, 18)
        first, *rest = borrower.split()
        t["TDS Loans"].append(Row(
            RecID=rec, BorrowerRecID=f"B{rec}", Account=number, FullName=borrower, SortName=borrower,
            FirstName="Jordan" if "LLC" in borrower or "Co." in borrower or "Partners" in borrower else first,
            LastName="Reyes" if "LLC" in borrower or "Co." in borrower or "Partners" in borrower else " ".join(rest),
            EmailAddress=f"office@{borrower.split()[0].lower()}.example", PhoneMain="(555) 013-2200",
            Street="27 Boardwalk Pl", City="Seaside Park", State="NJ", ZipCode="08752", SendPaymentStatement=1,
            ClosingDate=_d(funded), FirstPaymentDate=_d(first_due), MaturityDate=_d(maturity),
            PaidOffDate=_d(paid_off_date) if paid_off_date else "", NoteRate=rate, OrigBal=draws[0][1],
            CON_ConstructionLoan=sum(a for _, a in draws) if len(draws) > 1 else 0,
            CON_ProjectDescription="Ground-up duplex" if len(draws) > 1 else "",
            PrinBal=bal, NextDueDate=_d(_add_months(last_paid, 1)) if not paid_off_date else "",
            PaidToDate=_d(last_paid), LateChgPct=5, LateChgMin=25, LateChgDays=10, LoanOfficer="D. Marsh",
            ACH_RoutingNumber="011000015" if not paid_off else "", ACH_AccountNumber="0004567890" if not paid_off else "",
            ACH_IndividualName=borrower, ACH_DebitDueDay=1))
        t["TDS Properties"].append(Row(RecID=f"P{rec}", LoanRecID=rec, Street=street, City="Seaside Park", State="NJ",
                                       ZipCode="08752", County="Ocean", APN=f"14-0{hid % 9}-22", PropertyType="SFR",
                                       Occupancy="Non-owner", AppraiserFMV=draws[0][1] * 16 // 10,
                                       AppraisalDate=_d(funded - timedelta(days=20)), Primary=1))
        t["TDS Insurance"].append(Row(RecID=f"I{rec}", LoanRecID=rec, PropRecID=f"P{rec}", Description="Hazard",
                                      CompanyName="Example Mutual", PolicyNumber=f"EM-77{hid:03d}",
                                      InsuredName=borrower, AgentName="Pat Agent", AgentEmail="agent@example.com",
                                      Coverage=draws[0][1], ExpirationDate=_d(_add_months(funded, 12)),
                                      Active=0 if paid_off else 1))
    t["TDS Charges"].append(Row(RecID="C1", ParentRecID="L2", ChargeDate=_d(date(2025, 6, 20)), OrigAmt="750.00",
                                OwedByBal="0", Description="Extension fee", Reference="EXT-6"))
    t["APP Notes"].append(Row(RecID="L3", Notes="Borrower prefers email. Draw inspections by Lee Inspections."))
    t["APP Conversations"].append(Row(ParentRecID="L2", CreatedName="D. Marsh", CallDate=_d(date(2025, 6, 18)),
                                      CallType="Phone", Subject="Extension request",
                                      MemoText="Asked for a six-month extension; approved with a $750 fee."))
    return dict(t)


@contextmanager
def fake_tmo_file():
    """Point the TMO importer at the made-up tables instead of an Access file."""
    from app.importers import tmo
    data = build()
    saved = tmo.tables, tmo.rows, tmo.check_mdbtools
    tmo.tables = lambda path: list(data)
    tmo.rows = lambda path, table: iter(data.get(table, []))
    tmo.check_mdbtools = lambda: None
    try:
        yield
    finally:
        tmo.tables, tmo.rows, tmo.check_mdbtools = saved


def import_demo(company, user) -> int:
    """Run the TMO import into `company`, recorded as an import started by `user`. Returns the import run's id."""
    from app.db import company_session
    from app.importers.tmo import run_import_job
    from app.models import ImportRun
    from app.services import ledger
    db = company_session(company.db_key, company.slug)
    run = ImportRun(file_name=FILE_NAME, started_by=user.email, log="Starting…")
    db.add(run)
    db.commit()
    rid = run.id
    db.close()
    with fake_tmo_file(), ledger.acting_as(user.email, "staff", user.id):
        run_import_job(rid, FILE_NAME, user.email, False, company.db_key, company.slug)
    return rid
