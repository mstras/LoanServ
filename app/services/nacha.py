"""NACHA (ACH) file builder.

Produces a standard 94-character, blocking-factor-10 file with one batch per SEC code
(PPD for signed authorizations, WEB for portal-initiated debits, CCD for business
accounts). Optionally appends a balancing offset entry against the originator's
settlement account, which some ODFIs require.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

TX_CODES = {
    ("checking", "credit"): "22",
    ("checking", "debit"): "27",
    ("savings", "credit"): "32",
    ("savings", "debit"): "37",
}


class NachaError(ValueError):
    pass


def valid_routing(r: str) -> bool:
    if not re.fullmatch(r"\d{9}", r or ""):
        return False
    w = [3, 7, 1] * 3
    return sum(int(c) * w[i] for i, c in enumerate(r)) % 10 == 0


def _clean(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9 &'\-.,/#]", " ", s).upper()


def alnum(s: str, n: int) -> str:
    return _clean(s)[:n].ljust(n)


def num(v, n: int) -> str:
    s = str(v)
    if len(s) > n:
        raise NachaError(f"value {v} does not fit in {n} digits")
    return s.rjust(n, "0")


def cents(amount: Decimal) -> int:
    return int((Decimal(amount) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


@dataclass
class Entry:
    name: str
    routing: str
    account: str
    account_type: str  # checking|savings
    amount: Decimal
    direction: str  # debit|credit
    individual_id: str = ""
    sec_code: str = "PPD"
    ref: object = None  # caller's object, receives trace number
    trace: str = ""


@dataclass
class Originator:
    immediate_destination: str  # ODFI routing (9 digits)
    destination_name: str
    immediate_origin: str  # usually ODFI routing or "1"+EIN; up to 10 chars
    origin_name: str
    company_name: str
    company_id: str  # 10 chars, typically "1" + EIN
    entry_description: str = "LOAN PMT"
    discretionary: str = ""
    offset_routing: str = ""
    offset_account: str = ""
    offset_account_type: str = "checking"
    balanced: bool = False
    line_ending: str = "\n"


@dataclass
class NachaFile:
    text: str
    entry_count: int
    total_debits: Decimal
    total_credits: Decimal
    batches: list = field(default_factory=list)


def build(orig: Originator, entries: list[Entry], effective: date, file_id_modifier: str = "A",
          now: datetime | None = None) -> NachaFile:
    now = now or datetime.now()
    if not entries:
        raise NachaError("no entries")
    if not valid_routing(orig.immediate_destination):
        raise NachaError("Immediate destination (ODFI routing) is not a valid ABA number")
    origin = (orig.immediate_origin or "").strip()
    if not origin or not re.fullmatch(r"[0-9A-Za-z ]{1,10}", origin):
        raise NachaError("Immediate origin must be 1–10 alphanumeric characters")
    if orig.balanced:
        if not valid_routing(orig.offset_routing or ""):
            raise NachaError("Balanced ACH file requires a valid offset routing number")
        if not re.fullmatch(r"[0-9A-Za-z\- ]{1,17}", orig.offset_account or ""):
            raise NachaError("Balanced ACH file requires a valid offset account number")
    odfi8 = orig.immediate_destination[:8]
    for e in entries:
        if (e.sec_code or "").upper() not in ("PPD", "CCD", "WEB", "CTX"):
            raise NachaError(f"Unsupported SEC code {e.sec_code!r} for {e.name}")
        if not valid_routing(e.routing):
            raise NachaError(f"Invalid routing number {e.routing} for {e.name}")
        if not re.fullmatch(r"[0-9A-Za-z\- ]{1,17}", e.account or ""):
            raise NachaError(f"Invalid account number for {e.name}")
        if Decimal(e.amount) <= 0:
            raise NachaError(f"Amount must be positive for {e.name}")

    lines: list[str] = []
    lines.append(
        "1" + "01" + " " + orig.immediate_destination + origin.rjust(10)[:10]
        + now.strftime("%y%m%d") + now.strftime("%H%M") + file_id_modifier
        + "094" + "10" + "1" + alnum(orig.destination_name, 23) + alnum(orig.origin_name, 23) + " " * 8
    )

    by_sec: dict[str, list[Entry]] = {}
    for e in entries:
        by_sec.setdefault(e.sec_code.upper(), []).append(e)

    trace_seq = 1
    file_entry_count = file_hash = file_debit = file_credit = 0
    batch_no = 0
    summaries = []
    for sec, items in by_sec.items():
        batch_no += 1
        batch_items = list(items)
        if orig.balanced:
            deb = sum(cents(e.amount) for e in items if e.direction == "debit")
            cred = sum(cents(e.amount) for e in items if e.direction == "credit")
            net = deb - cred
            if net and orig.offset_routing and orig.offset_account:
                batch_items.append(Entry(name=orig.company_name, routing=orig.offset_routing,
                                         account=orig.offset_account, account_type=orig.offset_account_type,
                                         amount=Decimal(abs(net)) / 100,
                                         direction="credit" if net > 0 else "debit",
                                         individual_id="OFFSET", sec_code=sec))
        has_debit = any(e.direction == "debit" for e in batch_items)
        has_credit = any(e.direction == "credit" for e in batch_items)
        scc = "200" if (has_debit and has_credit) else ("225" if has_debit else "220")
        lines.append(
            "5" + scc + alnum(orig.company_name, 16) + alnum(orig.discretionary, 20)
            + alnum(orig.company_id, 10) + sec + alnum(orig.entry_description, 10)
            + alnum(effective.strftime("%b %d"), 6) + effective.strftime("%y%m%d") + "   " + "1"
            + odfi8 + num(batch_no, 7)
        )
        count = bhash = bdebit = bcredit = 0
        for e in batch_items:
            code = TX_CODES[(e.account_type, e.direction)]
            amt = cents(e.amount)
            trace = odfi8 + num(trace_seq, 7)
            trace_seq += 1
            e.trace = trace
            name_field = alnum(e.name, 22)
            disc = "  " if sec != "WEB" else "S "  # WEB: S = single entry
            lines.append(
                "6" + code + e.routing[:8] + e.routing[8] + alnum(e.account, 17) + num(amt, 10)
                + alnum(e.individual_id, 15) + name_field + disc + "0" + trace
            )
            count += 1
            bhash += int(e.routing[:8])
            if e.direction == "debit":
                bdebit += amt
            else:
                bcredit += amt
        lines.append(
            "8" + scc + num(count, 6) + num(bhash % 10**10, 10) + num(bdebit, 12) + num(bcredit, 12)
            + alnum(orig.company_id, 10) + " " * 19 + " " * 6 + odfi8 + num(batch_no, 7)
        )
        summaries.append({"sec": sec, "count": count, "debits": bdebit, "credits": bcredit})
        file_entry_count += count
        file_hash += bhash
        file_debit += bdebit
        file_credit += bcredit

    record_count = len(lines) + 1
    block_count = (record_count + 9) // 10
    lines.append(
        "9" + num(batch_no, 6) + num(block_count, 6) + num(file_entry_count, 8)
        + num(file_hash % 10**10, 10) + num(file_debit, 12) + num(file_credit, 12) + " " * 39
    )
    while len(lines) % 10:
        lines.append("9" * 94)
    for ln in lines:
        if len(ln) != 94:
            raise NachaError(f"Generated NACHA record has invalid length {len(ln)} (expected 94)")
    return NachaFile(text=orig.line_ending.join(lines) + orig.line_ending, entry_count=file_entry_count,
                     total_debits=Decimal(file_debit) / 100, total_credits=Decimal(file_credit) / 100,
                     batches=summaries)
