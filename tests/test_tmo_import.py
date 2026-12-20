"""The TMO importer, run end to end against the made-up TMO company in scripts/demo_tmo.py."""
import os
import sys
from decimal import Decimal as D

import pytest
from sqlalchemy.orm import sessionmaker

from app.db import Base, make_engine
from app.importers import tmo
from app.models import Distribution, Investor, Loan, Participation, Transaction, TrustAccount, TrustEntry

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
from demo_tmo import fake_tmo_file  # noqa: E402


@pytest.fixture
def db():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    yield s
    s.close()


def test_import_archives_every_loan_at_tmo_balances(db):
    logs = []
    with fake_tmo_file():
        res = tmo.run_import(db, "demo.TMO", log=logs.append)
    c = res["counts"]
    assert c["loans"] == 4 and c["borrowers"] == 4 and c["investors"] == 2
    assert c["principal_mismatches"] == 0 and res["warnings"] == []
    assert any("matches TMO on 4 of 4 loans" in line for line in logs)

    loans = {ln.loan_number: ln for ln in db.query(Loan)}
    assert all(ln.frozen and ln.source == "tmo" for ln in loans.values())
    assert loans["SB-1001"].status == "paid_off" and loans["SB-1001"].principal_balance == 0
    assert loans["SB-1002"].status == "archived" and loans["SB-1002"].principal_balance == D("325000.00")
    assert loans["SB-1003"].principal_balance == D("225000.00")  # funding plus two draws
    # investor shares follow the paydown, so the loan is fully covered
    parts = db.query(Participation).filter(Participation.loan_id == loans["SB-1002"].id).all()
    assert sum(p.balance for p in parts) == D("325000.00")
    assert db.query(Transaction).filter(Transaction.historical.is_(True)).count() > 100
    assert db.query(Distribution).filter(Distribution.historical.is_(True)).count() > 50
    assert db.query(TrustAccount).filter(TrustAccount.external_id == "T1").count() == 1
    assert db.query(TrustEntry).filter(TrustEntry.source == "tmo").count() > 0
    assert db.query(Investor).filter(Investor.tin_last4 == "6781").one().send_1099


def test_second_import_needs_replace(db):
    with fake_tmo_file():
        tmo.run_import(db, "demo.TMO", log=lambda m: None)
        with pytest.raises(tmo.TmoImportError, match="already imported"):
            tmo.run_import(db, "demo.TMO", log=lambda m: None)
        res = tmo.run_import(db, "demo.TMO", replace=True, log=lambda m: None)
    assert res["counts"]["loans"] == 4
    assert db.query(Loan).count() == 4


def test_not_a_tmo_file():
    with fake_tmo_file():
        tmo.tables = lambda path: ["Some Table"]  # restored when the block ends
        with pytest.raises(tmo.TmoImportError, match="Not a TMO loan-servicing database"):
            tmo.Importer(None, "x.TMO").run()
