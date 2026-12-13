import os
from contextvars import ContextVar
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.templating import Jinja2Templates

TEMPLATE_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))


def usd(v, blank_zero=False):
    if v is None or v == "":
        return ""
    v = Decimal(v)
    if blank_zero and v == 0:
        return ""
    s = f"${abs(v):,.2f}"
    return f"-{s}" if v < 0 else s


def pct(v, places=3):
    if v is None:
        return ""
    s = f"{Decimal(v) * 100:.{places}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return f"{s}%"


display_tz: ContextVar[str | None] = ContextVar("display_tz", default=None)


def company_zone(s: dict | None = None) -> ZoneInfo:
    """Resolve the company's IANA time zone (Settings -> TZ env -> America/New_York -> UTC)."""
    tz_name = (s or {}).get("timezone") or display_tz.get() or os.environ.get("TZ") or "America/New_York"
    for name in (tz_name, os.environ.get("TZ"), "America/New_York"):
        try:
            if name:
                return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return ZoneInfo("UTC")


def company_today(s: dict | None = None) -> date:
    """Today's calendar date in the company's time zone."""
    return datetime.now(company_zone(s)).date()


def local_day_bounds_utc(day: date, s: dict | None = None) -> tuple[datetime, datetime]:
    """[start, end) naive UTC bounds for a local calendar day in the company's time zone."""
    tz = company_zone(s)
    start_local = datetime(day.year, day.month, day.day, tzinfo=tz)
    end_local = datetime(day.year, day.month, day.day, tzinfo=tz) + timedelta(days=1)
    return (start_local.astimezone(timezone.utc).replace(tzinfo=None),
            end_local.astimezone(timezone.utc).replace(tzinfo=None))


def local_zone() -> ZoneInfo:
    """The company's time zone for showing timestamps (Settings), else TZ, else US Eastern."""
    return company_zone()


def to_local(v: datetime) -> datetime:
    """Stored timestamps are UTC without a zone; convert for display."""
    return (v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v).astimezone(local_zone()).replace(tzinfo=None)


def fdate(v, fmt="%m/%d/%Y"):
    if not v:
        return ""
    if isinstance(v, datetime):
        return to_local(v).strftime(fmt)
    if isinstance(v, date):
        return v.strftime(fmt)
    return str(v)


env = templates.env
env.filters["usd"] = usd


def filesize(n) -> str:
    n = float(n or 0)
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} GB"


def label(v) -> str:
    """A stored code shown as words: 'paid_off' → 'Paid off'. Leaves the rest of the text alone."""
    t = str(v or "").replace("_", " ").strip()
    if t == "cancelled":
        t = "canceled"
    t = " ".join(_UPPER.get(w.lower(), w) for w in t.split(" "))
    return t[:1].upper() + t[1:]


_UPPER = {"ach": "ACH", "nacha": "NACHA", "ppd": "PPD", "ccd": "CCD", "pdf": "PDF", "io": "IO", "tmo": "TMO"}


env.filters["label"] = label
env.filters["filesize"] = filesize
env.filters["pct"] = pct
env.filters["d"] = fdate
env.filters["prevday"] = lambda v: (v - timedelta(days=1)) if v else v
env.globals["today"] = date.today
env.globals["now_utc"] = lambda: datetime.now(timezone.utc).replace(tzinfo=None)
from . import __version__  # noqa: E402
env.globals["version"] = __version__
from .services import updates as _updates  # noqa: E402
env.globals["update_available"] = _updates.available
from .services import listing as _listing  # noqa: E402
env.globals["url_with"] = _listing.url_with
env.globals["page_numbers"] = _listing.page_numbers
from .services.parties import ENTITY_TYPES, SUFFIXES, US_STATES  # noqa: E402
env.globals.update(US_STATES=US_STATES, ENTITY_TYPES=ENTITY_TYPES, SUFFIXES=SUFFIXES)


def render_string(name: str, **ctx) -> str:
    return env.get_template(name).render(**ctx)


def _pdf_url_fetcher(allowed_dir: Path | None):
    """Restrict WeasyPrint to local branding files for the current company; block all network and other file URIs."""
    from urllib.parse import unquote, urlparse
    from urllib.request import url2pathname
    from weasyprint.urls import URLFetcher

    root = allowed_dir.resolve() if allowed_dir else None

    class _BrandingOnlyFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            parsed = urlparse(url or "")
            if parsed.scheme != "file" or parsed.netloc not in ("", "localhost") or root is None:
                raise ValueError(f"Blocked URL in PDF rendering: {parsed.scheme or 'relative'}")
            target = Path(url2pathname(unquote(parsed.path))).resolve()
            if not target.is_file() or root not in target.parents:
                raise ValueError("Blocked local file access in PDF rendering")
            return super().fetch(target.as_uri(), headers)

    return _BrandingOnlyFetcher(allowed_protocols=["file"])


def render_pdf(name: str, **ctx) -> bytes:
    from weasyprint import HTML  # imported lazily: heavy
    from . import config
    from .db import current_company

    if ctx.get("s") and ctx["s"].get("timezone"):
        display_tz.set(ctx["s"]["timezone"])
    slug = current_company.get()
    if "brand" not in ctx:
        from .services import branding
        ctx["brand"] = branding.context(slug, ctx.get("s"))
    branding_dir = (config.STORAGE_DIR / slug / "branding") if slug else None
    html = render_string(name, **ctx)
    return HTML(string=html, base_url=str(TEMPLATE_DIR), url_fetcher=_pdf_url_fetcher(branding_dir)).write_pdf()
