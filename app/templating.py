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


def fdate(v, fmt="%m/%d/%Y"):
    if not v:
        return ""
    if isinstance(v, (date, datetime)):
        return v.strftime(fmt)
    return str(v)


env = templates.env
env.filters["usd"] = usd
env.filters["pct"] = pct
env.filters["d"] = fdate
env.filters["prevday"] = lambda v: (v - timedelta(days=1)) if v else v
env.globals["today"] = date.today
from . import __version__  # noqa: E402
env.globals["version"] = __version__
from .services.parties import ENTITY_TYPES, SUFFIXES, US_STATES  # noqa: E402
env.globals.update(US_STATES=US_STATES, ENTITY_TYPES=ENTITY_TYPES, SUFFIXES=SUFFIXES)


def render_string(name: str, **ctx) -> str:
    return env.get_template(name).render(**ctx)


def render_pdf(name: str, **ctx) -> bytes:
    from weasyprint import HTML  # imported lazily: heavy

    if "brand" not in ctx:
        from .db import current_company
        from .services import branding
        ctx["brand"] = branding.context(current_company.get(), ctx.get("s"))
    html = render_string(name, **ctx)
    return HTML(string=html, base_url=str(TEMPLATE_DIR)).write_pdf()
