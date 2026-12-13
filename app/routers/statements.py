from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from ..db import get_db
from ..deps import group_problems, current_user, fdate, flash, redirect, render
from ..models import Loan, Statement
from ..services import documents
from ..services.common import audit, smtp_configured

router = APIRouter(prefix="/statements")


@router.get("")
def statements_home(request: Request, db=Depends(get_db), user=Depends(current_user)):
    recent = db.query(Statement).order_by(Statement.created_at.desc()).limit(100).all()
    active = db.query(Loan).filter(Loan.status == "active").count()
    return render(request, "statements/index.html", recent=recent, active=active, today=date.today(),
                  smtp=smtp_configured(), batches=documents.statement_batches(db))


@router.post("/run")
async def run(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    d = fdate(f.get("statement_date"), date.today())
    res = documents.run_statements(db, d, email=f.get("email") == "1")
    audit(db, user.email, "statement.run", detail=res)
    db.commit()
    n, sent, probs = res["generated"], res["emailed"], res["errors"]
    msg = f"{n} statement{'s' if n != 1 else ''} generated; {sent if sent else 'none'} emailed."
    if probs:
        msg += f" {len(probs)} couldn't be emailed — see the details."
    flash(request, msg, "warn" if probs else "ok", details=group_problems(probs))
    return redirect("/statements")


@router.get("/print.pdf")
def print_all(request: Request, on: str = "", only: str = "all", duplex: int = 0, db=Depends(get_db),
              user=Depends(current_user)):
    """Every statement of one date as a single PDF, for printing and mailing."""
    d = fdate(on, None)
    if not d:
        flash(request, "Choose a statement date.", "err")
        return redirect("/statements")
    pdf, n, missing = documents.combined_statements(db, d, only_not_emailed=only == "paper", duplex=bool(duplex))
    if not n:
        flash(request, "No statements to print for that date" + (" that weren't emailed" if only == "paper" else "")
              + (f" ({missing} statement files are missing)" if missing else ""), "warn")
        return redirect("/statements")
    if user.role != "readonly":
        audit(db, user.email, "statement.print", detail=f"{d:%Y-%m-%d}: {n} statements"
              + (" not emailed" if only == "paper" else "") + (f", {missing} missing" if missing else ""))
        db.commit()
    name = f"statements-{d:%Y-%m-%d}{'-not-emailed' if only == 'paper' else ''}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{name}"',
                             "X-Statements": str(n), "X-Statements-Missing": str(missing)})
