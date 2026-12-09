import re
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import config
from ..db import get_db
from ..deps import current_user, fint, flash, redirect, render
from ..models import Investor, Loan, Notification, NotificationTemplate
from ..services import notifications as nt
from ..services.common import audit, smtp_configured

router = APIRouter(prefix="/notifications")


def _ids(form, prefix):
    return [int(k[len(prefix):]) for k in form.keys() if k.startswith(prefix)]


def _audience(db, f) -> tuple[list[dict], str]:
    """Resolve the form's audience filter into recipients with their merge-field context."""
    aud = f.get("audience")
    mode = f.get("mode") or "active"
    base = nt.company_ctx(db)
    if aud == "investor":
        invs = nt.investor_audience(db, mode, loan_ids=_ids(f, "loan_"), investor_ids=_ids(f, "pick_"))
        desc = nt.INVESTOR_FILTERS.get(mode, mode)
        return [{"investor": i, "ctx": nt.investor_ctx(db, i, base)} for i in invs], desc
    days = fint(f.get("days"), 30)
    rows = nt.borrower_audience(db, mode, days=days, loan_ids=_ids(f, "loan_"))
    desc = nt.BORROWER_FILTERS.get(mode, mode) + (f" ({days}+ days)" if mode == "delinquent" else
                                                  f" (within {days} days)" if mode == "maturing" else "")
    return [{"borrower": b, "ctx": nt.borrower_ctx(db, b, loans, base)} for b, loans in rows], desc


@router.get("")
def history(request: Request, db=Depends(get_db), user=Depends(current_user)):
    items = db.query(Notification).order_by(Notification.created_at.desc()).limit(200).all()
    return render(request, "notifications/index.html", items=items, smtp=smtp_configured())


@router.get("/new")
def compose(request: Request, audience: str = "borrower", template: int = 0, db=Depends(get_db),
            user=Depends(current_user)):
    nt.ensure_templates(db)
    db.commit()
    templates = (db.query(NotificationTemplate).filter(NotificationTemplate.audience == audience,
                                                       NotificationTemplate.key == "")
                 .order_by(NotificationTemplate.name).all())
    t = db.get(NotificationTemplate, template) if template else (templates[0] if templates else None)
    loans = db.query(Loan).filter(Loan.status == "active", Loan.frozen.is_(False)).order_by(Loan.loan_number).all()
    investors = db.query(Investor).order_by(Investor.name).all() if audience == "investor" else []
    return render(request, "notifications/compose.html", audience=audience, templates=templates, t=t, loans=loans,
                  investors=investors, filters=nt.INVESTOR_FILTERS if audience == "investor" else nt.BORROWER_FILTERS,
                  form={}, smtp=smtp_configured())


@router.post("/preview")
async def preview(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    audience = f.get("audience") or "borrower"
    subject, body = f.get("subject") or "", f.get("body") or ""
    try:
        nt.check(subject)
        nt.check(body)
        if not subject.strip() or not body.strip():
            raise ValueError("Subject and message are required")
        recips, desc = _audience(db, f)
        attachment = ""
        up = f.get("attachment")
        if up is not None and getattr(up, "filename", ""):
            folder = config.company_storage() / "notifications"
            folder.mkdir(parents=True, exist_ok=True)
            name = re.sub(r"[^A-Za-z0-9._-]", "_", up.filename)[:120]
            dest = folder / f"{date.today():%Y%m%d%H%M%S}_{name}"
            with open(dest, "wb") as out:
                while chunk := await up.read(1 << 20):
                    out.write(chunk)
            attachment = str(dest)
        elif f.get("attachment_path"):
            attachment = f.get("attachment_path")
    except Exception as e:  # noqa: BLE001
        flash(request, str(e), "err")
        return redirect(f"/notifications/new?audience={audience}")
    sample = None
    if recips:
        r = recips[0]
        sample = {"to": (r.get("borrower") or r.get("investor")), "subject": nt.render(subject, r["ctx"]).strip(),
                  "body": nt.render(body, r["ctx"])}
    db.rollback()  # previews rebuild loans in memory only
    hidden = {k: v for k, v in f.multi_items() if k not in ("attachment",) and not k.startswith("pick_r")}
    return render(request, "notifications/preview.html", recips=recips, desc=desc, sample=sample, audience=audience,
                  hidden=hidden, attachment=attachment, smtp=smtp_configured())


@router.post("/send")
async def send(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    keep = set(_ids(f, "r_"))
    recips, desc = _audience(db, f)
    recips = [r for r in recips if (r.get("borrower") or r.get("investor")).id in keep]
    if not recips:
        flash(request, "No recipients selected", "err")
        return redirect(f"/notifications/new?audience={f.get('audience')}")
    attachment = f.get("attachment_path") or ""
    if attachment and config.STORAGE_DIR.resolve() not in Path(attachment).resolve().parents:
        attachment = ""
    n = nt.create(db, kind="mass", audience=f.get("audience"), subject=f.get("subject"), body=f.get("body"),
                  recipients=recips, actor=user.email, audience_desc=desc, attachment_path=attachment,
                  show_in_portal=f.get("show_in_portal") == "1")
    if f.get("save_template") == "1" and f.get("template_name"):
        db.add(NotificationTemplate(name=f.get("template_name")[:200], audience=f.get("audience"),
                                    subject=f.get("subject"), body=f.get("body")))
    nt.start(db, n)
    flash(request, f"Sending to {len(recips)} {f.get('audience')}s")
    return redirect(f"/notifications/{n.id}")


@router.get("/templates")
def templates_page(request: Request, edit: int = 0, db=Depends(get_db), user=Depends(current_user)):
    nt.ensure_templates(db)
    db.commit()
    ts = db.query(NotificationTemplate).order_by(NotificationTemplate.system.desc(), NotificationTemplate.audience,
                                                 NotificationTemplate.name).all()
    return render(request, "notifications/templates.html", ts=ts, t=db.get(NotificationTemplate, edit) if edit else None)


@router.post("/templates")
async def save_template(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    tid = fint(f.get("id"))
    try:
        nt.check(f.get("subject") or "")
        nt.check(f.get("body") or "")
    except nt.TemplateError as e:
        flash(request, str(e), "err")
        return redirect(f"/notifications/templates?edit={tid}" if tid else "/notifications/templates")
    t = db.get(NotificationTemplate, tid) if tid else NotificationTemplate()
    if not t.system:
        t.name = (f.get("name") or "Untitled")[:200]
        t.audience = f.get("audience") if f.get("audience") in ("borrower", "investor") else "borrower"
    t.subject, t.body = f.get("subject") or "", f.get("body") or ""
    if not tid:
        db.add(t)
    db.flush()
    audit(db, user.email, "notification.template_save", "template", t.id, t.name)
    db.commit()
    flash(request, f"Template \"{t.name}\" saved")
    return redirect("/notifications/templates")


@router.post("/templates/{tid}/delete")
def delete_template(request: Request, tid: int, db=Depends(get_db), user=Depends(current_user)):
    t = db.get(NotificationTemplate, tid)
    if t and not t.system:
        db.delete(t)
        db.commit()
    return redirect("/notifications/templates")


@router.post("/templates/reset-deposit")
def reset_deposit(request: Request, db=Depends(get_db), user=Depends(current_user)):
    t = nt.template(db, "deposit_notice")
    d = nt.DEFAULT_TEMPLATES[0]
    t.subject, t.body = d["subject"], d["body"]
    db.commit()
    flash(request, "Deposit notice restored to the default wording")
    return redirect("/notifications/templates")


@router.get("/{nid}")
def detail(request: Request, nid: int, db=Depends(get_db), user=Depends(current_user)):
    n = db.get(Notification, nid)
    if not n:
        raise HTTPException(404)
    return render(request, "notifications/detail.html", n=n, smtp=smtp_configured())


@router.post("/{nid}/retry")
def retry(request: Request, nid: int, db=Depends(get_db), user=Depends(current_user)):
    n = db.get(Notification, nid)
    n.status = "sending"
    nt.start(db, n)
    flash(request, "Retrying failed deliveries")
    return redirect(f"/notifications/{nid}")
