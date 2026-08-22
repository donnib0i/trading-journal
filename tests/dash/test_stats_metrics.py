"""Stats must count trading days, and score the thing the system actually
rewards.

Two defects: sessions with zero trades (a sync leaves them behind) were
counted as days, and the headline metric was "Target days", computed from
sessions.target_hit — written from DAILY_TARGET, which is None, so it was
always 0/N (0%). A metric that can only ever read zero teaches nothing.

What the system rewards now is a clean day: no violations.
"""
import pytest
from click.testing import CliRunner

from journal import cli as cli_mod, db
from journal.dash import store


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("999999999", "test")
    db.activate("999999999")
    return "999999999"


def test_empty_sessions_are_not_trading_days(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", 20.0, account=acct)
    with db.get_conn() as conn:                      # what a sync leaves behind
        conn.execute("INSERT INTO sessions (date, total_pnl, trade_count) "
                     "VALUES ('2026-08-11', 0, 0)")
    s = db.get_compliance_stats(days=30)
    assert s["total_sessions"] == 1


def test_clean_days_are_counted(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", 20.0, account=acct)
    s = db.get_compliance_stats(days=30)
    assert s["clean_days"] == 1, "a day with no violations is a clean day"


def test_a_violation_makes_a_day_unclean(acct):
    store.add_manual_trade("2026-08-10", "SPY", "put", -300.0, account=acct)
    CliRunner().invoke(cli_mod.cli, ["close", "-d", "2026-08-10"])
    s = db.get_compliance_stats(days=30)
    assert s["clean_days"] == 0


def test_stats_reports_clean_days_not_target_days(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", 20.0, account=acct)
    out = CliRunner().invoke(cli_mod.cli, ["stats"]).output
    assert "Target days" not in out, "there is no daily target to hit"
    assert "Clean days" in out


def test_history_has_no_target_column(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", 20.0, account=acct)
    out = CliRunner().invoke(cli_mod.cli, ["history"]).output
    assert "Target" not in out
    assert "Clean" in out


def test_history_lists_only_days_you_traded(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", 20.0, account=acct)
    with db.get_conn() as conn:
        conn.execute("INSERT INTO sessions (date, total_pnl, trade_count) "
                     "VALUES ('2026-08-11', 0, 0)")
    out = CliRunner().invoke(cli_mod.cli, ["history"]).output
    assert "2026-08-10" in out
    assert "2026-08-11" not in out, "a day with no trades is not a session"
