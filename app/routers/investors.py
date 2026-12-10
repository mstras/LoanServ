from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from .. import config
from ..db import get_db
from ..deps import current_user, fdate, flash, redirect, render, safe_redirect_url
from ..models import Distribution, Investor
from ..security import encrypt
from ..services import ach, bank
from ..services.common import audit, get_settings

router = APIRouter(prefix="/investors")
ZERO = Decimal("0.00")


@router.get("")
def investor_list(request: Request, db=Depends(get_db), user=Depends(current_user)):
    from sqlalchemy import func
    from ..models import Loan, Participation
    invs = db.query(Investor).order_by(Investor.name).all()
    owed = dict(db.query(Distribution.investor_id, func.sum(Distribution.net))
                .filter(Distribution.paid.is_(False)).group_by(Distribution.investor_id).all())
    pos = {}
    for inv_id, bal, status in (db.query(Participation.investor_id, Participation.balance, Loan.status)
                                .join(Loan, Loan.id == Participation.loan_id)):
        if status == "active" and bal:
            n, total = pos.get(inv_id, (0, ZERO))
            pos[inv_id] = (n + 1, total + bal)
    rows = [{"i": i, "owed": owed.get(i.id) or ZERO, "share": pos.get(i.id, (0, ZERO))[1],
             "loans": pos.get(i.id, (0, ZERO))[0]} for i in invs]
    return render(request, "investors/list.html", rows=rows)


@router.get("/new")
def new_investor(request: Request, db=Depends(get_db), user=Depends(current_user)):
    from ..services import schedule as sched
    from ..services.common import get_settings
    return render(request, "investors/detail.html", i=None, dists=[], owed=ZERO, frequencies=sched.FREQUENCIES,
                  default_freq=sched.FREQUENCIES.get(get_settings(db).get("distribution_frequency"), "Monthly"))


@router.get("/statements")
def statements_page(request: Request, start: str = "", end: str = "", db=Depends(get_db), user=Depends(current_user)):
    from ..models import InvestorStatement
    from ..services import investor_statements as ist
    from ..services.common import smtp_configured
    ps, pe = ist.previous_month(date.today())
    s, e = fdate(start, ps), fdate(end, pe)
    recent = (db.query(InvestorStatement).order_by(InvestorStatement.created_at.desc(),
                                                  InvestorStatement.id.desc()).limit(150).all())
    return render(request, "investors/statements.html", start=s, end=e, eligible=ist.eligible(db, s, e), recent=recent,
                  smtp=smtp_configured(), settings=get_settings(db))


@router.post("/statements/run")
async def run_statements(request: Request, db=Depends(get_db), user=Depends(current_user)):
    from ..services import investor_statements as ist
    f = await request.form()
    s, e = fdate(f.get("start")), fdate(f.get("end"))
    if not s or not e or e < s:
        flash(request, "Choose a valid period", "err")
        return redirect("/investors/statements")
    ids = {int(k[4:]) for k in f.keys() if k.startswith("inv_")}
    res = ist.run_batch(db, s, e, send=f.get("email") == "1", actor=user.email, investor_ids=ids or None)
    audit(db, user.email, "investor_statements.run", detail=f"{s}..{e} {res}")
    db.commit()
    msg = f"{res['generated']} statements generated, {res['emailed']} emailed"
    if res["skipped_email"]:
        msg += f", {res['skipped_email']} not emailed (no email address or opted out)"
    if res["errors"]:
        msg += ". Problems: " + "; ".join(res["errors"][:5])
    flash(request, msg, "warn" if res["errors"] else "ok")
    return redirect(f"/investors/statements?start={s}&end={e}")


@router.get("/statements/{sid}.pdf")
def stored_statement(sid: int, db=Depends(get_db), user=Depends(current_user)):
    from pathlib import Path
    from ..models import InvestorStatement
    st = db.get(InvestorStatement, sid)
    if not st or not st.pdf_path:
        raise HTTPException(404)
    p = Path(st.pdf_path).resolve()
    if not p.exists() or config.company_storage().resolve() not in p.parents:
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{p.name}"'})


@router.post("/statements/{sid}/email")
def email_stored(request: Request, sid: int, db=Depends(get_db), user=Depends(current_user)):
    from ..models import InvestorStatement
    from ..services import investor_statements as ist
    st = db.get(InvestorStatement, sid)
    if not st:
        raise HTTPException(404)
    ok, err = ist.email(db, st)
    db.commit()
    flash(request, "Statement emailed" if ok else f"Email failed: {err}", "ok" if ok else "err")
    return redirect(safe_redirect_url(request.headers.get("referer"), f"/investors/{st.investor_id}", request))


@router.get("/{iid}")
def investor_detail(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    i = db.get(Investor, iid)
    if not i:
        raise HTTPException(404)
    dists = (db.query(Distribution).filter(Distribution.investor_id == iid)
             .order_by(Distribution.effective_date.desc(), Distribution.id.desc()).limit(300).all())
    owed = sum((d.net for d in db.query(Distribution).filter(Distribution.investor_id == iid,
                                                             Distribution.paid.is_(False))), ZERO)
    from ..services.investors import investor_rate
    positions = [(p, investor_rate(p.loan, p)) for p in i.participations if p.balance or p.pct is not None]
    positions.sort(key=lambda x: (x[0].loan.status != "active", -x[0].balance))
    from ..models import InvestorStatement
    from ..services.investor_statements import previous_month
    stmts = (db.query(InvestorStatement).filter(InvestorStatement.investor_id == iid)
             .order_by(InvestorStatement.period_end.desc()).limit(36).all())
    ps, pe = previous_month(date.today())
    from ..services import schedule as sched
    from ..services.common import get_settings
    st = get_settings(db)
    freq = sched.investor_frequency(i, st)
    pend = [r for r in ach.pending_distributions(db) if r["investor"].id == iid]
    return render(request, "investors/detail.html", i=i, dists=dists, owed=owed, today=date.today(),
                  positions=positions, stmts=stmts, ps=ps, pe=pe, frequencies=sched.FREQUENCIES,
                  default_freq=sched.FREQUENCIES.get(st.get("distribution_frequency"), "Monthly"),
                  freq_label=sched.FREQUENCIES[freq], due_now=pend[0]["net"] if pend else ZERO,
                  next_date=sched.next_payable(freq, date.today()))


@router.post("/save")
async def save_investor(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    iid = int(f.get("id") or 0)
    i = db.get(Investor, iid) if iid else Investor()
    if not i:
        raise HTTPException(404)
    for k in ("name", "email", "phone", "address1", "city", "state", "zip", "notes"):
        setattr(i, k, (f.get(k) or "").strip())
    i.send_1099 = f.get("send_1099") == "1"
    from ..services.schedule import FREQUENCIES
    if "distribution_frequency" in f:
        i.distribution_frequency = f.get("distribution_frequency") if f.get("distribution_frequency") in FREQUENCIES \
            else ""
    i.email_statements = f.get("email_statements") == "1"
    tin = (f.get("tin") or "").replace("-", "").strip()
    if tin:
        i.tin_enc = encrypt(tin)
        i.tin_last4 = tin[-4:]
    if not iid:
        db.add(i)
    db.flush()
    routing = (f.get("routing") or "").strip()
    acct = (f.get("account") or "").strip()
    atype = f.get("account_type") or "checking"
    if acct or (routing and routing != i.routing):
        try:
            if not acct:  # new routing on the existing account number
                from ..security import decrypt
                acct = decrypt(i.account_enc) if i.account_enc else ""
            routing, acct = bank.clean(routing or i.routing, acct)
            bank.set_investor_bank(db, i, routing, acct, atype, user.email)
        except ValueError as e:
            flash(request, f"Bank info not saved: {e}", "err")
    elif atype != i.account_type and i.account_enc:
        i.account_type = atype
    audit(db, user.email, "investor.save", "investor", i.id, i.name)
    db.commit()
    return redirect(f"/investors/{i.id}")


@router.post("/{iid}/bank-pending")
async def bank_pending(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    i = db.get(Investor, iid)
    if not i:
        raise HTTPException(404)
    f = await request.form()
    if f.get("action") == "approve":
        bank.approve_pending(db, i, user.email)
        flash(request, f"New deposit account ••••{i.account_last4} approved")
    else:
        bank.reject_pending(db, i, user.email)
        flash(request, "Bank change rejected — the current account stays in place", "warn")
    db.commit()
    return redirect(f"/investors/{iid}")


@router.post("/{iid}/paid")
async def mark_paid(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    paid_date = fdate(f.get("paid_date"), date.today())
    dists = ach.mark_distributions_paid(db, iid, paid_date, user.email, f.get("reference") or "",
                                        as_of=fdate(f.get("as_of"), date.today()), everything=f.get("early") == "1")
    db.commit()
    msg = f"{len(dists)} distribution(s) totalling ${sum(d.net for d in dists):,.2f} marked paid" if dists else \
        "Nothing was due to mark paid"
    if f.get("notify") == "1" and dists:
        from ..services import notifications
        notifications.send_payment_notice(db, db.get(Investor, iid), dists, [], paid_date,
                                          f.get("method") or "check", f.get("reference") or "", user.email)
        msg += " — payment notice emailed"
    flash(request, msg)
    return redirect(f"/investors/{iid}")


@router.get("/{iid}/statement.pdf")
def investor_statement(iid: int, start: str = "", end: str = "", db=Depends(get_db), user=Depends(current_user)):
    """Preview for any period without saving."""
    from ..services import investor_statements as ist
    i = db.get(Investor, iid)
    if not i:
        raise HTTPException(404)
    ps, pe = ist.previous_month(date.today())
    return Response(ist.statement_pdf(db, i, fdate(start, ps), fdate(end, pe)), media_type="application/pdf")


@router.post("/{iid}/statement")
async def save_investor_statement(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    from ..services import investor_statements as ist
    f = await request.form()
    i = db.get(Investor, iid)
    if not i:
        raise HTTPException(404)
    ps, pe = ist.previous_month(date.today())
    st = ist.generate(db, i, fdate(f.get("start"), ps), fdate(f.get("end"), pe), user.email)
    msg = "Statement saved"
    if f.get("email") == "1":
        ok, err = ist.email(db, st)
        msg += " and emailed" if ok else f" (email failed: {err})"
    db.commit()
    flash(request, msg)
    return redirect(f"/investors/{iid}#statements")


@router.post("/{iid}/portal")
async def investor_portal_access(request: Request, iid: int, db=Depends(get_db), user=Depends(current_user)):
    from ..security import hash_password, token
    i = db.get(Investor, iid)
    if not i:
        raise HTTPException(404)
    f = await request.form()
    action = f.get("action")
    if action == "invite":
        if not i.email:
            flash(request, "Add an email address first", "err")
            return redirect(f"/investors/{iid}")
        i.portal_invite_token = token()
        link = config.portal_url(f"/invite/{i.portal_invite_token}").replace("/portal/", "/investor/")
        from ..services import email_templates as et
        ok, err = et.send_system(db, "investor_portal_invite", i.email,
                                 {"name": i.name, "email": i.email, "invite_link": link})
        flash(request, "Invite emailed" if ok else f"Email not sent ({err}). Share this link manually: {link}",
              "ok" if ok else "warn")
    elif action == "password" and f.get("password"):
        i.portal_password_hash = hash_password(f["password"])
        flash(request, "Portal password set")
    elif action == "disable":
        i.portal_password_hash = i.portal_invite_token = ""
        flash(request, "Portal access disabled")
    audit(db, user.email, f"investor.portal_{action}", "investor", iid)
    db.commit()
    return redirect(f"/investors/{iid}")


@router.get("/{iid}/1099-{year}.pdf")
def investor_1099_pdf(iid: int, year: int, db=Depends(get_db), user=Depends(current_user)):
    from ..services.tax import investor_1099_rows
    from ..templating import render_pdf
    i = db.get(Investor, iid)
    if not i:
        raise HTTPException(404)
    row = next((r for r in investor_1099_rows(db, year) if r["investor"].id == iid), None)
    amount = row["interest"] if row else ZERO
    pdf = render_pdf("pdf/1099int.html", s=get_settings(db), inv=i, year=year, amount=amount)
    return Response(pdf, media_type="application/pdf")
