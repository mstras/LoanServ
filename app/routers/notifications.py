import re
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import config
from ..db import get_db
from ..deps import admin_only, current_user, fint, flash, redirect, render
from ..models import Borrower, Investor, Loan, Notification, NotificationTemplate
from ..services import email_templates as et
from ..services import notifications as nt
from ..services.common import audit, get_settings, send_email, smtp_configured

router = APIRouter(prefix="/notifications")
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024  # 25 MB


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
    rows = nt.borrower_audience(db, mode, days=days, loan_ids=_ids(f, "loan_"), borrower_ids=_ids(f, "pick_"))
    desc = nt.BORROWER_FILTERS.get(mode, mode) + (f" ({days}+ days)" if mode == "delinquent" else
                                                  f" (within {days} days)" if mode == "maturing" else "")
    return [{"borrower": b, "ctx": nt.borrower_ctx(db, b, loans, base)} for b, loans in rows], desc


@router.get("")
def history(request: Request, db=Depends(get_db), user=Depends(current_user)):
    items = db.query(Notification).order_by(Notification.created_at.desc()).limit(200).all()
    return render(request, "notifications/index.html", items=items, smtp=smtp_configured())


@router.get("/new")
def compose(request: Request, audience: str = "borrower", template: int = 0, to: int = 0, db=Depends(get_db),
            user=Depends(current_user)):
    """Compose a message. `template` preloads a custom template; `to` preselects one borrower or investor."""
    audience = audience if audience in ("borrower", "investor") else "borrower"
    if user.role != "readonly":
        nt.ensure_templates(db)
        db.commit()
    templates = (db.query(NotificationTemplate).filter(NotificationTemplate.audience == audience,
                                                       NotificationTemplate.system.is_(False))
                 .order_by(NotificationTemplate.name).all())
    t = db.get(NotificationTemplate, template) if template else None
    if t and (t.system or t.audience != audience):
        t = None
    loans = db.query(Loan).filter(Loan.status == "active", Loan.frozen.is_(False)).order_by(Loan.loan_number).all()
    people = db.query(Investor if audience == "investor" else Borrower).order_by(
        (Investor if audience == "investor" else Borrower).name).all()
    return render(request, "notifications/compose.html", audience=audience, templates=templates, t=t, loans=loans,
                  people=people, to=to, filters=nt.INVESTOR_FILTERS if audience == "investor" else nt.BORROWER_FILTERS,
                  smtp=smtp_configured())


@router.post("/preview")
async def preview(request: Request, db=Depends(get_db), user=Depends(current_user)):
    f = await request.form()
    audience = f.get("audience") or "borrower"
    subject, body = f.get("subject") or "", f.get("body") or ""
    try:
        nt.check(subject)
        nt.check(body)
        if not subject.strip() or not body.strip():
            raise ValueError("Subject and message are required.")
        recips, desc = _audience(db, f)
        attachment = ""
        up = f.get("attachment")
        if up is not None and getattr(up, "filename", ""):
            folder = config.company_storage() / "notifications"
            folder.mkdir(parents=True, exist_ok=True)
            name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(up.filename).name)[:120]
            dest = folder / f"{datetime.now():%Y%m%d%H%M%S}_{name}"
            written = 0
            with open(dest, "wb") as out:
                while chunk := await up.read(1 << 20):
                    written += len(chunk)
                    if written > MAX_ATTACHMENT_BYTES:
                        out.close()
                        dest.unlink(missing_ok=True)
                        raise ValueError("Attachment must be 25 MB or smaller.")
                    out.write(chunk)
            attachment = str(dest)
        elif f.get("attachment_path"):
            cand = Path(f.get("attachment_path")).resolve()
            notif_dir = (config.company_storage() / "notifications").resolve()
            if cand.is_file() and notif_dir in cand.parents:
                attachment = str(cand)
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
    audience = f.get("audience") if f.get("audience") in ("borrower", "investor") else "borrower"
    keep = set(_ids(f, "r_"))
    recips, desc = _audience(db, f)
    recips = [r for r in recips if (r.get("borrower") or r.get("investor")).id in keep]
    if not recips:
        flash(request, "No recipients selected.", "err")
        return redirect(f"/notifications/new?audience={audience}")
    attachment = f.get("attachment_path") or ""
    if attachment:
        cand = Path(attachment).resolve()
        notif_dir = (config.company_storage() / "notifications").resolve()
        if not cand.is_file() or notif_dir not in cand.parents:
            attachment = ""
    try:
        n = nt.create(db, kind="mass", audience=audience, subject=f.get("subject") or "", body=f.get("body") or "",
                      recipients=recips, actor=user.email, audience_desc=desc, attachment_path=attachment,
                      show_in_portal=f.get("show_in_portal") == "1")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        flash(request, str(e), "err")
        return redirect(f"/notifications/new?audience={audience}")
    if f.get("save_template") == "1" and f.get("template_name"):
        db.add(NotificationTemplate(name=f.get("template_name")[:200], audience=audience,
                                    subject=f.get("subject") or "", body=f.get("body") or ""))
    nt.start(db, n)
    flash(request, f"Sending to {len(recips)} {audience}s.")
    return redirect(f"/notifications/{n.id}")


TABS = {"auto": "Automatic emails", "custom": "Custom templates"}


@router.get("/templates")
def templates_page(request: Request, tab: str = "auto", db=Depends(get_db), user=Depends(current_user)):
    if user.role != "readonly":
        et.ensure_templates(db)
        db.commit()
    s = get_settings(db)
    auto = []
    for key, d in et.SYSTEM.items():
        t = et.template(db, key)
        auto.append({"t": t, "d": d, "customized": et.is_customized(t),
                     "off": bool(d["setting"]) and s.get(d["setting"]) != "1"})
    custom = (db.query(NotificationTemplate).filter(NotificationTemplate.system.is_(False))
              .order_by(NotificationTemplate.audience, NotificationTemplate.name).all())
    return render(request, "notifications/templates.html", tab=tab if tab in TABS else "auto", tabs=TABS,
                  auto=auto, custom=custom, deposit_when=s.get("deposit_notices"))


def _editor(request, db, t, subject=None, body=None, name=None, audience=None, error=""):
    """Render the editor for template t (unsaved edits passed in), with a preview on sample data."""
    subject = t.subject if subject is None else subject
    body = t.body if body is None else body
    view = NotificationTemplate(key=t.key, system=t.system, name=name if name is not None else t.name,
                                audience=audience or t.audience)
    sample = None
    if not error:
        try:
            ctx = et.sample_context(db, view)
            sample = {"subject": et.render(subject, ctx).strip(), "body": et.render(body, ctx), "to": ctx["name"]}
        except Exception as e:  # noqa: BLE001
            error = str(e)
    d = et.SYSTEM.get(t.key) if t.system else None
    fields = et.COMMON_FIELDS + (d["fields"] if d else et.CUSTOM_FIELDS.get(view.audience, []))
    return render(request, "notifications/template_edit.html", t=t, view=view, subject=subject, body=body, d=d,
                  fields=fields, sample=sample, error=error,
                  customized=bool(d) and (subject != d["subject"] or body != d["body"]),
                  user_email=getattr(getattr(request.state, "user", None), "email", ""))


@router.get("/templates/auto/{key}")
def edit_auto(request: Request, key: str, db=Depends(get_db), user=Depends(admin_only)):
    if key not in et.SYSTEM:
        raise HTTPException(404)
    t = et.template(db, key)
    db.commit()
    return _editor(request, db, t)


@router.get("/templates/custom/new")
def new_custom(request: Request, audience: str = "borrower", db=Depends(get_db), user=Depends(admin_only)):
    aud = audience if audience in ("borrower", "investor") else "borrower"
    t = NotificationTemplate(key="", system=False, name="", audience=aud, subject="",
                             body="Hello {{ first_name }},\n\n\n\n{{ company_name }}\n{{ company_phone }}\n")
    return _editor(request, db, t)


@router.get("/templates/custom/{tid}")
def edit_custom(request: Request, tid: int, db=Depends(get_db), user=Depends(admin_only)):
    t = db.get(NotificationTemplate, tid)
    if not t or t.system:
        raise HTTPException(404)
    return _editor(request, db, t)


@router.post("/templates/save")
async def save_template(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    f = await request.form()
    action = f.get("action") or "save"
    key, tid = f.get("key") or "", fint(f.get("id"))
    if key:
        if key not in et.SYSTEM:
            raise HTTPException(404)
        t = et.template(db, key)
    elif tid:
        t = db.get(NotificationTemplate, tid)
        if not t or t.system:
            raise HTTPException(404)
    else:
        t = NotificationTemplate(key="", system=False, audience="borrower", name="", subject="", body="")
    subject, body = f.get("subject") or "", f.get("body") or ""
    name = (f.get("name") or "").strip()[:200]
    audience = f.get("audience") if f.get("audience") in ("borrower", "investor") else t.audience
    if action == "reset" and t.system:
        d = et.SYSTEM[t.key]
        t.subject, t.body = d["subject"], d["body"]
        audit(db, user.email, "template.reset", "template", t.id, t.key)
        db.commit()
        flash(request, f"\"{t.name}\" restored to the built-in wording.")
        return redirect(f"/notifications/templates/auto/{t.key}")
    try:
        et.check(subject)
        et.check(body)
        if not subject.strip() or not body.strip():
            raise et.TemplateError("Subject and message are required")
        if not t.system and not name:
            raise et.TemplateError("Give the template a name")
    except et.TemplateError as e:
        db.rollback()
        return _editor(request, db, t, subject, body, name, audience, error=str(e))
    if action == "preview":
        db.rollback()
        return _editor(request, db, t, subject, body, name, audience)
    if action == "test":
        view = NotificationTemplate(key=t.key, system=t.system, name=name or t.name, audience=audience)
        ctx = et.sample_context(db, view)
        ok, err = send_email(db, user.email, "[TEST] " + et.render(subject, ctx).strip(), et.render(body, ctx),
                             "template_test")
        db.commit()
        flash(request, f"Test sent to {user.email}" if ok else f"Test not sent: {err}", "ok" if ok else "warn")
        return _editor(request, db, t, subject, body, name, audience)
    t.subject, t.body = subject, body
    if not t.system:
        t.name, t.audience = name, audience
        if not t.id:
            db.add(t)
    db.flush()
    audit(db, user.email, "template.save", "template", t.id, t.key or t.name)
    db.commit()
    flash(request, f"\"{t.name}\" saved.")
    return redirect(f"/notifications/templates?tab={'auto' if t.system else 'custom'}")


@router.post("/templates/custom/{tid}/delete")
def delete_template(request: Request, tid: int, db=Depends(get_db), user=Depends(admin_only)):
    t = db.get(NotificationTemplate, tid)
    if t and not t.system:
        audit(db, user.email, "template.delete", "template", t.id, t.name)
        db.delete(t)
        db.commit()
        flash(request, f"\"{t.name}\" deleted.")
    return redirect("/notifications/templates?tab=custom")


@router.post("/templates/custom/{tid}/copy")
def copy_template(request: Request, tid: int, db=Depends(get_db), user=Depends(admin_only)):
    src = db.get(NotificationTemplate, tid)
    if not src:
        raise HTTPException(404)
    t = NotificationTemplate(key="", system=False, name=f"{src.name} (copy)"[:200], audience=src.audience,
                             subject=src.subject, body=src.body)
    db.add(t)
    db.commit()
    return redirect(f"/notifications/templates/custom/{t.id}")


@router.get("/{nid}")
def detail(request: Request, nid: int, db=Depends(get_db), user=Depends(current_user)):
    n = db.get(Notification, nid)
    if not n:
        raise HTTPException(404)
    return render(request, "notifications/detail.html", n=n, smtp=smtp_configured())


@router.post("/{nid}/retry")
def retry(request: Request, nid: int, db=Depends(get_db), user=Depends(current_user)):
    n = db.get(Notification, nid)
    if not n:
        raise HTTPException(404)
    n.status = "sending"
    nt.start(db, n)
    flash(request, "Retrying failed deliveries.")
    return redirect(f"/notifications/{nid}")
