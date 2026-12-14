"""Investor statements: positions at the start and end of a period, activity, payouts, tax figures.

A position's balance at a past date is rebuilt backwards from today's balance: undo the funding events
(fundings, draws, transfers, paydowns, payoff returns) and the principal distributed after that date.
Principal returned on paydowns/payoffs of imported TMO loans is already carried by TMO's funding
records, so those distribution codes are not counted twice.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func

from .. import config
from ..models import Distribution, FundingEvent, Investor, InvestorStatement, Loan, Participation, Transaction, now
from ..templating import render_pdf
from .common import get_settings
from .investors import investor_rate
from .parties import party_ctx

ZERO = Decimal("0.00")
EVENT_CARRIED_CODES = ("PayDwn", "Payoff")


def _reversed_txn_ids(db) -> set[int]:
    return {tid for (tid,) in db.query(Transaction.id).filter(Transaction.reversed.is_(True))}


def _loan_balance_at(db, loan: Loan, d: date) -> Decimal:
    t = (db.query(Transaction)
         .filter(Transaction.loan_id == loan.id, Transaction.reversed.is_(False),
                 Transaction.type != "reversal", Transaction.effective_date <= d)
         .order_by(Transaction.effective_date.desc(), Transaction.id.desc()).first())
    if t:
        return t.principal_after
    return loan.board_principal if loan.funding_date <= d else ZERO


def _after(db, inv_id: int, d: date):
    """Funding-event and principal movements per loan strictly after `d`."""
    rev_ids = _reversed_txn_ids(db)
    ev = defaultdict(lambda: ZERO)
    for loan_id, amt, tid in (db.query(FundingEvent.loan_id, FundingEvent.amount, FundingEvent.transaction_id)
                              .filter(FundingEvent.investor_id == inv_id, FundingEvent.effective_date > d)):
        if tid is not None and tid in rev_ids:
            continue
        ev[loan_id] += amt
    pr = defaultdict(lambda: ZERO)
    for loan_id, amt in (db.query(Distribution.loan_id, Distribution.principal)
                         .filter(Distribution.investor_id == inv_id, Distribution.effective_date > d,
                                 Distribution.loan_id.isnot(None), ~Distribution.code.in_(EVENT_CARRIED_CODES))):
        pr[loan_id] += amt
    return ev, pr


def positions_at(db, inv: Investor, d: date) -> dict[int, Decimal]:
    """Funded balance per loan at the end of day `d`."""
    ev, pr = _after(db, inv.id, d)
    out = {}
    for p in inv.participations:
        if p.pct is not None:
            continue  # percentage participations have no dollar position
        bal = p.balance - ev.get(p.loan_id, ZERO) + pr.get(p.loan_id, ZERO)
        if abs(bal) >= Decimal("0.01"):
            out[p.loan_id] = bal
    return out


def statement_context(db, inv: Investor, start: date, end: date) -> dict:
    s = get_settings(db)
    opening = positions_at(db, inv, start - timedelta(days=1))
    closing = positions_at(db, inv, end)
    dists = (db.query(Distribution).filter(Distribution.investor_id == inv.id, Distribution.effective_date >= start,
                                           Distribution.effective_date <= end)
             .order_by(Distribution.effective_date, Distribution.id).all())
    keys = ("principal", "interest", "other", "servicing_fee", "net")
    totals = {k: sum((getattr(d, k) for d in dists), ZERO) for k in keys}
    paid = (db.query(func.coalesce(func.sum(Distribution.net), 0))
            .filter(Distribution.investor_id == inv.id, Distribution.paid.is_(True),
                    Distribution.paid_date >= start, Distribution.paid_date <= end).scalar())
    owed = (db.query(func.coalesce(func.sum(Distribution.net), 0))
            .filter(Distribution.investor_id == inv.id, Distribution.effective_date <= end,
                    (Distribution.paid.is_(False)) | (Distribution.paid_date > end)).scalar())
    ytd = (db.query(func.coalesce(func.sum(Distribution.taxable), 0))
           .filter(Distribution.investor_id == inv.id, Distribution.paid.is_(True),
                   Distribution.paid_date >= date(end.year, 1, 1), Distribution.paid_date <= end).scalar())
    rev_ids = _reversed_txn_ids(db)
    ev = defaultdict(lambda: ZERO)
    for loan_id, amt, tid in (db.query(FundingEvent.loan_id, FundingEvent.amount, FundingEvent.transaction_id)
                              .filter(FundingEvent.investor_id == inv.id, FundingEvent.effective_date >= start,
                                      FundingEvent.effective_date <= end)):
        if tid is not None and tid in rev_ids:
            continue
        ev[loan_id] += amt
    parts = {p.loan_id: p for p in inv.participations}
    rows = []
    for loan_id in sorted(set(opening) | set(closing) | set(ev), key=lambda i: db.get(Loan, i).loan_number):
        loan = db.get(Loan, loan_id)
        p = parts.get(loan_id)
        loan_bal = _loan_balance_at(db, loan, end)
        rows.append({"loan": loan, "rate": investor_rate(loan, p) if p else loan.note_rate,
                     "opening": opening.get(loan_id, ZERO), "funded": ev.get(loan_id, ZERO),
                     "closing": closing.get(loan_id, ZERO),
                     "pct": (closing.get(loan_id, ZERO) / loan_bal)
                     if loan_bal > 0 else None})
    pct_parts = [p for p in inv.participations if p.pct is not None and p.active and p.loan.status == "active"]
    return {"s": s, "inv": inv, "start": start, "end": end, "dists": dists, "totals": totals, "rows": rows,
            "opening_total": sum(opening.values(), ZERO), "closing_total": sum(closing.values(), ZERO),
            "funded_total": sum(ev.values(), ZERO), "paid": Decimal(str(paid)), "owed": Decimal(str(owed)),
            "ytd_taxable": Decimal(str(ytd)), "pct_parts": pct_parts,
            "portal_link": config.portal_url("").replace("/portal", "/investor")}


def statement_pdf(db, inv: Investor, start: date, end: date) -> bytes:
    return render_pdf("pdf/investor.html", **statement_context(db, inv, start, end))


def generate(db, inv: Investor, start: date, end: date, actor: str = "system") -> InvestorStatement:
    ctx = statement_context(db, inv, start, end)
    pdf = render_pdf("pdf/investor.html", **ctx)
    folder = config.company_storage() / "investor_statements" / str(inv.id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"investor_{inv.id}_{start:%Y%m%d}_{end:%Y%m%d}.pdf"
    path.write_bytes(pdf)
    st = (db.query(InvestorStatement).filter(InvestorStatement.investor_id == inv.id,
                                             InvestorStatement.period_start == start,
                                             InvestorStatement.period_end == end).first())
    if st is None:
        st = InvestorStatement(investor_id=inv.id, period_start=start, period_end=end)
        db.add(st)
    st.opening, st.closing, st.net = ctx["opening_total"], ctx["closing_total"], ctx["totals"]["net"]
    st.pdf_path, st.created_by, st.created_at = str(path), actor, now()
    db.flush()
    return st


def email(db, st: InvestorStatement) -> tuple[bool, str]:
    inv = st.investor
    s = get_settings(db)
    from . import email_templates as et
    link = config.portal_url("").replace("/portal", "/investor")
    ok, err = et.send_system(db, "investor_statement", inv.email, {
        **party_ctx(inv), "period_start": st.period_start, "period_end": st.period_end,
        "net": st.net, "opening_balance": st.opening, "closing_balance": st.closing,
        "portal_link": link if s.get("investor_portal_enabled") == "1" else ""},
        attachments=[(Path(st.pdf_path).name, Path(st.pdf_path).read_bytes(), "application/pdf")])
    if ok:
        st.emailed_at, st.email_error = now(), ""
    else:
        st.email_error = err
    return ok, err


def eligible(db, start: date, end: date) -> list[Investor]:
    """Investors with a position or any activity (distributions, payouts, or funding events) in the period."""
    ids = {i for (i,) in db.query(Distribution.investor_id).filter(
        Distribution.effective_date >= start, Distribution.effective_date <= end).distinct()}
    ids |= {i for (i,) in db.query(Distribution.investor_id).filter(
        Distribution.paid.is_(True), Distribution.paid_date >= start, Distribution.paid_date <= end).distinct()}
    ids |= {i for (i,) in db.query(FundingEvent.investor_id).filter(
        FundingEvent.effective_date >= start, FundingEvent.effective_date <= end).distinct()}
    ids |= {i for (i,) in db.query(Participation.investor_id).join(Loan).filter(
        Loan.status == "active", (Participation.balance > 0) | Participation.pct.isnot(None)).distinct()}
    return db.query(Investor).filter(Investor.id.in_(ids)).order_by(Investor.name).all() if ids else []


def run_batch(db, start: date, end: date, send=True, actor="system", investor_ids=None) -> dict:
    res = {"generated": 0, "emailed": 0, "skipped_email": 0, "errors": []}
    invs = eligible(db, start, end)
    if investor_ids:
        invs = [i for i in invs if i.id in investor_ids]
    for inv in invs:
        try:
            st = generate(db, inv, start, end, actor)
            res["generated"] += 1
            if send:
                if inv.email and inv.email_statements:
                    ok, err = email(db, st)
                    if ok:
                        res["emailed"] += 1
                    else:
                        res["errors"].append(f"{inv.name}: {err}")
                else:
                    res["skipped_email"] += 1
        except Exception as e:  # noqa: BLE001
            res["errors"].append(f"{inv.name}: {e}")
    return res


def previous_month(today: date) -> tuple[date, date]:
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end
