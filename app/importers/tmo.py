"""Import a The Mortgage Office company database (.TMO = Microsoft Access / Jet 4) into LoanServ.

Archive mode: every TMO loan is boarded *frozen* at TMO's own balances (principal, unpaid interest,
late charges, charges owed), and all history — borrower payments, finance-charge billings, draws,
investor distributions, trust-account activity, ACH files — is stored as read-only historical records.
Nothing is recalculated, so every figure matches TMO to the penny.

Requires mdbtools (`mdb-export`) on the PATH.

CLI:  python -m app.importers.tmo /data/files/<short-name>/imports/company.TMO --company <short-name> [--replace]
"""
from __future__ import annotations

import csv
import io
import logging
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import delete, insert, select

from .. import config
from ..db import Base, money
from ..models import (AchAuthorization, AchBatch, AchEntry, BillingCycle, Borrower, BudgetLine, Distribution, Document,
                      DrawAllocation, DrawRequest, EscrowItem, FundingEvent, ImportRun, InsurancePolicy, Investor,
                      InvestorStatement, Loan, LoanNote, NotificationRecipient, Participation, Property, ServiceRequest,
                      Statement, Transaction, TrustAccount, TrustEntry, now)
from ..security import encrypt
from ..services import servicing

ZERO = Decimal("0.00")
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

PAY_METHOD = {0: "", 1: "cash", 2: "check", 5: "other", 6: "wire", 7: "ach"}
DRAW_KIND = {0: "fund", 1: "paydown", 2: "transfer", 3: "adjust"}
TRUST_KIND = {1: "deposit", 2: "adjustment", 3: "disbursement"}
CASH_FIELDS = ("ToInterest", "ToPrincipal", "ToReserve", "ToImpound", "ToLateCharge", "ToChargesPrin",
               "ToChargesInt", "ToPrepay", "ToBrokerFee", "ToLenderFee", "ToOtherPayments", "ToOtherTaxable",
               "ToOtherTaxFree", "ToDefaultInterest", "ToUnearnedDiscount")
FEE_FIELDS = ("ToChargesPrin", "ToChargesInt", "ToPrepay", "ToBrokerFee", "ToLenderFee", "ToOtherPayments",
              "ToOtherTaxable", "ToOtherTaxFree", "ToDefaultInterest", "ToUnearnedDiscount")


class TmoImportError(Exception):
    pass


# ------------------------------------------------------------------ reading
def check_mdbtools():
    if not shutil.which("mdb-export"):
        raise TmoImportError("mdbtools is not installed (mdb-export not found)")


def tables(path: Path) -> list[str]:
    out = subprocess.run(
        ["mdb-tables", "-1", str(Path(path).resolve())],
        capture_output=True, text=True, check=True, timeout=300,
    ).stdout
    return [t for t in out.splitlines() if t]


def rows(path: Path, table: str):
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(
            ["mdb-export", "-D", "%Y-%m-%d %H:%M:%S", "-T", "%Y-%m-%d %H:%M:%S", str(Path(path).resolve()), table],
            stdout=subprocess.PIPE, stderr=err_file,
        )
        try:
            reader = csv.DictReader(io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline=""))
            yield from reader
            rc = proc.wait(timeout=600)
        except BaseException:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            raise
        if rc != 0:
            err_file.seek(0)
            msg = err_file.read(2000).decode("utf-8", errors="replace").strip()
            raise TmoImportError(f"mdb-export failed for table '{table}' (exit {rc}): {msg}")


def S(v) -> str:
    return (v or "").strip()


def N(v) -> Decimal:
    try:
        return Decimal(v) if v not in (None, "") else ZERO
    except InvalidOperation:
        return ZERO


def M(v) -> Decimal:
    return money(N(v))


DT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%m/%d/%y %H:%M:%S", "%m/%d/%Y %H:%M:%S", "%Y-%m-%d", "%m/%d/%y", "%m/%d/%Y")


def DT(v) -> datetime | None:
    v = S(v)
    if not v:
        return None
    for fmt in DT_FORMATS:
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            continue
    return None


def TS(v) -> datetime | None:
    """A TMO timestamp (local time) as UTC, the way LoanServ stores timestamps."""
    dt = DT(v)
    if not dt:
        return None
    from ..templating import local_zone
    from datetime import timezone as _tz
    return dt.replace(tzinfo=local_zone()).astimezone(_tz.utc).replace(tzinfo=None)


def D(v) -> date | None:
    dt = DT(v)
    return dt.date() if dt else None


def I(v, default=0) -> int:
    try:
        return int(float(v)) if v not in (None, "") else default
    except ValueError:
        return default


def months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


# ------------------------------------------------------------------ import
def _party(p, r):
    """Name parts from TMO: FirstName / MI / LastName, with FullName as the entity name when it's a business (TMO
    then keeps the contact person in FirstName / LastName)."""
    from ..services.parties import looks_like_entity, norm_state, split_name
    full, first, last = S(r.get("FullName")) or p.name, S(r.get("FirstName")), S(r.get("LastName"))
    p.state = norm_state(p.state)
    p.mobile_phone = S(r.get("PhoneCell"))
    entity = looks_like_entity(full) or bool(full and last and last.lower() not in full.lower())
    if entity:
        p.party_type, p.entity_name = "entity", full
        p.first_name, p.last_name = first, last
    else:
        p.party_type = "individual"
        if first or last:
            p.first_name, p.middle_name, p.last_name = first, S(r.get("MI")), last
            p.suffix = split_name(full)[3]
        else:
            p.first_name, p.middle_name, p.last_name, p.suffix = split_name(full)


class Importer:
    def __init__(self, db, path: Path, actor: str = "tmo-import", log=print):
        self.db, self.path, self.actor, self._log = db, Path(path), actor, log
        self.loan_ids: dict[str, int] = {}
        self.inv_ids: dict[str, int] = {}
        self.loan_borrower: dict[str, int] = {}
        self.counts: dict[str, int] = defaultdict(int)
        self.warnings: list[str] = []

    def log(self, msg):
        self._log(f"{datetime.now():%H:%M:%S}  {msg}")

    def bulk(self, model, items, label):
        if not items:
            return
        for i in range(0, len(items), 5000):
            self.db.execute(insert(model), items[i:i + 5000])
        self.counts[label] += len(items)

    # ---------------------------------------------------------------
    def run(self, replace=False):
        check_mdbtools()
        names = set(tables(self.path))
        needed = {"TDS Loans", "TDS Loan History", "TDS Lenders", "TDS Funding"}
        if not needed <= names:
            raise TmoImportError(f"Not a TMO loan-servicing database (missing {', '.join(sorted(needed - names))})")
        if replace:
            self.purge()
        elif self.db.scalar(select(Loan.id).where(Loan.source == "tmo").limit(1)):
            raise TmoImportError("TMO data was already imported. Tick 'replace previous TMO import' to re-import.")
        self.names = names
        self.trust_accounts()
        self.lenders()
        self.loans()
        self.history()
        self.funding()
        self.draws()
        self.lender_history()
        self.billing()
        self.charges()
        self.properties()
        self.insurance()
        self.notes()
        self.attachments()
        self.trust_entries()
        self.ach_files()
        self.db.flush()
        self.verify()
        return dict(self.counts)

    def purge(self):
        self.log("Removing previous TMO import…")
        db = self.db
        loan_ids = [i for (i,) in db.execute(select(Loan.id).where(Loan.source == "tmo"))]
        if loan_ids:
            draw_ids = [i for (i,) in db.execute(select(DrawRequest.id).where(DrawRequest.loan_id.in_(loan_ids)))]
            if draw_ids:
                db.execute(delete(DrawAllocation).where(DrawAllocation.draw_id.in_(draw_ids)))
            children = (Distribution, FundingEvent, BillingCycle, Property, InsurancePolicy, LoanNote, Document,
                        Participation, AchEntry, AchAuthorization, Statement, EscrowItem, DrawRequest, BudgetLine,
                        ServiceRequest)
            # children of children first (e.g. a policy that points at a property), so foreign keys hold
            rank = {t.name: i for i, t in enumerate(Base.metadata.sorted_tables)}
            for model in sorted(children, key=lambda m: -rank[m.__tablename__]):
                db.execute(delete(model).where(model.loan_id.in_(loan_ids)))
        db.execute(delete(Distribution).where(Distribution.historical.is_(True)))
        db.execute(delete(Document).where(Document.source == "tmo"))
        db.execute(delete(TrustEntry).where(TrustEntry.source == "tmo"))
        if loan_ids:
            db.execute(delete(Transaction).where(Transaction.loan_id.in_(loan_ids)))
            db.execute(delete(Loan).where(Loan.id.in_(loan_ids)))
        db.execute(delete(AchBatch).where(AchBatch.created_by == "tmo-import"))
        db.execute(delete(TrustAccount).where(TrustAccount.external_id != "",
                                              ~TrustAccount.id.in_(select(TrustEntry.account_id))))
        orphan_inv_ids = [i for (i,) in db.execute(select(Investor.id).where(
            Investor.external_id != "", ~Investor.id.in_(select(Participation.investor_id))))]
        if orphan_inv_ids:
            db.execute(delete(InvestorStatement).where(InvestorStatement.investor_id.in_(orphan_inv_ids)))
            db.execute(delete(NotificationRecipient).where(NotificationRecipient.investor_id.in_(orphan_inv_ids)))
            db.execute(delete(ServiceRequest).where(ServiceRequest.investor_id.in_(orphan_inv_ids)))
            db.execute(delete(AchEntry).where(AchEntry.investor_id.in_(orphan_inv_ids)))
            db.execute(delete(Investor).where(Investor.id.in_(orphan_inv_ids)))
        orphan_bor_ids = [i for (i,) in db.execute(select(Borrower.id).where(
            Borrower.external_id != "", ~Borrower.id.in_(select(Loan.borrower_id))))]
        if orphan_bor_ids:
            db.execute(delete(NotificationRecipient).where(NotificationRecipient.borrower_id.in_(orphan_bor_ids)))
            db.execute(delete(ServiceRequest).where(ServiceRequest.borrower_id.in_(orphan_bor_ids)))
            db.execute(delete(Borrower).where(Borrower.id.in_(orphan_bor_ids)))
        db.flush()

    # ---------------------------------------------------------------
    def trust_accounts(self):
        if "TFA Accounts" not in self.names:
            return
        self.trust_ids = {}
        have_default = self.db.scalar(select(TrustAccount.id).where(TrustAccount.is_default.is_(True)))
        for r in rows(self.path, "TFA Accounts"):
            acct = S(r["BankAccount"])
            t = TrustAccount(name=S(r["AccountName"]) or "Trust account", bank_name=S(r["BankName"]),
                             routing=S(r["BankRoutingNumber"])[:9], account_enc=encrypt(acct) if acct else "",
                             account_last4=acct[-4:], active=I(r["Active"], 1) != 0, external_id=r["RecID"],
                             is_default=(not have_default and I(r["ACH_Use"]) == 1))
            have_default = have_default or t.is_default
            self.db.add(t)
            self.db.flush()
            self.trust_ids[r["RecID"]] = t.id
            self.counts["trust_accounts"] += 1
        self.log(f"Trust accounts: {self.counts['trust_accounts']}")

    def lenders(self):
        for r in rows(self.path, "TDS Lenders"):
            tin = S(r["TIN"]).replace("-", "")
            acct = S(r["ACH_AccountNumber"])
            inv = Investor(name=S(r["FullName"]) or S(r["SortName"]) or S(r["Account"]), email=S(r["EmailAddress"]),
                           address1=S(r["Street"]), city=S(r["City"]), state=S(r["State"]), zip=S(r["ZipCode"]),
                           phone=S(r["PhoneMain"]) or S(r["PhoneCell"]), tin_enc=encrypt(tin) if tin else "",
                           tin_last4=tin[-4:], send_1099=I(r["Send1099"], 1) != 0,
                           routing=S(r["ACH_RoutingNumber"])[:9], account_enc=encrypt(acct) if acct else "",
                           account_last4=acct[-4:], account_type="savings" if I(r["ACH_AccountType"]) == 1 else "checking",
                           sec_code=(S(r.get("ACH_SECCode")) or "PPD")[:3], external_id=r["RecID"],
                           notes=f"TMO account {S(r['Account'])}")
            self.db.add(inv)
            self.db.flush()
            _party(inv, r)
            self.inv_ids[r["RecID"]] = inv.id
            self.counts["investors"] += 1
        self.log(f"Investors: {self.counts['investors']}")

    def loans(self):
        borrowers_by_key: dict[str, int] = {}
        hist_last = {}
        for r in rows(self.path, "TDS Loan History"):
            dr = D(r["DateRec"])
            if dr and S(r["SourceTyp"]) in ("RegPmt", "Payoff", "PayDwn") and (
                    r["LoanRecID"] not in hist_last or dr >= hist_last[r["LoanRecID"]][0]):
                hist_last[r["LoanRecID"]] = (dr, sum(N(r[f]) for f in CASH_FIELDS))
        cobor = defaultdict(list)
        if "TDS CoBorrowers" in self.names:
            for r in rows(self.path, "TDS CoBorrowers"):
                cobor[r["LoanRecID"]].append(S(r["FullName"]))
        owed = defaultdict(lambda: ZERO)
        if "TDS Charges" in self.names:
            for r in rows(self.path, "TDS Charges"):
                owed[r["ParentRecID"]] += M(r["OwedByBal"])
        existing_numbers = set(self.db.scalars(select(Loan.loan_number)))
        for r in rows(self.path, "TDS Loans"):
            if I(r.get("IsTemplate")) == 1:
                continue
            tin = S(r["TIN"]).replace("-", "")
            key = f"tin:{tin}" if tin else f"name:{S(r['FullName']).lower()}"
            bid = borrowers_by_key.get(key)
            if bid is None:
                b = Borrower(name=S(r["FullName"]) or S(r["SortName"]) or "Unknown", email=S(r["EmailAddress"]),
                             phone=S(r["PhoneMain"]) or S(r["PhoneCell"]), address1=S(r["Street"]), city=S(r["City"]),
                             state=S(r["State"]), zip=S(r["ZipCode"]), tin_enc=encrypt(tin) if tin else "",
                             tin_last4=tin[-4:], external_id=S(r["BorrowerRecID"]) or r["RecID"],
                             co_borrower=", ".join(cobor.get(r["RecID"], []))[:200],
                             email_statements=I(r.get("SendPaymentStatement"), 1) != 0)
                _party(b, r)
                self.db.add(b)
                self.db.flush()
                bid = borrowers_by_key[key] = b.id
                self.counts["borrowers"] += 1
            closing = D(r["ClosingDate"]) or D(r["FirstPaymentDate"]) or date(2000, 1, 1)
            first = D(r["FirstPaymentDate"]) or servicing.add_months(closing, 1)
            maturity = D(r["MaturityDate"]) or servicing.add_months(first, 11)
            term = max(1, months_between(first, maturity) + 1)
            paid_off = D(r["PaidOffDate"])
            number = S(r["Account"]) or r["RecID"][:8]
            if number in existing_numbers:
                number = f"TMO-{number}"
            existing_numbers.add(number)
            rate = N(r["NoteRate"]) / 100
            last = hist_last.get(r["RecID"])
            next_due = D(r["NextDueDate"]) or maturity
            paid_to = D(r["PaidToDate"]) or D(r["LOC_BilledToDate"]) or closing
            loan = Loan(
                loan_number=number, borrower_id=bid, status="paid_off" if paid_off else "archived",
                loan_type="Line of credit / construction" if N(r["CON_ConstructionLoan"]) else "Commercial",
                original_principal=M(r["OrigBal"]), note_rate=rate,
                interest_method="actual/365" if I(r["Use365DailyRate"]) == 1 else "actual/360",
                amort_type="interest_only",
                term_months=term, amort_months=term, funding_date=closing, first_payment_date=first,
                maturity_date=maturity, pi_payment=M(r["PmtPI"]), escrow_payment=M(r["PmtImpound"]),
                late_fee_type="pct", late_fee_value=N(r["LateChgPct"]) / 100, late_fee_min=M(r["LateChgMin"]),
                grace_days=I(r["LateChgDays"], 10), prepay_penalty_pct=N(r["PrepayPct"]) / 100,
                prepay_penalty_months=I(r["PrepayMon"]), billing_method="adb",
                commitment=M(r["CON_ConstructionLoan"]) or M(r["OrigBal"]),
                source="tmo", external_id=r["RecID"], frozen=True, paid_off_date=paid_off,
                board_date=date.today(), board_principal=M(r["PrinBal"]), board_next_due=next_due,
                board_interest_from=paid_to, board_unpaid_interest=M(r["UnpaidInterest"]),
                board_unpaid_late=M(r["UnpaidLateCharges"]), board_unpaid_fees=owed[r["RecID"]],
                principal_balance=M(r["PrinBal"]), next_due_date=next_due, accrual_from=paid_to,
                accrued_interest=M(r["UnpaidInterest"]), unpaid_late_fees=M(r["UnpaidLateCharges"]),
                unpaid_fees=owed[r["RecID"]], last_payment_date=last[0] if last else None,
                last_payment_amount=money(last[1]) if last else ZERO,
                collateral=S(r.get("CON_ProjectDescription")),
                notes=f"Imported from TMO. Loan officer: {S(r['LoanOfficer'])}".strip(". :"),
            )
            self.db.add(loan)
            self.db.flush()
            self.loan_ids[r["RecID"]] = loan.id
            self.loan_borrower[r["RecID"]] = bid
            self.counts["loans"] += 1
            acct = S(r["ACH_AccountNumber"])
            if acct and S(r["ACH_RoutingNumber"]) and not paid_off:
                self.db.add(AchAuthorization(
                    loan_id=loan.id, account_name=(S(r["ACH_IndividualName"]) or loan.loan_number)[:100],
                    routing=S(r["ACH_RoutingNumber"])[:9], account_enc=encrypt(acct), account_last4=acct[-4:],
                    account_type="savings" if I(r["ACH_AccountType"]) == 1 else "checking", recurring=True,
                    draft_day=I(r["ACH_DebitDueDay"], 1) or 1, active=False, authorized_via="imported from TMO"))
        self.log(f"Loans: {self.counts['loans']}  borrowers: {self.counts['borrowers']}")

    def history(self):
        items = []
        for r in rows(self.path, "TDS Loan History"):
            lid = self.loan_ids.get(r["LoanRecID"])
            if not lid:
                continue
            st = S(r["SourceTyp"])
            cash = money(sum(N(r[f]) for f in CASH_FIELDS))
            base = dict(loan_id=lid, effective_date=D(r["DateRec"]) or D(r["SysCreatedDate"]), due_date=D(r["DateDue"]),
                        reference=S(r["Reference"])[:100], memo=S(r["Notes"]), historical=True, source_code=st[:20],
                        external_id=r["RecID"], created_by=(S(r["SysCreatedBy"]) or "TMO")[:200],
                        created_at=TS(r["SysCreatedDate"]) or now(), principal_after=M(r["LoanBalance"]),
                        method=PAY_METHOD.get(I(r["PayMethod"]), "") if not S(r["ACH_TraceNumber"]) else "ach",
                        reserve=M(r["ToReserve"]), principal=ZERO, interest=ZERO, escrow=ZERO, late_fee=ZERO,
                        fees=ZERO, suspense=ZERO, is_payoff=False, reversed=False, installments=0, adb=ZERO)
            if st == "FinChg":
                amt = -M(r["ToUnpaidInterest"])
                base.update(type="finance_charge", amount=amt, interest=amt)
            elif st == "Fundin":
                amt = -M(r["ToPrincipal"])
                base.update(type="draw", amount=amt, principal=amt)
            elif st == "LateCh":
                amt = M(r["LateCharge"])
                base.update(type="late_fee", amount=amt, late_fee=amt)
            elif st == "Adj-LC":
                amt = M(r["LateCharge"])
                base.update(type="adjustment", amount=amt, late_fee=amt, memo=base["memo"] or "Late charge adjustment")
            elif st == "Adj-UI":
                amt = M(r["ToUnpaidInterest"])
                base.update(type="adjustment", amount=amt, interest=-amt, memo=base["memo"] or "Unpaid interest adjustment")
            elif st == "NSF":
                base.update(type="nsf", amount=cash, principal=M(r["ToPrincipal"]), interest=M(r["ToInterest"]),
                            escrow=M(r["ToImpound"]), late_fee=M(r["ToLateCharge"]),
                            fees=money(sum(N(r[f]) for f in FEE_FIELDS)), memo=base["memo"] or "Returned payment")
            elif st.startswith("Adj"):
                base.update(type="adjustment", amount=cash, principal=M(r["ToPrincipal"]), interest=M(r["ToInterest"]))
            else:  # RegPmt, Payoff, PayDwn, Oth*, OthAch
                base.update(type="payment", amount=cash, principal=M(r["ToPrincipal"]), interest=M(r["ToInterest"]),
                            escrow=M(r["ToImpound"]), late_fee=M(r["ToLateCharge"]),
                            fees=money(sum(N(r[f]) for f in FEE_FIELDS)), is_payoff=(st == "Payoff"))
            if base["effective_date"] is None:
                continue
            items.append(base)
        self.bulk(Transaction, items, "loan_history")
        self.log(f"Loan history: {self.counts['loan_history']} transactions")

    def funding(self):
        agg = {}
        for r in rows(self.path, "TDS Funding"):
            lid, iid = self.loan_ids.get(r["LoanRecID"]), self.inv_ids.get(r["LenderRecID"])
            if not lid or not iid:
                continue
            key = (lid, iid)
            rate = N(r["EffRateValue"]) / 100 if I(r["EffRateType"]) == 2 else None
            if key in agg:
                agg[key]["board_amount"] += M(r["FundControl"])
                agg[key]["balance"] += M(r["FundControl"])
            else:
                agg[key] = dict(loan_id=lid, investor_id=iid, pct=None, board_amount=M(r["FundControl"]),
                                balance=M(r["FundControl"]), lender_rate=rate, external_id=r["RecID"])
        self.bulk(Participation, list(agg.values()), "participations")
        self.log(f"Participations: {self.counts['participations']}")

    def draws(self):
        if "TDS Draws" not in self.names:
            return
        items = []
        for r in rows(self.path, "TDS Draws"):
            lid, iid = self.loan_ids.get(r["LoanRecID"]), self.inv_ids.get(r["LenderRecID"])
            d = D(r["TransDate"])
            if not lid or not iid or not d:
                continue
            items.append(dict(loan_id=lid, investor_id=iid, effective_date=d, kind=DRAW_KIND.get(I(r["DrawType"]), "adjust"),
                              amount=M(r["Amount"]), reference=S(r["Reference"])[:100], memo=S(r["Notes"]),
                              historical=True, external_id=r["RecID"], created_by=(S(r["SysCreatedBy"]) or "TMO")[:200],
                              created_at=TS(r["SysCreatedDate"]) or now()))
        self.bulk(FundingEvent, items, "funding_events")
        self.log(f"Investor funding events (draws/transfers/paydowns): {self.counts['funding_events']}")

    def lender_history(self):
        items = []
        for r in rows(self.path, "TDS Lender History"):
            iid = self.inv_ids.get(r["LenderRecID"])
            if not iid:
                continue
            prin = M(r["ToPrincipal"])
            intr = money(N(r["ToInterest"]) + N(r["ToDefaultInterest"]))
            fee = money(N(r["ToServiceFee"]) + N(r["ToGST"]))
            other = money(sum(N(r[f]) for f in ("ToLateCharge", "ToChargesPrin", "ToChargesInt", "ToPrepay", "ToTrust",
                                                "ToOtherPayments", "ToOtherTaxable", "ToOtherTaxFree")))
            eff = D(r["PmtDateRec"]) or D(r["CheckDate"]) or D(r["SysCreatedDate"])
            if not eff:
                continue
            items.append(dict(investor_id=iid, loan_id=self.loan_ids.get(r["LoanRecID"]), transaction_id=None,
                              effective_date=eff, principal=prin, interest=intr, servicing_fee=fee, other=other,
                              net=prin + intr + other - fee,
                              taxable=money(N(r["ToInterest"]) + N(r["ToDefaultInterest"]) + N(r["ToLateCharge"])
                                            + N(r["ToOtherTaxable"])), paid=True, paid_date=D(r["CheckDate"]) or eff,
                              reference=(S(r["CheckNo"]) or S(r["ACH_TraceNumber"]))[:60], code=S(r["PmtCode"])[:20],
                              historical=True, ach_entry_id=None, created_at=TS(r["SysCreatedDate"]) or now()))
        self.bulk(Distribution, items, "investor_history")
        self.log(f"Investor payment history: {self.counts['investor_history']}")

    def billing(self):
        if "TDS LOCBilling" not in self.names:
            return
        items = []
        for r in rows(self.path, "TDS LOCBilling"):
            lid = self.loan_ids.get(r["ParentRecID"])
            s, e = D(r["BillBegDate"]), D(r["BillEndDate"])
            if not lid or not s or not e:
                continue
            items.append(dict(loan_id=lid, start=s, end=e, days=I(r["BillDays"]), apr=N(r["APR"]),
                              balance_beg=M(r["BalanceBeg"]), balance_end=M(r["BalanceEnd"]),
                              adb=M(r["AverageDailyBalance"]), finance_charge=M(r["FinanceCharge"]),
                              due_date=D(r["PaymentDueDate"]), current_payment=M(r["CurrentPayment"]),
                              past_due=M(r["PastDuePayment"]), late_charge=M(r["LateChargeAmount"]),
                              external_id=r["RecID"]))
        self.bulk(BillingCycle, items, "billing_cycles")
        self.log(f"Billing cycles: {self.counts['billing_cycles']}")

    def charges(self):
        if "TDS Charges" not in self.names:
            return
        items = []
        for r in rows(self.path, "TDS Charges"):
            lid = self.loan_ids.get(r["ParentRecID"])
            d = D(r["ChargeDate"])
            if not lid or not d:
                continue
            amt = M(r["OrigAmt"])
            desc = S(r["Description"])
            owed = M(r["OwedByBal"])
            items.append(dict(loan_id=lid, type="fee", effective_date=d, amount=amt, fees=amt, historical=True,
                              source_code="Charge", reference=S(r["Reference"])[:100],
                              memo=desc + (f" (still owed ${owed:,.2f})" if owed else ""), external_id=r["RecID"],
                              created_by=(S(r["SysCreatedBy"]) or "TMO")[:200], created_at=TS(r["SysCreatedDate"]) or now(),
                              principal=ZERO, interest=ZERO, escrow=ZERO, late_fee=ZERO, suspense=ZERO, reserve=ZERO,
                              principal_after=ZERO, is_payoff=False, reversed=False, installments=0, adb=ZERO,
                              method=""))
        self.bulk(Transaction, items, "charges")
        self.log(f"Borrower charges: {self.counts['charges']}")

    def properties(self):
        self.prop_ids = {}
        primary_desc = {}
        for r in rows(self.path, "TDS Properties"):
            lid = self.loan_ids.get(r["LoanRecID"])
            if not lid:
                continue
            p = Property(loan_id=lid, description=S(r["Description"]), street=S(r["Street"]), city=S(r["City"]),
                         state=S(r["State"]), zip=S(r["ZipCode"]), county=S(r["County"]), apn=S(r["APN"])[:100],
                         property_type=S(r["PropertyType"]), occupancy=S(r["Occupancy"]), value=M(r["AppraiserFMV"]),
                         appraisal_date=D(r["AppraisalDate"]), primary=I(r["Primary"]) != 0, external_id=r["RecID"])
            self.db.add(p)
            self.db.flush()
            self.prop_ids[r["RecID"]] = p.id
            if p.primary or lid not in primary_desc:
                primary_desc[lid] = p.address or p.description
            self.counts["properties"] += 1
        for lid, desc in primary_desc.items():
            loan = self.db.get(Loan, lid)
            if desc:
                loan.collateral = desc if not loan.collateral else f"{desc} — {loan.collateral}"
        self.log(f"Properties: {self.counts['properties']}")

    def insurance(self):
        if "TDS Insurance" not in self.names:
            return
        items = []
        for r in rows(self.path, "TDS Insurance"):
            lid = self.loan_ids.get(r["LoanRecID"])
            if not lid:
                continue
            items.append(dict(loan_id=lid, property_id=self.prop_ids.get(r["PropRecID"]),
                              kind=S(r["Description"])[:100] or "Hazard", carrier=S(r["CompanyName"])[:200],
                              policy_number=S(r["PolicyNumber"])[:100], insured_name=S(r["InsuredName"])[:200],
                              agent_name=S(r["AgentName"])[:200], agent_phone=S(r["AgentPhone"])[:50],
                              agent_email=S(r["AgentEmail"])[:200], coverage=M(r["Coverage"]),
                              expiration=D(r["ExpirationDate"]), active=I(r["Active"], 1) != 0, external_id=r["RecID"]))
        self.bulk(InsurancePolicy, items, "insurance")
        self.log(f"Insurance policies: {self.counts['insurance']}")

    def notes(self):
        items = []
        inv_notes = {}
        if "APP Notes" in self.names:
            for r in rows(self.path, "APP Notes"):
                text = S(r["Notes"])
                if not text:
                    continue
                if r["RecID"] in self.loan_ids:
                    items.append(dict(loan_id=self.loan_ids[r["RecID"]], author="TMO", text=text, at=now()))
                elif r["RecID"] in self.inv_ids:
                    inv_notes[self.inv_ids[r["RecID"]]] = text
        if "APP Conversations" in self.names:
            for r in rows(self.path, "APP Conversations"):
                lid = self.loan_ids.get(r["ParentRecID"])
                if lid:
                    items.append(dict(loan_id=lid, author=S(r["CreatedName"]) or "TMO",
                                      at=TS(r["CallDate"]) or TS(r["SysCreatedDate"]) or now(),
                                      text=f"{S(r['CallType'])} {S(r['Subject'])}\n{S(r['MemoText'])}".strip()))
        self.bulk(LoanNote, items, "notes")
        for iid, text in inv_notes.items():
            inv = self.db.get(Investor, iid)
            inv.notes = (inv.notes + "\n" + text).strip()
        self.log(f"Notes: {self.counts['notes']} loan notes, {len(inv_notes)} investor notes")

    def attachments(self):
        if "APP Attachments" not in self.names:
            return
        folder = (config.company_storage() / "tmo_attachments").resolve()
        items = []
        for r in rows(self.path, "APP Attachments"):
            lid, iid = self.loan_ids.get(r["OwnerRecID"]), self.inv_ids.get(r["OwnerRecID"])
            if not lid and not iid:
                continue
            fn = Path(S(r["FileName"]).replace("\\", "/")).name
            f = (folder / fn).resolve() if fn else None
            valid = bool(f and folder in f.parents and f.exists())
            items.append(dict(loan_id=lid, investor_id=iid, description=S(r["Description"])[:300], file_name=fn[:300],
                              path=str(f) if valid else "", doc_date=D(r["SysCreatedDate"]), source="tmo",
                              created_at=TS(r["SysCreatedDate"]) or now()))
        self.bulk(Document, items, "documents")
        found = sum(1 for i in items if i["path"])
        self.log(f"Attachments: {self.counts['documents']} indexed, {found} files found in {folder}")
        if items and not found:
            self.warnings.append("TMO attachment files are stored outside the .TMO database. Copy TMO's attachment "
                                 f"folder into {folder} and re-run the import to link them.")

    def trust_entries(self):
        if "TFA Transactions" not in self.names or not getattr(self, "trust_ids", None):
            return
        items = []
        for r in rows(self.path, "TFA Transactions"):
            aid = self.trust_ids.get(r["AccountRecID"])
            d = D(r["DateDeposited"]) or D(r["DateReceived"])
            if not aid or not d:
                continue
            cleared = S(r["ClearStatus"]) in ("C", "R")
            items.append(dict(account_id=aid, entry_date=d, kind=TRUST_KIND.get(I(r["EntryType"]), "adjustment"),
                              amount=M(r["Amount"]), reference=S(r["Reference"])[:100], payee=S(r["PayName"])[:200],
                              memo=S(r["Memo"]), cleared=cleared, cleared_date=d if cleared else None, source="tmo",
                              external_id=r["RecID"], created_by=(S(r["SysCreatedBy"]) or "TMO")[:200],
                              created_at=TS(r["SysCreatedDate"]) or now()))
        self.bulk(TrustEntry, items, "trust_entries")
        self.log(f"Trust account entries: {self.counts['trust_entries']}")

    def ach_files(self):
        if "ACH Transmissions" not in self.names:
            return
        items = []
        for r in rows(self.path, "ACH Transmissions"):
            deb, cred = M(r["TotalDebits"]), M(r["TotalCredits"])
            eff = D(r["TransmissionDate"]) or D(r["CreationDateTime"])
            if not eff:
                continue
            items.append(dict(kind="debit" if deb >= cred else "credit", effective_date=eff,
                              file_name=f"TMO_{S(r['TransNumber']) or r['RecID'][:8]}.txt", content=r["FileText"] or "",
                              entry_count=I(r["EntryCount"]), total=max(deb, cred), status="archived",
                              created_by="tmo-import", created_at=TS(r["CreationDateTime"]) or now()))
        self.bulk(AchBatch, items, "ach_files")
        self.log(f"Historical ACH files: {self.counts['ach_files']}")

    # ---------------------------------------------------------------
    def verify(self):
        """Check every loan's imported history reproduces TMO's principal balance."""
        db = self.db
        bad = 0
        sums = defaultdict(lambda: ZERO)
        for lid, typ, prin in db.execute(select(Transaction.loan_id, Transaction.type, Transaction.principal)
                                         .where(Transaction.historical.is_(True), Transaction.type.in_(["draw", "payment", "nsf"]),
                                                Transaction.loan_id.in_(list(self.loan_ids.values())))):
            sums[lid] += prin if typ == "draw" else -prin
        for lid in self.loan_ids.values():
            loan = db.get(Loan, lid)
            if abs(sums[lid] - loan.principal_balance) > Decimal("0.01"):
                bad += 1
        self.counts["principal_mismatches"] = bad
        msg = (f"Verification: principal from history matches TMO on {len(self.loan_ids) - bad} of "
               f"{len(self.loan_ids)} loans")
        self.log(msg)
        if bad:
            self.warnings.append(f"{bad} loans' history does not sum to TMO's principal balance; "
                                 "balances shown are TMO's own figures.")


def run_import(db, path, actor="tmo-import", replace=False, log=print) -> dict:
    imp = Importer(db, path, actor, log)
    counts = imp.run(replace=replace)
    for w in imp.warnings:
        log(f"WARNING: {w}")
    return {"counts": counts, "warnings": imp.warnings}


def log_path(run_id: int, slug: str = "") -> Path:
    return config.STORAGE_DIR / (slug or "default") / "imports" / f"import_{run_id}.log"


def run_import_job(run_id: int, path: str, actor: str, replace: bool, db_key: str, slug: str):
    """Background-thread entry point used by the web UI. Progress goes to a log file (the import holds a
    single database transaction, so it can't also write progress rows); the final log is stored on the run."""
    from ..db import company_session
    lp = log_path(run_id, slug)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    def log(msg):
        lines.append(msg)
        with open(lp, "a", encoding="utf-8") as fh:
            fh.write(msg + "\n")

    from ..services import ledger
    db = company_session(db_key, slug)
    try:
        with ledger.acting_as(actor, "staff", ledger.current().id, bulk=True, request="TMO import"):
            res = run_import(db, path, actor, replace, log)
            ledger.finish_bulk(db, f"TMO import from {Path(path).name}"
                                   + (", replacing the company's data" if replace else ""))
        db.commit()
        log("Import complete: " + ", ".join(f"{k} {v}" for k, v in res["counts"].items()))
        status = "done"
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logging.getLogger("loanserv").exception("TMO import run %s failed", run_id)
        log(f"ERROR: {e}")
        status = "error"
    finally:
        db.close()
    s2 = company_session(db_key, slug)
    try:
        r = s2.get(ImportRun, run_id)
        if r is not None:
            r.status = status
            r.finished_at = now()
            r.log = "\n".join(lines)
            s2.commit()
    except Exception:  # noqa: BLE001
        s2.rollback()
        logging.getLogger("loanserv").exception("failed to finalize ImportRun %s", run_id)
    finally:
        s2.close()


if __name__ == "__main__":
    import argparse

    from ..companies import bootstrap, create_company
    from ..db import SystemSession, company_session
    from ..system_models import Company

    ap = argparse.ArgumentParser(description="Import a TMO .TMO company file into a LoanServ company")
    ap.add_argument("path")
    ap.add_argument("--company", help="short name (slug) of the target company")
    ap.add_argument("--create", metavar="NAME", help="create a new company with this name and import into it")
    ap.add_argument("--replace", action="store_true", help="remove a previous TMO import from that company first")
    a = ap.parse_args()
    bootstrap()
    sdb = SystemSession()
    if a.create:
        comp = create_company(sdb, a.create)
        sdb.commit()
    elif a.company:
        comp = sdb.query(Company).filter(Company.slug == a.company).first()
    else:
        comps = sdb.query(Company).all()
        comp = comps[0] if len(comps) == 1 else None
    if comp is None:
        sdb.close()
        raise SystemExit("Choose a company with --company SLUG or create one with --create NAME")
    db_key, slug, name = comp.db_key, comp.slug, comp.name
    sdb.close()
    print(f"Importing into {name} ({slug})")
    session = company_session(db_key, slug)
    try:
        result = run_import(session, a.path, replace=a.replace)
        session.commit()
        print(result["counts"])
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
