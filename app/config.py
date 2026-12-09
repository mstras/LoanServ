"""Environment-driven configuration."""
import os
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///")  # sqlite (default) or postgresql+psycopg://…
if DATABASE_URL.startswith("sqlite"):
    DATABASE_URL = "sqlite:///"
SYSTEM_DATABASE_URL = f"sqlite:///{DATA_DIR / 'system.db'}"
COMPANIES_DIR = DATA_DIR / "companies"
LEGACY_DB = DATA_DIR / "loanserv.db"  # single-company database from v1.0.x
SECRET_KEY = os.getenv("SECRET_KEY", "change-me-please")
# Fernet key used to encrypt bank account / TIN numbers at rest. If unset it is derived
# from SECRET_KEY. Back it up: without it stored account numbers cannot be decrypted.
ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY", "")
BASE_URL = os.getenv("BASE_URL", "http://localhost:8080").rstrip("/")
TZ = os.getenv("TZ", "America/New_York")

ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@example.com")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin")

SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", "")
SMTP_STARTTLS = _bool("SMTP_STARTTLS", True)
SMTP_SSL = _bool("SMTP_SSL", False)

ENABLE_SCHEDULER = _bool("ENABLE_SCHEDULER", True)
DAILY_JOB_HOUR = int(os.getenv("DAILY_JOB_HOUR", "2"))
SECURE_COOKIES = _bool("SECURE_COOKIES", False)

STORAGE_DIR = DATA_DIR / "files"


def company_storage():
    """Per-company folder for statements, uploads and TMO attachments."""
    from .db import current_company
    slug = current_company.get() or "default"
    return STORAGE_DIR / slug


def portal_url(path: str = "") -> str:
    """Borrower-portal link for the current company (the ?c= tells the portal which company file to open)."""
    from .db import current_company
    slug = current_company.get()
    return f"{BASE_URL}/portal{path}" + (f"?c={slug}" if slug else "")
