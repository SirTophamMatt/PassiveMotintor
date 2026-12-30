"""Test bootstrap.

`app.config` resolves BASE_DIR (config.json, unified_monitor.db, backups) at
import time, so the redirect to a throwaway directory has to happen before any
`app.*` module is imported — hence module level, not a fixture. Without this a
test run would touch the real database.
"""
import os
import tempfile

os.environ["UM_DATA_DIR"] = tempfile.mkdtemp(prefix="um-tests-")

import pytest  # noqa: E402

from app import config, database, shared_cache  # noqa: E402

# The value shipped in app/config.py, read before any fixture can patch it —
# tests/test_emcop_off.py asserts it is still False.
SHIPPED_EMCOP_ENABLED = config.EMCOP_ENABLED

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures")


def load_fixture(name):
    """Raw bytes of an HTML fixture, as the scraper would receive them."""
    with open(os.path.join(FIXTURE_DIR, name), "rb") as fh:
        return fh.read()


@pytest.fixture
def db(monkeypatch, tmp_path):
    """A fresh, fully-migrated database per test."""
    path = str(tmp_path / "unified_monitor.db")
    monkeypatch.setattr(database, "DB_FILE", path)
    monkeypatch.setattr(database, "BACKUP_DIR", str(tmp_path / "backups"))
    database.init_db()
    shared_cache.reset_all()
    return path


@pytest.fixture(autouse=True)
def emcop_on(monkeypatch):
    """EM-COP access is switched OFF in production (config.EMCOP_ENABLED). The
    power feature's own tests still run as if it were on, so the feature stays
    correct for the day it is switched back; tests/test_emcop_off.py sets it
    off again and checks that nothing reaches EM-COP."""
    monkeypatch.setattr(config, "EMCOP_ENABLED", True)
