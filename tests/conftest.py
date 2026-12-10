import os
import sys

import pytest

os.environ.setdefault("LOANSERV_UPDATE_CHECK", "false")  # no network calls from tests
os.environ.setdefault("DATA_DIR", "/tmp/loanserv-test")
os.environ.setdefault("ENABLE_SCHEDULER", "false")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


@pytest.fixture(scope="session", autouse=True)
def _system_db():
    """Create the system database first, so tests that add users before starting the app work on a fresh DATA_DIR."""
    import app.models  # noqa: F401 — company tables must be known before the first company is created
    from app.companies import bootstrap
    bootstrap()
