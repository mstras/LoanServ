import csv
import io
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from ..db import get_db
from ..deps import Forbidden, current_user, fdate, render
from ..models import AuditLog, EmailLog, EscrowItem, Loan, Transaction
from ..security import decrypt
from ..services import documents, servicing
from ..services.common import audit
from .dashboard import delinquency_buckets

router = APIRouter(prefix="/reports")
ZERO = Decimal("0.00")


def _csv_cell(v):
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "@", "\t", "\r"):
        return "'" + s
    if s.startswith("-"):
        try:
            Decimal(s)
        except InvalidOperation:
            return "'" + s
    return s


def csv_response(name, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows([[_csv_cell(c) for c in r] for r in rows])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("")
def index(request: Request, user=Depends(current_user)):
    return render(request, "reports/index.html", year=date.today().year - (1 if date.today().month < 4 else 0))


@router.get("/trial-balance")
def trial_balance(request: Request, fmt: str = "html", db=Depends(get_db), user=Depends(current_user)):
    loans = db.query(Loan).filter(Loan.status == "active").order_by(Loan.loan_number).all()
    today = date.today()
    rows = [[l.loan_number, l.borrower.name, str(l.note_rate * 100), str(l.principal_balance),
             str(l.accrued_interest + (servicing.unbilled_interest(l, today) if servicing.is_adb(l)
                                       else servicing.accrue(l.principal_balance, l.note_rate, l.interest_method,
                                                             l.accrual_from, today))),
             str(l.escrow_balance), str(l.suspense_balance), str(l.unpaid_late_fees), str(l.unpaid_fees),
             l.next_due_date.isoformat(), str(servicing.days_delinquent(l, today)), l.maturity_date.isoformat()]
            for l in loans]
    header = ["Loan", "Borrower", "Rate %", "Principal", "Accrued interest", "Escrow", "Suspense", "Late fees",
              "Other fees", "Next due", "Days delinquent", "Maturity"]
    if fmt == "csv":
        return csv_response(f"trial_balance_{today}.csv", header, rows)
    totals = [sum((Decimal(r[i]) for r in rows), ZERO) for i in (3, 4, 5, 6, 7, 8)]
    return render(request, "reports/table.html", title="Trial balance", header=header, rows=rows,
                  money_cols={3, 4, 5, 6, 7, 8}, totals={3: totals[0], 4: totals[1], 5: totals[2], 6: totals[3],
                                                         7: totals[4], 8: totals[5]}, csv_url="?fmt=csv")


@router.get("/delinquency")
def delinquency(request: Request, fmt: str = "html", db=Depends(get_db), user=Depends(current_user)):
    today = date.today()
    loans = db.query(Loan).filter(Loan.status == "active").all()
    rows = []
    for bucket, items in delinquency_buckets(loans, today).items():
        if bucket == "Current":
            continue
        for l, d in sorted(items, key=lambda x: -x[1]):
            ad = servicing.amount_due(l, servicing.statement_due_date(l, today))
            rows.append([bucket, l.loan_number, l.borrower.name, l.borrower.phone, l.next_due_date.isoformat(), str(d),
                         str(ad["past_due_amount"] + l.unpaid_late_fees + l.unpaid_fees), str(l.principal_balance),
                         l.last_payment_date.isoformat() if l.last_payment_date else ""])
    header = ["Bucket", "Loan", "Borrower", "Phone", "Due date", "Days", "Past due", "Principal", "Last paid"]
    if fmt == "csv":
        return csv_response(f"delinquency_{today}.csv", header, rows)
    return render(request, "reports/table.html", title="Delinquency", header=header, rows=rows, money_cols={6, 7},
                  totals={}, csv_url="?fmt=csv")


@router.get("/payments")
def payments(request: Request, start: str = "", end: str = "", fmt: str = "html", db=Depends(get_db),
             user=Depends(current_user)):
    today = date.today()
    s, e = fdate(start, today.replace(day=1)), fdate(end, today)
    txns = (db.query(Transaction).filter(Transaction.type == "payment", Transaction.effective_date >= s,
                                         Transaction.effective_date <= e)
            .order_by(Transaction.effective_date, Transaction.id).all())
    rows = [[t.effective_date.isoformat(), t.loan.loan_number, t.loan.borrower.name, t.method, t.reference,
             str(t.amount), str(t.principal), str(t.interest), str(t.escrow), str(t.late_fee + t.fees), str(t.suspense),
             "REVERSED" if t.reversed else ""] for t in txns]
    header = ["Date", "Loan", "Borrower", "Method", "Reference", "Amount", "Principal", "Interest", "Escrow", "Fees",
              "Suspense", "Status"]
    if fmt == "csv":
        return csv_response(f"payments_{s}_{e}.csv", header, rows)
    live = [r for r in rows if not r[11]]
    totals = {i: sum((Decimal(r[i]) for r in live), ZERO) for i in (5, 6, 7, 8, 9, 10)}
    return render(request, "reports/table.html", title=f"Payment register {s:%m/%d/%Y} – {e:%m/%d/%Y}", header=header,
                  rows=rows, money_cols={5, 6, 7, 8, 9, 10}, totals=totals, csv_url=f"?start={s}&end={e}&fmt=csv",
                  date_filter=(s, e))


@router.get("/1098")
def form_1098(request: Request, year: int, fmt: str = "html", db=Depends(get_db), user=Depends(current_user)):
    if fmt == "csv" and user.role == "readonly":
        raise Forbidden()
    data = documents.interest_1098_rows(db, year)
    rows = []
    for r in data:
        b = r["b"]
        tin = ""
        if fmt == "csv" and b.tin_enc:
            tin = decrypt(b.tin_enc)
        rows.append([r["loan"].loan_number, b.name, tin if fmt == "csv" else (f"***-**-{b.tin_last4}" if b.tin_last4 else ""),
                     b.address1, b.city, b.state, b.zip, str(r["interest"]), str(r["outstanding_jan1"]),
                     r["loan"].funding_date.isoformat(), r["loan"].collateral, "Yes" if r["interest"] >= 600 else "No"])
    header = ["Loan", "Payer", "TIN", "Address", "City", "State", "ZIP", "Box 1 interest", "Box 2 principal Jan 1",
              "Box 3 origination", "Box 8 property", "≥ $600"]
    if fmt == "csv":
        audit(db, user.email, "report.1098_csv", detail=f"year={year}, rows={len(rows)}")
        db.commit()
        return csv_response(f"1098_{year}.csv", header, rows)
    return render(request, "reports/table.html", title=f"Mortgage interest received {year} (Form 1098 data)",
                  header=header, rows=rows, money_cols={7, 8}, totals={7: sum((r["interest"] for r in data), ZERO)},
                  csv_url=f"?year={year}&fmt=csv" if user.role != "readonly" else "",
                  note="Box 1 is interest received during the year. CSV includes full TINs for upload to your 1098 "
                       "e-filing service. Per-loan year-end interest statements are on each loan's Statements tab.",
                  links=[(f"/loans/{r['loan'].id}/interest-{year}.pdf", r["loan"].loan_number) for r in data])


@router.get("/1099")
def form_1099(request: Request, year: int, fmt: str = "html", db=Depends(get_db), user=Depends(current_user)):
    if fmt == "csv" and user.role == "readonly":
        raise Forbidden()
    from ..services.tax import investor_1099_rows
    data = investor_1099_rows(db, year)
    rows = []
    for r in data:
        i = r["investor"]
        tin = decrypt(i.tin_enc) if (fmt == "csv" and i.tin_enc) else (f"***-**-{i.tin_last4}" if i.tin_last4 else "")
        rows.append([i.name, tin, i.address1, i.city, i.state, i.zip, i.email, str(r["interest"]),
                     "Yes" if r["reportable"] else "No"])
    header = ["Recipient", "TIN", "Address", "City", "State", "ZIP", "Email", "Box 1 interest income", "File 1099-INT"]
    if fmt == "csv":
        audit(db, user.email, "report.1099_csv", detail=f"year={year}, rows={len(rows)}")
        db.commit()
        return csv_response(f"1099-INT_{year}.csv", header, rows)
    return render(request, "reports/table.html", title=f"1099-INT — interest paid to investors {year}", header=header,
                  rows=rows, money_cols={7}, totals={7: sum((r["interest"] for r in data), ZERO)},
                  csv_url=f"?year={year}&fmt=csv" if user.role != "readonly" else "",
                  note="Box 1 = interest, default interest, late charges and other taxable amounts paid to each investor "
                       "during the year (by check/ACH date). Filing threshold $10. CSV includes full TINs for your "
                       "e-filing service.",
                  links=[(f"/investors/{r['investor'].id}/1099-{year}.pdf", r["investor"].name) for r in data
                         if r["reportable"]], links_title="Recipient statements (PDF)")


@router.get("/insurance")
def insurance_report(request: Request, days: int = 30, fmt: str = "html", db=Depends(get_db),
                     user=Depends(current_user)):
    from datetime import timedelta
    from ..models import InsurancePolicy
    today = date.today()
    pols = (db.query(InsurancePolicy).join(Loan).filter(InsurancePolicy.active.is_(True), Loan.status == "active",
                                                        InsurancePolicy.expiration <= today + timedelta(days=days))
            .order_by(InsurancePolicy.expiration).all())
    rows = [[p.expiration.isoformat() if p.expiration else "", "EXPIRED" if p.expiration and p.expiration < today else "expiring",
             p.loan.loan_number, p.loan.borrower.name, p.kind, p.carrier, p.policy_number, p.agent_name,
             p.agent_phone, p.agent_email, p.notified_for.isoformat() if p.notified_for else ""] for p in pols]
    header = ["Expires", "Status", "Loan", "Borrower", "Type", "Carrier", "Policy", "Agent", "Agent phone",
              "Agent email", "Notice sent for"]
    if fmt == "csv":
        return csv_response(f"insurance_{today}.csv", header, rows)
    return render(request, "reports/table.html", title=f"Insurance expired or expiring within {days} days",
                  header=header, rows=rows, money_cols=set(), totals={}, csv_url=f"?days={days}&fmt=csv")


@router.get("/escrow")
def escrow_report(request: Request, db=Depends(get_db), user=Depends(current_user)):
    items = db.query(EscrowItem).order_by(EscrowItem.next_due).all()
    rows = [[i.next_due.isoformat() if i.next_due else "", i.loan.loan_number, i.loan.borrower.name, i.kind, i.payee,
             i.frequency, str(i.amount), str(i.loan.escrow_balance)] for i in items]
    return render(request, "reports/table.html", title="Escrow items", header=["Next due", "Loan", "Borrower", "Type",
                  "Payee", "Frequency", "Amount", "Escrow balance"], rows=rows, money_cols={6, 7}, totals={}, csv_url="")


@router.get("/maturity")
def maturity(request: Request, db=Depends(get_db), user=Depends(current_user)):
    loans = db.query(Loan).filter(Loan.status == "active").order_by(Loan.maturity_date).all()
    rows = [[l.maturity_date.isoformat(), l.loan_number, l.borrower.name, str(l.principal_balance),
             "Balloon" if l.is_balloon or l.amort_type == "interest_only" else "Amortizing"] for l in loans]
    return render(request, "reports/table.html", title="Maturity schedule", header=["Maturity", "Loan", "Borrower",
                  "Principal", "Type"], rows=rows, money_cols={3}, totals={3: sum((l.principal_balance for l in loans), ZERO)},
                  csv_url="")


@router.get("/audit")
def audit_log(request: Request, db=Depends(get_db), user=Depends(current_user)):
    logs = db.query(AuditLog).order_by(AuditLog.at.desc()).limit(500).all()
    rows = [[a.at.strftime("%Y-%m-%d %H:%M"), a.actor, a.action, f"{a.entity} {a.entity_id}", a.detail] for a in logs]
    return render(request, "reports/table.html", title="Audit trail (latest 500)",
                  header=["When (UTC)", "Who", "Action", "Entity", "Detail"], rows=rows, money_cols=set(), totals={},
                  csv_url="")


@router.get("/email")
def email_log(request: Request, db=Depends(get_db), user=Depends(current_user)):
    logs = db.query(EmailLog).order_by(EmailLog.sent_at.desc()).limit(500).all()
    rows = [[a.sent_at.strftime("%Y-%m-%d %H:%M"), a.kind, a.to, a.subject, a.status, a.error] for a in logs]
    return render(request, "reports/table.html", title="Email log (latest 500)",
                  header=["When (UTC)", "Kind", "To", "Subject", "Status", "Error"], rows=rows, money_cols=set(),
                  totals={}, csv_url="")
