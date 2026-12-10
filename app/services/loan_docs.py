"""Loan documents: types, safe storage and how each kind of file is served."""
from __future__ import annotations

import re
import uuid
from datetime import date
from pathlib import Path

from .. import config

MAX_BYTES = 50 * 1024 * 1024
MAX_FILES = 20  # per upload

CATEGORIES = [
    ("note", "Promissory note"),
    ("security", "Deed of trust / mortgage"),
    ("agreement", "Loan agreement"),
    ("guaranty", "Guaranty"),
    ("closing", "Closing statement"),
    ("title", "Title & escrow"),
    ("appraisal", "Appraisal & valuation"),
    ("insurance", "Insurance"),
    ("entity", "Entity & borrower documents"),
    ("construction", "Draws & inspections"),
    ("modification", "Modifications & extensions"),
    ("correspondence", "Correspondence"),
    ("payoff", "Payoff & release"),
    ("other", "Other"),
]
LABELS = dict(CATEGORIES)

# shown in the browser; everything else downloads (never HTML or SVG inline: they could run scripts)
INLINE = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
          ".gif": "image/gif", ".webp": "image/webp", ".txt": "text/plain; charset=utf-8"}


def label(category: str) -> str:
    return LABELS.get(category or "", "Uncategorized")


def safe_name(filename: str) -> str:
    base = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]  # some browsers send C:\path\name
    name = re.sub(r"[^A-Za-z0-9._ ()-]", "_", base).strip(" .") or "file"
    stem, ext = Path(name).stem[:140], Path(name).suffix[:12]
    return f"{stem}{ext}"


def describe(filename: str) -> str:
    """A readable default description from a file name: 'deed_of-trust.pdf' → 'Deed of trust'."""
    stem = re.sub(r"(?<=\S)[_-]+(?=\S)", " ", Path(filename).stem)  # keep " - " separators
    stem = re.sub(r"\s+", " ", stem.replace("_", " ")).strip()
    return (stem[:1].upper() + stem[1:])[:300] if stem else filename


def new_path(loan_id: int, name: str) -> Path:
    folder = config.company_storage() / "documents" / str(int(loan_id))
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{date.today():%Y%m%d}-{uuid.uuid4().hex[:8]}-{name}"  # never overwrites another upload


def inline_type(file_name: str) -> str | None:
    return INLINE.get(Path(file_name or "").suffix.lower())


def kind(file_name: str) -> str:
    ext = Path(file_name or "").suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".tif", ".tiff"):
        return "image"
    if ext in (".doc", ".docx", ".rtf", ".odt", ".txt"):
        return "doc"
    if ext in (".xls", ".xlsx", ".csv", ".ods"):
        return "sheet"
    return "file"


# first match wins: the more specific phrases come first
GUESS = [
    ("guaranty", r"guarant"),
    ("security", r"deed of trust|\bdot\b|mortgage|assignment of rents|ucc"),
    ("note", r"promissory|\bnote\b"),
    ("modification", r"modif|extension|amendment|forbearance"),
    ("payoff", r"payoff|pay off|reconvey|release|satisfaction"),
    ("closing", r"closing|settlement|\bhud\b|alta|\bcd\b|disclosure"),
    ("title", r"title|escrow instruction|survey|prelim"),
    ("appraisal", r"apprais|\bbpo\b|valuation|\bavm\b"),
    ("insurance", r"insur|binder|\bpolicy\b|\bcoi\b|flood|hazard"),
    ("construction", r"\bdraw|inspection|budget|scope of work|lien waiver|invoice"),
    ("entity", r"operating agreement|articles|bylaws|\bein\b|good standing|w-?9|resolution|driver|passport|\bid\b"),
    ("agreement", r"loan agreement|agreement|commitment|term sheet"),
    ("correspondence", r"letter|email|notice|correspond"),
]


def guess(filename: str) -> str:
    text = re.sub(r"[_\-.]+", " ", Path(filename or "").stem).lower()
    for cat, pattern in GUESS:
        if re.search(pattern, text):
            return cat
    return "other"


def serve(d, view: bool = False):
    """A document as a download — or shown in the browser for PDFs and images when `view` is set."""
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    if not d.path or not Path(d.path).exists():
        raise HTTPException(404, "File not available")
    root = config.company_storage().resolve()
    if root not in Path(d.path).resolve().parents:
        raise HTTPException(403)
    inline = inline_type(d.file_name) if view else None
    headers = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"}
    if inline:
        return FileResponse(d.path, media_type=inline, filename=d.file_name, content_disposition_type="inline",
                            headers=headers)
    return FileResponse(d.path, filename=d.file_name, media_type="application/octet-stream", headers=headers)


def set_sharing(d, borrower: bool, investors: bool) -> bool:
    """Update who can see a document in the portals; True when something changed."""
    from datetime import datetime, timezone
    changed = (bool(d.share_borrower), bool(d.share_investors)) != (borrower, investors)
    if changed and (borrower or investors) and not (d.share_borrower or d.share_investors):
        d.shared_at = datetime.now(timezone.utc).replace(tzinfo=None)
    d.share_borrower, d.share_investors = borrower, investors
    if not (borrower or investors):
        d.shared_at = None
    return changed


def sharing_text(d) -> str:
    who = [w for w, on in (("borrower", d.share_borrower), ("investors", d.share_investors)) if on]
    return "shared with " + " and ".join(who) if who else "not shared"


def borrower_docs(db, borrower):
    from ..models import Document, Loan
    return (db.query(Document).join(Loan, Document.loan_id == Loan.id)
            .filter(Loan.borrower_id == borrower.id, Document.share_borrower.is_(True))
            .order_by(Document.doc_date.desc(), Document.id.desc()).all())


def investor_docs(db, investor):
    from ..models import Document, Participation
    loan_ids = {p.loan_id for p in db.query(Participation).filter(Participation.investor_id == investor.id)}
    if not loan_ids:
        return []
    return (db.query(Document).filter(Document.loan_id.in_(loan_ids), Document.share_investors.is_(True))
            .order_by(Document.doc_date.desc(), Document.id.desc()).all())


def notify(db, loan, docs: list, borrower: bool, investors: bool) -> dict:
    """Email the borrower and/or the loan's investors that documents were shared with them.

    One email per person, listing every document. Only people who can sign in to that portal (portal on, an email
    address and a portal password) are emailed; the files are never attached."""
    from .. import config
    from ..models import Participation
    from . import email_templates as et
    from .common import get_settings
    from .parties import party_ctx
    s = get_settings(db)
    prop = loan.properties[0].address if loan.properties else ""
    out = {"sent": 0, "failed": 0, "skipped": [], "error": ""}

    def items(want):
        return [{"description": d.description or d.file_name, "type": label(d.category) if d.category else "",
                 "date": d.doc_date, "file_name": d.file_name} for d in docs if want(d)]

    def send(key, person, link, documents):
        if not documents:
            return
        if not person.email or not person.portal_password_hash:
            out["skipped"].append(person.name)
            return
        ok, err = et.send_system(db, key, person.email, {**party_ctx(person), "loan_number": loan.loan_number,
                                                         "property": prop, "documents": documents,
                                                         "portal_link": link}, loan_id=loan.id)
        out["sent" if ok else "failed"] += 1
        out["error"] = out["error"] or ("" if ok else err)

    if borrower and s.get("portal_enabled") == "1" and loan.borrower:
        send("document_shared", loan.borrower, config.portal_url(), items(lambda d: d.share_borrower))
    if investors and s.get("investor_portal_enabled") == "1":
        link = config.portal_url("").replace("/portal", "/investor")
        seen = set()
        for p in db.query(Participation).filter(Participation.loan_id == loan.id):
            inv = p.investor
            key = (inv.email or "").lower() or f"id{inv.id}"
            if key in seen:
                continue
            seen.add(key)
            send("document_shared_investor", inv, link, items(lambda d: d.share_investors))
    return out


def notify_text(res: dict) -> str:
    bits = []
    if res["sent"]:
        bits.append(f"emailed {res['sent']} {'person' if res['sent'] == 1 else 'people'}")
    if res["failed"]:
        bits.append(f"couldn't email {res['failed']} ({res['error']})")
    if res["skipped"]:
        bits.append("not emailed (no portal account yet): " + ", ".join(res["skipped"]))
    return "; ".join(bits)
