from datetime import date

from fastapi import APIRouter, Depends, Request

from ..db import get_db
from ..deps import current_user, fdate, flash, redirect, render
from ..models import Loan, Statement
from ..services import documents
from ..services.common import audit, smtp_configured

router = APIRouter(prefix="/statements")


@router.get("")
def statements_home(request: Request, db=Depends(get_db), user=Depends(current_user)):
    recent = db.query(Statement).order_by(Statement.created_at.desc()).limit(100).all()
    active = db.query(Loan).filter(Loan.status == "active").count()
    return render(request, "statements/index.html", recent=recent, active=active, today=date.today(),
                  smtp=smtp_configured())


@router.post("/run")
async def run(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    d = fdate(f.get("statement_date"), date.today())
    res = documents.run_statements(db, d, email=f.get("email") == "1")
    audit(db, user.email, "statement.run", detail=res)
    db.commit()
    msg = f"{res['generated']} statements generated, {res['emailed']} emailed"
    if res["errors"]:
        msg += ". Problems: " + "; ".join(res["errors"][:5])
    flash(request, msg, "warn" if res["errors"] else "ok")
    return redirect("/statements")
