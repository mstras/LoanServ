from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Request

from ..db import get_db
from ..deps import current_user, render
from ..models import AchBatch, AchEntry, Distribution, EscrowItem, Loan, Transaction
from ..services import servicing

router = APIRouter()
ZERO = Decimal("0.00")


def delinquency_buckets(loans, today):
    buckets = {"Current": [], "1-29": [], "30-59": [], "60-89": [], "90+": []}
    for loan in loans:
        d = servicing.days_delinquent(loan, today)
        key = "Current" if d == 0 else "1-29" if d < 30 else "30-59" if d < 60 else "60-89" if d < 90 else "90+"
        buckets[key].append((loan, d))
    return buckets


def _short_usd(v: Decimal) -> str:
    if v >= Decimal("1000000"):
        return f"${v / Decimal('1000000'):.1f}M"
    if v >= Decimal("1000"):
        return f"${v / Decimal('1000'):.1f}k"
    if v > 0:
        return f"${v:,.0f}"
    return "$0"


def _six_months_collections(db, today: date) -> list[dict]:
    months = []
    y, m = today.year, today.month
    for _ in range(6):
        months.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    months.reverse()
    start = date(months[0][0], months[0][1], 1)
    totals = {(yy, mm): [ZERO, 0] for yy, mm in months}
    rows = (db.query(Transaction.effective_date, Transaction.amount)
            .filter(Transaction.type == "payment", Transaction.reversed.is_(False),
                    Transaction.effective_date >= start, Transaction.effective_date <= today).all())
    for dt, amt in rows:
        key = (dt.year, dt.month)
        if key in totals:
            totals[key][0] += amt or ZERO
            totals[key][1] += 1
    peak = max((v[0] for v in totals.values()), default=ZERO)
    out = []
    for yy, mm in months:
        tot, cnt = totals[(yy, mm)]
        pct = float(tot / peak * 100) if peak > 0 else 0.0
        out.append({"label": date(yy, mm, 1).strftime("%b"), "year": yy, "total": tot, "short": _short_usd(tot),
                    "count": cnt, "pct": round(pct, 1), "bar_h": round(max(pct, 6.0), 1) if tot > 0 else 3.0,
                    "current": (yy == today.year and mm == today.month)})
    return out


@router.get("/")
def dashboard(request: Request, db=Depends(get_db), user=Depends(current_user)):
    today = date.today()
    active = db.query(Loan).filter(Loan.status == "active").all()
    upb = sum((l.principal_balance for l in active), ZERO)
    wac = (sum((l.principal_balance * l.note_rate for l in active), ZERO) / upb) if upb else ZERO
    buckets = delinquency_buckets(active, today)
    bucket_upb = {k: sum((l.principal_balance for l, _ in items), ZERO) for k, items in buckets.items()}
    bucket_pct = {k: (round(float(v / upb * 100), 2) if upb > 0 else 0.0) for k, v in bucket_upb.items()}
    dq_rows = []
    for k, items in buckets.items():
        if k == "Current":
            continue
        for l, d in items:
            past_due = servicing.amount_due(l, today)["total"] if not l.frozen else ZERO
            dq_rows.append({"loan": l, "days": d, "bucket": k, "past_due": past_due})
    dq_rows.sort(key=lambda r: r["days"], reverse=True)
    dq_upb = sum((v for k, v in bucket_upb.items() if k != "Current"), ZERO)
    dq_rate = (dq_upb / upb) if upb else ZERO
    month_start = today.replace(day=1)
    pays = (db.query(Transaction).filter(Transaction.type == "payment", Transaction.reversed.is_(False),
                                         Transaction.effective_date >= month_start).all())
    collected = sum((t.amount for t in pays), ZERO)
    monthly_collections = _six_months_collections(db, today)
    due_soon = sorted([l for l in active if today <= l.next_due_date <= today + timedelta(days=14)],
                      key=lambda l: l.next_due_date)
    escrow_due = (db.query(EscrowItem).filter(EscrowItem.next_due.isnot(None),
                                              EscrowItem.next_due <= today + timedelta(days=45))
                  .order_by(EscrowItem.next_due).all())
    queued = db.query(AchEntry).filter(AchEntry.status == "queued").count()
    open_batches = db.query(AchBatch).filter(AchBatch.status.in_(["generated", "sent"])).count()
    undistributed = sum((d.net for d in db.query(Distribution).filter(Distribution.paid.is_(False))), ZERO)
    maturing = [l for l in active if l.maturity_date <= today + timedelta(days=90)]
    from ..models import DrawRequest, InsurancePolicy
    draws_pending = db.query(DrawRequest).filter(DrawRequest.status.in_(["requested", "approved"])).count()
    ins_due = (db.query(InsurancePolicy).join(Loan).filter(InsurancePolicy.active.is_(True), Loan.status == "active",
                                                           InsurancePolicy.expiration <= today + timedelta(days=30))
               .count())
    recent = (db.query(Transaction).filter(Transaction.type == "payment", Transaction.historical.is_(False))
              .order_by(Transaction.created_at.desc()).limit(10).all())
    return render(request, "dashboard.html", active=active, upb=upb, wac=wac, buckets=buckets, bucket_upb=bucket_upb,
                  bucket_pct=bucket_pct, dq_rows=dq_rows, dq_upb=dq_upb, dq_rate=dq_rate, collected=collected,
                  pay_count=len(pays), monthly_collections=monthly_collections, due_soon=due_soon,
                  escrow_due=escrow_due, queued=queued, open_batches=open_batches, undistributed=undistributed,
                  maturing=maturing, recent=recent, draws_pending=draws_pending, ins_due=ins_due, today=today)
