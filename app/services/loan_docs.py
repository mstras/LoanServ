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
