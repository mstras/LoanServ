"""ACH orchestration: build debit batches from authorizations, settle, handle returns,
and build credit batches for investor distributions."""
import string
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import func

from ..db import lock_company_write, money
from ..models import AchAuthorization, AchBatch, AchEntry, Distribution, Investor, Loan, Transaction
from ..security import decrypt
from . import nacha, schedule, servicing, trust
from .common import audit, get_settings
from .parties import party_ctx

ZERO = Decimal("0.00")

RETURN_CODES = {
    "R01": "Insufficient funds", "R02": "Account closed", "R03": "No account / unable to locate",
    "R04": "Invalid account number", "R05": "Unauthorized debit to consumer account (CCD)",
    "R07": "Authorization revoked", "R08": "Payment stopped", "R09": "Uncollected funds",
    "R10": "Customer advises not authorized", "R16": "Account frozen", "R20": "Non-transaction account",
    "R29": "Corporate customer advises not authorized",
}


def originator(s: dict, credit=False) -> nacha.Originator:
    missing = [k for k in ("nacha_immediate_destination", "nacha_immediate_origin", "nacha_company_name",
                           "nacha_company_id") if not s.get(k)]
    if missing:
        raise nacha.NachaError("Configure NACHA settings first: " + ", ".join(m.replace("nacha_", "") for m in missing))
    return nacha.Originator(
        immediate_destination=s["nacha_immediate_destination"], destination_name=s["nacha_destination_name"],
        immediate_origin=s["nacha_immediate_origin"], origin_name=s["nacha_origin_name"] or s["nacha_company_name"],
        company_name=s["nacha_company_name"], company_id=s["nacha_company_id"],
        entry_description=s["nacha_credit_description"] if credit else s["nacha_entry_description"],
        balanced=s.get("nacha_balanced") == "1", offset_routing=s.get("nacha_offset_routing", ""),
        offset_account=decrypt(s["nacha_offset_account_enc"]) if s.get("nacha_offset_account_enc") else "",
        offset_account_type=s.get("nacha_offset_account_type", "checking"),
        line_ending="\r\n" if s.get("nacha_crlf") == "1" else "\n",
    )


def regular_amount(loan: Loan, eff: date) -> Decimal:
    """What a recurring draft should pull: the installment due on/after the draft date window."""
    due = servicing.statement_due_date(loan, eff)
    ad = servicing.amount_due(loan, due)
    return ad["total"]


def preview_debits(db, eff: date, include_all=False) -> list[dict]:
    rows = []
    auths = (db.query(AchAuthorization).join(Loan).filter(AchAuthorization.active.is_(True),
                                                           AchAuthorization.recurring.is_(True),
                                                           Loan.status == "active").all())
    month_start = eff.replace(day=1)
    next_month = servicing.add_months(month_start, 1)
    for a in auths:
        if not include_all and a.draft_day != eff.day:
            continue
        loan = a.loan
        amt = a.fixed_amount if a.amount_mode == "fixed" else regular_amount(loan, eff)
        dup = (db.query(AchEntry).join(AchBatch)
               .filter(AchEntry.authorization_id == a.id, AchBatch.effective_date >= month_start,
                       AchBatch.effective_date < next_month,
                       AchEntry.status.in_(["pending", "posted"])).first())
        rows.append({"auth": a, "loan": loan, "amount": money(amt), "duplicate": dup is not None,
                     "selected": amt > 0 and dup is None})
    return rows


def queued_entries(db, kind="debit"):
    return db.query(AchEntry).filter(AchEntry.batch_id.is_(None), AchEntry.status == "queued",
                                     AchEntry.kind == kind).all()


def _file_modifier(db) -> str:
    from ..templating import company_today, local_day_bounds_utc
    s = get_settings(db)
    start_utc, end_utc = local_day_bounds_utc(company_today(s), s)
    n = db.query(func.count(AchBatch.id)).filter(
        AchBatch.created_at >= start_utc, AchBatch.created_at < end_utc
    ).scalar() or 0
    return (string.ascii_uppercase + string.digits)[n % 36]


def _finalize(db, kind, eff, entries: list[AchEntry], actor, credit=False) -> AchBatch:
    s = get_settings(db)
    orig = originator(s, credit=credit)
    nentries = []
    for e in entries:
        nentries.append(nacha.Entry(name=e.name, routing=e.routing, account=decrypt(e.account_enc),
                                    account_type=e.account_type, amount=e.amount, direction=kind,
                                    individual_id=(e.loan.loan_number if e.loan else f"INV{e.investor_id}"),
                                    sec_code=e.sec_code, ref=e))
    f = nacha.build(orig, nentries, eff, file_id_modifier=_file_modifier(db))
    batch = AchBatch(kind=kind, effective_date=eff, content=f.text, entry_count=len(entries),
                     total=sum((e.amount for e in entries), ZERO), created_by=actor,
                     file_name=f"ACH_{kind.upper()}_{eff:%Y%m%d}_{datetime.now():%H%M%S}.txt")
    db.add(batch)
    db.flush()
    for ne in nentries:
        e = ne.ref
        e.batch_id = batch.id
        e.trace_number = ne.trace
        e.status = "pending"
    audit(db, actor, f"ach.{kind}_batch", "ach_batch", batch.id, f"{len(entries)} entries, {batch.total}")
    return batch


def create_debit_batch(db, eff: date, selections: list[tuple[int, Decimal]], queued_ids: list[int], actor) -> AchBatch:
    lock_company_write(db)
    entries = []
    seen_auths: set[int] = set()
    for auth_id, amt in selections:
        if auth_id in seen_auths:
            continue
        amt = money(amt)
        a = db.get(AchAuthorization, auth_id)
        if not a or not a.active or amt <= 0:
            continue
        loan = db.get(Loan, a.loan_id)
        if not loan or loan.status != "active" or loan.frozen:
            continue
        dup = (db.query(AchEntry.id).join(AchBatch, AchEntry.batch_id == AchBatch.id)
               .filter(AchEntry.authorization_id == a.id, AchEntry.kind == "debit",
                       AchEntry.status.in_(("pending", "posted")),
                       AchBatch.status != "void", AchBatch.effective_date == eff).first())
        if dup:
            raise nacha.NachaError(f"Loan {loan.loan_number} already has a debit scheduled for {eff:%m/%d/%Y}")
        seen_auths.add(auth_id)
        e = AchEntry(kind="debit", loan_id=a.loan_id, authorization_id=a.id, name=a.account_name,
                     routing=a.routing, account_enc=a.account_enc, account_last4=a.account_last4,
                     account_type=a.account_type, sec_code=a.sec_code, amount=amt, source="recurring")
        db.add(e)
        entries.append(e)
    for qid in dict.fromkeys(queued_ids):
        e = db.get(AchEntry, qid)
        if e and e.batch_id is None and e.status == "queued":
            entries.append(e)
    if not entries:
        raise nacha.NachaError("Nothing selected")
    db.flush()
    for e in entries:
        db.refresh(e)
    return _finalize(db, "debit", eff, entries, actor)


def settle_batch(db, batch: AchBatch, actor) -> int:
    lock_company_write(db)
    if not db.is_modified(batch):
        db.refresh(batch)
    if batch.status in ("settled", "void"):
        raise ValueError(f"Batch is already {batch.status}")
    n = 0
    for e in batch.entries:
        if batch.kind == "debit" and e.status == "pending" and e.loan_id:
            loan = db.get(Loan, e.loan_id)
            t = servicing.post(db, loan, actor, type="payment", amount=e.amount, effective_date=batch.effective_date,
                               method="ach", reference=e.trace_number, memo=f"ACH batch {batch.id}")
            e.transaction_id = t.id
            e.status = "posted"
            n += 1
            _receipt(db, loan, t)
        elif batch.kind == "credit" and e.status == "pending":
            e.status = "paid"
            for d in db.query(Distribution).filter(Distribution.ach_entry_id == e.id).all():
                d.paid = True
                d.paid_date = batch.effective_date
            n += 1
            trust.record(db, -e.amount, batch.effective_date, reference=e.trace_number, payee=e.name,
                         memo=f"Investor distribution (ACH batch {batch.id})", investor_id=e.investor_id, actor=actor)
    batch.status = "settled"
    audit(db, actor, "ach.settle", "ach_batch", batch.id, f"{n} entries")
    return n


def _receipt(db, loan: Loan, t: Transaction):
    s = get_settings(db)
    if s.get("payment_receipts") != "1" or not loan.borrower.email:
        return
    from . import email_templates as et
    b = loan.borrower
    et.send_system(db, "payment_receipt", b.email, {
        **party_ctx(b), "loan_number": loan.loan_number, "amount": t.amount,
        "payment_date": t.effective_date, "principal": t.principal, "interest": t.interest, "escrow": t.escrow,
        "fees": t.late_fee + t.fees, "principal_balance": loan.principal_balance,
        "next_due_date": loan.next_due_date}, loan_id=loan.id)


def return_entry(db, e: AchEntry, code: str, actor, charge_fee=True) -> None:
    lock_company_write(db)
    if not db.is_modified(e):
        db.refresh(e)
    if e.status == "returned":
        return
    was_paid = e.status == "paid"
    if e.kind == "credit":
        for d in db.query(Distribution).filter(Distribution.ach_entry_id == e.id).all():
            d.paid = False
            d.paid_date = None
            d.ach_entry_id = None
        if e.source == "capital" and e.loan_id and e.investor_id:
            loan = db.get(Loan, e.loan_id)
            if loan and not loan.frozen:
                from . import draws
                draws.add_funding(db, loan, e.investor_id, e.amount, date.today(), actor, kind="fund",
                                  memo=f"ACH capital return {code} reversed — batch {e.batch_id}",
                                  record_trust=False)
        if was_paid:
            trust.record(db, e.amount, date.today(), reference=e.trace_number, payee=e.name,
                         memo=f"ACH credit return {code} ({RETURN_CODES.get(code, 'returned')}) — batch {e.batch_id}",
                         investor_id=e.investor_id, actor=actor)
        e.status = "returned"
        e.return_code = code
        audit(db, actor, "ach.return", "ach_entry", e.id, code)
        return
    loan = db.get(Loan, e.loan_id) if e.loan_id else None
    if e.transaction_id and loan:
        t = db.get(Transaction, e.transaction_id)
        if t and not t.reversed:
            servicing.reverse(db, loan, t, actor, f"ACH return {code} {RETURN_CODES.get(code, '')}")
    e.status = "returned"
    e.return_code = code
    fee = ZERO
    if loan and charge_fee:
        fee = money(get_settings(db).get("nsf_fee") or 0)
        if fee > 0:
            servicing.post(db, loan, actor, type="fee", amount=fee, effective_date=date.today(),
                           memo=f"Returned payment fee ({code})")
    if code in ("R02", "R03", "R04", "R07", "R10", "R16", "R20", "R29") and e.authorization_id:
        a = db.get(AchAuthorization, e.authorization_id)
        if a:
            a.active = False
    if loan and loan.borrower.email:
        from . import email_templates as et
        b = loan.borrower
        et.send_system(db, "ach_return", b.email, {
            **party_ctx(b), "loan_number": loan.loan_number, "amount": e.amount, "return_code": code,
            "return_reason": RETURN_CODES.get(code, "returned"), "nsf_fee": fee if fee > 0 else ZERO}, loan_id=loan.id)
    audit(db, actor, "ach.return", "ach_entry", e.id, code)


def pending_distributions(db, as_of: date | None = None, pay_early=()) -> list[dict]:
    """Unpaid distributions per investor, split by their payout schedule.

    `net`/`dists` are what is payable as of `as_of` (the investor's last closed period); `held_net`/`held`
    is collected but not yet due. Investors in `pay_early` have everything treated as due.
    """
    as_of = as_of or date.today()
    s = get_settings(db)
    by_inv = defaultdict(list)
    for d in db.query(Distribution).filter(Distribution.paid.is_(False), Distribution.ach_entry_id.is_(None)).all():
        by_inv[d.investor_id].append(d)
    out = []
    for inv_id, dists in by_inv.items():
        inv = db.get(Investor, inv_id)
        freq = schedule.investor_frequency(inv, s)
        cutoff = schedule.last_closed(freq, as_of)
        early = inv_id in pay_early
        due = [d for d in dists if early or d.effective_date <= cutoff]
        held = [d for d in dists if d not in due]
        out.append({"investor": inv, "net": sum((d.net for d in due), ZERO), "dists": due,
                    "held_net": sum((d.net for d in held), ZERO), "held": held,
                    "frequency": freq, "frequency_label": schedule.FREQUENCIES[freq], "cutoff": cutoff,
                    "next_date": schedule.next_payable(freq, as_of),
                    "has_bank": bool(inv.routing and inv.account_enc)})
    return sorted(out, key=lambda x: x["investor"].name)


def queued_capital_returns(db) -> list[AchEntry]:
    return (db.query(AchEntry).filter(AchEntry.batch_id.is_(None), AchEntry.status == "queued",
                                      AchEntry.kind == "credit", AchEntry.source == "capital")
            .order_by(AchEntry.created_at).all())


def create_credit_batch(db, eff: date, investor_ids: list[int], actor, capital_ids=(), as_of: date | None = None,
                        pay_early=()) -> AchBatch:
    """Investor credit file: distributions now due for the chosen investors plus queued returns of capital."""
    lock_company_write(db)
    entries = []
    pend = {r["investor"].id: r for r in pending_distributions(db, as_of, pay_early)}
    for iid in investor_ids:
        r = pend.get(iid)
        if not r or r["net"] <= 0 or not r["has_bank"]:
            continue
        inv = r["investor"]
        e = AchEntry(kind="credit", investor_id=inv.id, name=inv.name, routing=inv.routing,
                     account_enc=inv.account_enc, account_last4=inv.account_last4, account_type=inv.account_type,
                     sec_code=inv.sec_code or "CCD", amount=r["net"], source="distribution")
        db.add(e)
        db.flush()
        for d in r["dists"]:
            d.ach_entry_id = e.id
        entries.append(e)
    for cid in capital_ids:
        e = db.get(AchEntry, cid)
        if e and e.batch_id is None and e.status == "queued" and e.source == "capital":
            entries.append(e)
    if not entries:
        raise nacha.NachaError("Nothing selected (investors need a positive balance and bank info)")
    return _finalize(db, "credit", eff, entries, actor, credit=True)


def mark_distributions_paid(db, investor_id: int, paid_date: date, actor, reference: str = "",
                            as_of: date | None = None, everything: bool = False) -> list:
    """Mark an investor's due distributions paid by check/wire (all unpaid ones with everything=True)."""
    lock_company_write(db)
    rows = [r for r in pending_distributions(db, as_of, pay_early=(investor_id,) if everything else ())
            if r["investor"].id == investor_id]
    dists = rows[0]["dists"] if rows else []
    total = sum((d.net for d in dists), ZERO)
    if not dists or total <= 0:
        raise ValueError("No positive distributions are due for this investor.")
    paid = []
    for d in dists:
        paid.append(d)
        d.paid = True
        d.paid_date = paid_date
        d.reference = reference or d.reference
    inv = db.get(Investor, investor_id)
    trust.record(db, -total, paid_date, reference=reference, payee=inv.name if inv else "",
                 memo="Investor distribution (check/wire)", investor_id=investor_id, actor=actor)
    audit(db, actor, "investor.paid_manual", "investor", investor_id, str(paid_date))
    return paid
