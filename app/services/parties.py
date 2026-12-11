"""Borrowers and investors as parties: an individual (first / middle / last / suffix) or an entity (LLC, trust,
IRA …) with a contact person. `name` stays the display name everything else uses, and is rebuilt from the parts."""
from __future__ import annotations

import re

US_STATES = [
    ("AL", "Alabama"), ("AK", "Alaska"), ("AZ", "Arizona"), ("AR", "Arkansas"), ("CA", "California"),
    ("CO", "Colorado"), ("CT", "Connecticut"), ("DE", "Delaware"), ("DC", "District of Columbia"), ("FL", "Florida"),
    ("GA", "Georgia"), ("HI", "Hawaii"), ("ID", "Idaho"), ("IL", "Illinois"), ("IN", "Indiana"), ("IA", "Iowa"),
    ("KS", "Kansas"), ("KY", "Kentucky"), ("LA", "Louisiana"), ("ME", "Maine"), ("MD", "Maryland"),
    ("MA", "Massachusetts"), ("MI", "Michigan"), ("MN", "Minnesota"), ("MS", "Mississippi"), ("MO", "Missouri"),
    ("MT", "Montana"), ("NE", "Nebraska"), ("NV", "Nevada"), ("NH", "New Hampshire"), ("NJ", "New Jersey"),
    ("NM", "New Mexico"), ("NY", "New York"), ("NC", "North Carolina"), ("ND", "North Dakota"), ("OH", "Ohio"),
    ("OK", "Oklahoma"), ("OR", "Oregon"), ("PA", "Pennsylvania"), ("RI", "Rhode Island"), ("SC", "South Carolina"),
    ("SD", "South Dakota"), ("TN", "Tennessee"), ("TX", "Texas"), ("UT", "Utah"), ("VT", "Vermont"),
    ("VA", "Virginia"), ("WA", "Washington"), ("WV", "West Virginia"), ("WI", "Wisconsin"), ("WY", "Wyoming"),
    ("PR", "Puerto Rico"), ("GU", "Guam"), ("VI", "U.S. Virgin Islands"), ("AS", "American Samoa"),
    ("MP", "Northern Mariana Islands"), ("AA", "Armed Forces Americas"), ("AE", "Armed Forces Europe"),
    ("AP", "Armed Forces Pacific"),
]
STATE_CODES = {c for c, _ in US_STATES}
_BY_NAME = {n.upper(): c for c, n in US_STATES}

ENTITY_TYPES = ["LLC", "Corporation", "Limited partnership", "General partnership", "Trust", "IRA / retirement account",
                "Estate", "Non-profit", "Sole proprietorship", "Other"]
SUFFIXES = ["Jr.", "Sr.", "II", "III", "IV", "V", "MD", "PhD", "Esq."]
ENTITY_WORDS = re.compile(
    r"\b(LLC|L\.L\.C|INC|INCORPORATED|CORP|CORPORATION|CO\.|COMPANY|LP|L\.P|LLP|LTD|LIMITED|TRUST|TRUSTEE|IRA|401K|"
    r"FUND|PARTNERS|PARTNERSHIP|HOLDINGS|GROUP|PROPERTIES|ESTATE OF|CAPITAL|INVESTMENTS?|ENTERPRISES|ASSOCIATES|"
    r"CUSTODIAN|FBO|BANK|FOUNDATION|CHURCH|MINISTR(Y|IES)|DEVELOPMENT|REALTY|VENTURES)\b", re.I)
_SUFFIX_RE = re.compile(r"^(jr|sr|ii|iii|iv|v|md|phd|esq)\.?$", re.I)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ZIP_RE = re.compile(r"^\d{5}(-?\d{4})?$")


def norm_state(value: str) -> str:
    """'nj', 'N.J.', 'New Jersey' -> 'NJ'; anything unrecognised is kept as typed."""
    v = (value or "").strip()
    u = v.upper().replace(".", "")
    if u in STATE_CODES:
        return u
    return _BY_NAME.get(u, v)


def looks_like_entity(name: str) -> bool:
    return bool(ENTITY_WORDS.search(name or ""))


def split_name(full: str) -> tuple[str, str, str, str]:
    """'Smith, John A. Jr.' or 'John A. Smith Jr.' -> ('John', 'A.', 'Smith', 'Jr.')."""
    full = re.sub(r"\s+", " ", (full or "").strip())
    if not full:
        return "", "", "", ""
    if "," in full:
        last, rest = [x.strip() for x in full.split(",", 1)]
        parts = rest.split()
        suffix = parts.pop() if parts and _SUFFIX_RE.match(parts[-1]) else ""
        if not parts:  # "John Smith, Jr."
            words = last.split()
            return (words[0], " ".join(words[1:-1]), words[-1], rest) if len(words) > 1 else ("", "", last, rest)
        return parts[0], " ".join(parts[1:]), last, suffix
    parts = full.split()
    suffix = parts.pop() if len(parts) > 2 and _SUFFIX_RE.match(parts[-1]) else ""
    if len(parts) == 1:
        return "", "", parts[0], suffix
    return parts[0], " ".join(parts[1:-1]), parts[-1], suffix


def display_name(p) -> str:
    if p.party_type == "entity":
        return (p.entity_name or "").strip()
    return " ".join(x for x in [p.first_name, p.middle_name, p.last_name, p.suffix] if x).strip()


def contact_name(p) -> str:
    """The person to address: the individual, or an entity's contact."""
    return " ".join(x for x in [p.first_name, p.last_name] if x).strip()


def guess(p):
    """Fill the new name fields from `name` for a record created before they existed (or by an import)."""
    if p.first_name or p.last_name or p.entity_name:
        return
    if looks_like_entity(p.name):
        p.party_type, p.entity_name = "entity", p.name
    else:
        p.party_type = "individual"
        p.first_name, p.middle_name, p.last_name, p.suffix = split_name(p.name)
        if not p.first_name and not p.last_name:
            p.party_type, p.entity_name = "entity", p.name


PROBLEM_FIELDS = {"Enter the entity's legal name": "entity_name", "Enter a first and last name": "last_name",
                  "That email address doesn't look right": "email", "ZIP should be 5 digits or ZIP+4": "zip",
                  "Choose a state from the list": "state"}


def problem_fields(problems: list[str], prefix: str = "") -> dict:
    """Problems from apply_form, keyed by the form field they belong to."""
    return {prefix + PROBLEM_FIELDS.get(p, ""): p if p.endswith(".") else p + "." for p in problems}


def apply_form(p, f) -> list[str]:
    """Copy the name/contact/address fields from a submitted form onto a borrower or investor; returns problems."""
    g = lambda k: (f.get(k) or "").strip()  # noqa: E731
    if g("name") and not (g("first_name") or g("last_name") or g("entity_name")):
        # a plain "name" (older forms, scripts): split it the way imports are
        p.first_name = p.middle_name = p.last_name = p.suffix = p.entity_name = ""
        p.name = g("name")
        guess(p)
        f = {**{k: getattr(p, k) or "" for k in ("party_type", "first_name", "middle_name", "last_name", "suffix",
                                                  "entity_name")}, **{k: v for k, v in dict(f).items() if k != "name" and (v or "").strip()}}
        g = lambda k: (f.get(k) or "").strip()  # noqa: E731
    p.party_type = "entity" if g("party_type") == "entity" else "individual"
    for k in ("first_name", "middle_name", "last_name", "suffix", "entity_name", "contact_title", "email", "phone",
              "mobile_phone", "address1", "address2", "city", "zip"):
        if hasattr(p, k):
            setattr(p, k, g(k))
    p.entity_type = g("entity_type") if g("entity_type") in ENTITY_TYPES else ""
    p.formation_state = norm_state(g("formation_state")) if p.party_type == "entity" else ""
    p.state = norm_state(g("state"))
    p.email = p.email.lower()
    problems = []
    if p.party_type == "entity":
        if not p.entity_name:
            problems.append("Enter the entity's legal name")
    elif not (p.first_name and p.last_name):
        problems.append("Enter a first and last name")
    if p.email and not EMAIL_RE.match(p.email):
        problems.append("That email address doesn't look right")
    if p.zip and not ZIP_RE.match(p.zip):
        problems.append("ZIP should be 5 digits or ZIP+4")
    if p.state and p.state not in STATE_CODES:
        problems.append("Choose a state from the list")
    p.name = display_name(p) or p.name
    return problems


def party_ctx(p) -> dict:
    """Merge fields for a borrower or investor in any email."""
    return {"name": p.name, "email": p.email, "first_name": p.greeting_name or p.name,
            "last_name": p.last_name or "", "contact_name": contact_name(p) or p.name}


def needs_review(p) -> bool:
    """Records whose name couldn't be split cleanly (e.g. one-word names from an import)."""
    if p.party_type == "entity":
        return not p.entity_name
    return not (p.first_name and p.last_name)
