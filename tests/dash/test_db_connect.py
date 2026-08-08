"""db.connect() must not disturb the process-global active account."""
import sqlite3

import pytest

from journal import db


@pytest.fixture
def two_accounts(tmp_path, monkeypatch):
    """Two registered accounts in an isolated data directory."""
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "alpha")
    db.register_account("222222222", "beta")
    db.activate("111111111")
    return "111111111", "222222222"


def test_connect_does_not_change_active_db(two_accounts):
    alpha, beta = two_accounts
    before = db.DB_PATH
    with db.connect(beta) as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('who', 'beta')")
    assert db.DB_PATH == before, "connect() leaked into the global active account"


def test_connect_writes_to_the_named_account(two_accounts):
    alpha, beta = two_accounts
    with db.connect(beta) as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('who', 'beta')")
    with db.connect(alpha) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key='who'").fetchone()
    assert row is None, "alpha saw beta's write — the two DBs are not isolated"


def test_connect_none_uses_active_db(two_accounts):
    alpha, _ = two_accounts
    with db.connect() as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('who', 'active')")
    with db.connect(alpha) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key='who'").fetchone()
    assert row["value"] == "active"


def test_connect_rolls_back_on_error(two_accounts):
    alpha, _ = two_accounts
    with pytest.raises(ValueError):
        with db.connect(alpha) as conn:
            conn.execute("INSERT INTO meta (key, value) VALUES ('k', 'v')")
            raise ValueError("boom")
    with db.connect(alpha) as conn:
        assert conn.execute("SELECT * FROM meta WHERE key='k'").fetchone() is None


@pytest.mark.parametrize("table", ["settings", "dash_layout", "dash_state", "lockouts"])
def test_dashboard_tables_exist(two_accounts, table):
    alpha, _ = two_accounts
    with db.connect(alpha) as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    assert row is not None, f"{table} was not created by init_db()"
