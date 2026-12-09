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


@router.get("/")
def dashboard(request: Request, db=Depends(get_db), user=Depends(current_user)):
    today = date.today()
    active = db.query(Loan).filter(Loan.status == "active").all()
    upb = sum((l.principal_balance for l in active), ZERO)
    wac = (sum((l.principal_balance * l.note_rate for l in active), ZERO) / upb) if upb else ZERO
    buckets = delinquency_buckets(active, today)
    month_start = today.replace(day=1)
    pays = (db.query(Transaction).filter(Transaction.type == "payment", Transaction.reversed.is_(False),
                                         Transaction.effective_date >= month_start).all())
    collected = sum((t.amount for t in pays), ZERO)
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
    return render(request, "dashboard.html", active=active, upb=upb, wac=wac, buckets=buckets, collected=collected,
                  pay_count=len(pays), due_soon=due_soon, escrow_due=escrow_due, queued=queued,
                  open_batches=open_batches, undistributed=undistributed, maturing=maturing, recent=recent, draws_pending=draws_pending, ins_due=ins_due,
                  today=today)
