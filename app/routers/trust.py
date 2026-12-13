from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request

from ..db import get_db, money
from ..deps import current_user, fdate, fdec, fint, flash, redirect, render, safe_redirect_url
from ..models import TrustAccount, TrustEntry
from ..security import encrypt
from ..services import trust
from ..services.common import audit

router = APIRouter(prefix="/trust")
PAGE = 200


@router.get("")
def trust_home(request: Request, account: int = 0, start: str = "", end: str = "", q: str = "", cleared: str = "",
               page: int = 1, db=Depends(get_db), user=Depends(current_user)):
    accounts = db.query(TrustAccount).order_by(TrustAccount.is_default.desc(), TrustAccount.id).all()
    if not accounts:
        return render(request, "trust.html", accounts=[], acct=None, entries=[], bal=None)
    acct = next((a for a in accounts if a.id == account), accounts[0])
    query = db.query(TrustEntry).filter(TrustEntry.account_id == acct.id)
    s, e = fdate(start), fdate(end)
    if s:
        query = query.filter(TrustEntry.entry_date >= s)
    if e:
        query = query.filter(TrustEntry.entry_date <= e)
    if q:
        like = f"%{q}%"
        query = query.filter(TrustEntry.payee.ilike(like) | TrustEntry.memo.ilike(like) | TrustEntry.reference.ilike(like))
    if cleared in ("yes", "no"):
        query = query.filter(TrustEntry.cleared.is_(cleared == "yes"))
    total = query.count()
    entries = (query.order_by(TrustEntry.entry_date.desc(), TrustEntry.id.desc())
               .offset((page - 1) * PAGE).limit(PAGE).all())
    bal = trust.balances(db, acct)
    recon = None
    if acct.statement_date:
        cb = trust.balances(db, acct, acct.statement_date)
        uncleared_q = (db.query(TrustEntry).filter(TrustEntry.account_id == acct.id, TrustEntry.cleared.is_(False),
                                                   TrustEntry.entry_date <= acct.statement_date))
        recon = {"cleared": cb["cleared"], "diff": acct.statement_balance - cb["cleared"],
                 "outstanding": uncleared_q.count()}
    return render(request, "trust.html", accounts=accounts, acct=acct, entries=entries, bal=bal, total=total,
                  page=page, pages=(total + PAGE - 1) // PAGE, start=start, end=end, q=q, cleared=cleared,
                  recon=recon, today=date.today())


@router.post("/accounts")
async def save_account(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    aid = fint(f.get("id"))
    a = db.get(TrustAccount, aid) if aid else TrustAccount()
    if not a:
        raise HTTPException(404)
    a.name = f.get("name") or "Trust account"
    a.bank_name = f.get("bank_name") or ""
    a.routing = (f.get("routing") or "")[:9]
    if f.get("account"):
        a.account_enc = encrypt(f["account"].strip())
        a.account_last4 = f["account"].strip()[-4:]
    a.opening_balance = fdec(f.get("opening_balance"))
    if f.get("is_default") == "1":
        for other in db.query(TrustAccount):
            other.is_default = False
        a.is_default = True
    if not aid:
        db.add(a)
    db.flush()
    audit(db, user.email, "trust.account_save", "trust_account", a.id, a.name)
    db.commit()
    return redirect(f"/trust?account={a.id}")


@router.post("/{aid}/entry")
async def add_entry(request: Request, aid: int, db=Depends(get_db), user=Depends(current_user)):
    a = db.get(TrustAccount, aid)
    if not a:
        raise HTTPException(404)
    f = await request.form()
    try:
        amt = money(fdec(f.get("amount")))
        entry_date = fdate(f.get("entry_date"), date.today())
    except Exception:  # noqa: BLE001
        flash(request, "Enter a valid amount and date.", "err")
        return redirect(f"/trust?account={aid}")
    if amt == 0:
        flash(request, "Entry amount must be non-zero.", "err")
        return redirect(f"/trust?account={aid}")
    if f.get("direction") == "out":
        amt = -abs(amt)
    e = TrustEntry(account_id=a.id, entry_date=entry_date,
                   kind=f.get("kind") or ("deposit" if amt > 0 else "disbursement"), amount=amt,
                   reference=f.get("reference") or "", payee=f.get("payee") or "", memo=f.get("memo") or "",
                   source="manual", created_by=user.email)
    db.add(e)
    audit(db, user.email, "trust.entry", "trust_account", aid, f"{amt} {e.payee}")
    db.commit()
    flash(request, "Entry recorded.")
    return redirect(f"/trust?account={aid}")


@router.post("/{aid}/clear")
async def clear_entries(request: Request, aid: int, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    ids = [int(k[2:]) for k in f.keys() if k.startswith("e_")]
    mark = f.get("action") != "unclear"
    for e in db.query(TrustEntry).filter(TrustEntry.id.in_(ids), TrustEntry.account_id == aid):
        e.cleared = mark
        e.cleared_date = date.today() if mark else None
    audit(db, user.email, "trust.clear" if mark else "trust.unclear", "trust_account", aid, f"{len(ids)} entries")
    db.commit()
    return redirect(safe_redirect_url(request.headers.get("referer"), f"/trust?account={aid}", request))


@router.post("/{aid}/statement")
async def set_statement(request: Request, aid: int, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    a = db.get(TrustAccount, aid)
    if not a:
        raise HTTPException(404)
    try:
        a.statement_date = fdate(f.get("statement_date"))
        a.statement_balance = fdec(f.get("statement_balance"))
    except Exception:  # noqa: BLE001
        flash(request, "Enter a valid statement date and balance.", "err")
        return redirect(f"/trust?account={aid}")
    audit(db, user.email, "trust.statement", "trust_account", aid, f"{a.statement_date} {a.statement_balance}")
    db.commit()
    return redirect(f"/trust?account={aid}&cleared=no&end={a.statement_date or ''}")
