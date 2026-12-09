from datetime import date

from fastapi import APIRouter, Depends, Request

from ..db import get_db
from ..deps import current_user, render
from ..models import DrawRequest, Loan
from ..services import draws

router = APIRouter(prefix="/draws")


@router.get("")
def draws_home(request: Request, db=Depends(get_db), user=Depends(current_user)):
    pending = (db.query(DrawRequest).filter(DrawRequest.status.in_(["requested", "approved"]))
               .order_by(DrawRequest.requested_date).all())
    recent = (db.query(DrawRequest).filter(DrawRequest.status == "funded")
              .order_by(DrawRequest.funded_date.desc()).limit(50).all())
    loans = db.query(Loan).filter(Loan.status == "active", Loan.frozen.is_(False), Loan.commitment > 0).all()
    facilities = [{"loan": l, "drawn": draws.total_drawn(db, l), "holdback": draws.holdback(db, l),
                   "budget": draws.budget_summary(l)} for l in loans]
    facilities.sort(key=lambda x: -x["holdback"])
    return render(request, "draws.html", pending=pending, recent=recent, facilities=facilities, today=date.today())
