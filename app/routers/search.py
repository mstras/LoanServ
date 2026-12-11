"""Search everything at once: loans (number, borrower, property), borrowers and investors."""
from fastapi import APIRouter, Depends, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from ..db import get_db
from ..deps import current_user, redirect, render
from ..models import Borrower, Investor, Loan, Property

router = APIRouter()
LIMIT = 25


@router.get("/search")
def search(request: Request, q: str = "", db=Depends(get_db), user=Depends(current_user)):
    q = q.strip()
    if not q:
        return render(request, "search.html", q="", loans=[], borrowers=[], investors=[], more={})
    exact = db.query(Loan).filter(Loan.loan_number.ilike(q)).all()
    if len(exact) == 1:  # a loan number: go straight there
        return redirect(f"/loans/{exact[0].id}")
    like = f"%{q}%"
    at_property = select(Property.loan_id).where(or_(Property.street.ilike(like), Property.city.ilike(like),
                                                     Property.zip.ilike(like)))
    loans_q = (db.query(Loan).join(Borrower).options(selectinload(Loan.properties), selectinload(Loan.borrower))
               .filter(or_(Loan.loan_number.ilike(like), Borrower.name.ilike(like), Loan.collateral.ilike(like),
                           Loan.id.in_(at_property)))
               .order_by(Loan.status != "active", Loan.loan_number))
    borrowers_q = (db.query(Borrower).filter(or_(Borrower.name.ilike(like), Borrower.email.ilike(like),
                                                 Borrower.phone.ilike(like), Borrower.mobile_phone.ilike(like)))
                   .order_by(Borrower.name))
    investors_q = (db.query(Investor).filter(or_(Investor.name.ilike(like), Investor.email.ilike(like)))
                   .order_by(Investor.name))
    found = {k: qq.limit(LIMIT + 1).all() for k, qq in (("loans", loans_q), ("borrowers", borrowers_q),
                                                       ("investors", investors_q))}
    more = {k: len(v) > LIMIT for k, v in found.items()}
    return render(request, "search.html", q=q, more=more, **{k: v[:LIMIT] for k, v in found.items()})
