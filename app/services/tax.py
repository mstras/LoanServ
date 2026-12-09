"""Year-end tax data: 1099-INT for investors (interest paid to them) and 1098 for borrowers."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from ..models import Distribution, Investor

ZERO = Decimal("0.00")
THRESHOLD_1099 = Decimal("10.00")


def investor_1099_rows(db, year: int) -> list[dict]:
    """1099-INT Box 1 per investor: interest + default interest + late charges + other taxable income
    distributed to them, by the date it was paid (matches TMO's own 1099 figures)."""
    totals = defaultdict(lambda: ZERO)
    start, end = date(year, 1, 1), date(year, 12, 31)
    q = (db.query(Distribution.investor_id, Distribution.taxable, Distribution.paid_date, Distribution.paid,
                  Distribution.effective_date)
         .filter(Distribution.paid.is_(True), Distribution.paid_date >= start, Distribution.paid_date <= end))
    for inv_id, taxable, *_ in q:
        totals[inv_id] += taxable
    out = []
    for inv_id, amt in totals.items():
        inv = db.get(Investor, inv_id)
        out.append({"investor": inv, "interest": amt, "reportable": amt >= THRESHOLD_1099 and inv.send_1099})
    return sorted(out, key=lambda r: r["investor"].name.lower())
