"""Paging and sorting for long lists (loans, borrowers, investors)."""
from __future__ import annotations

import math
from urllib.parse import urlencode

PER_PAGE = (25, 50, 100, 200)


def _key(v):
    """Sort key that copes with missing values and mixed types: blanks always last."""
    if v is None or v == "":
        return (1, "")
    if isinstance(v, str):
        return (0, v.lower())
    return (0, v)


def sort_rows(rows: list, sort: str, desc: bool, keys: dict, default: str) -> tuple[list, str, bool]:
    key = sort if sort in keys else default
    fn = keys[key]
    present = [r for r in rows if fn(r) not in (None, "")]
    blank = [r for r in rows if fn(r) in (None, "")]
    present.sort(key=lambda r: _key(fn(r)), reverse=desc)
    return present + blank, key, desc


def page_of(rows: list, page: int, per: int) -> dict:
    per = per if per in PER_PAGE else 50
    total = len(rows)
    pages = max(1, math.ceil(total / per))
    page = min(max(page, 1), pages)
    start = (page - 1) * per
    return {"rows": rows[start:start + per], "page": page, "pages": pages, "per": per, "total": total,
            "first": start + 1 if total else 0, "last": min(start + per, total)}


def url_with(request, **changes) -> str:
    """This page's address with some query values changed (None removes one)."""
    params = dict(request.query_params)
    for k, v in changes.items():
        if v is None or v == "":
            params.pop(k, None)
        else:
            params[k] = str(v)
    return request.url.path + ("?" + urlencode(params) if params else "")


def page_numbers(page: int, pages: int) -> list:
    """1 … 4 5 [6] 7 8 … 40 — None marks a gap."""
    want = {1, pages, page - 2, page - 1, page, page + 1, page + 2}
    out, last = [], 0
    for n in sorted(x for x in want if 1 <= x <= pages):
        if n - last > 1:
            out.append(None)
        out.append(n)
        last = n
    return out
