"""Clean days are the metric now, so the streak has to be visible.

A count you cannot see does not change behaviour. The streak is the number of
consecutive most-recent trading days that raised no violations.
"""
import pytest
from click.testing import CliRunner

from journal import cli as cli_mod, db
from journal.dash import store, views


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("999999999", "test", graded=True)
    db.activate("999999999")
    return "999999999"


def clean_day(acct, date_):
    store.add_manual_trade(date_, "SPY", "call", 30.0, account=acct)
    CliRunner().invoke(cli_mod.cli, ["close", "-d", date_])


def dirty_day(acct, date_):
    store.add_manual_trade(date_, "SPY", "put", -300.0, account=acct)
    CliRunner().invoke(cli_mod.cli, ["close", "-d", date_])


def test_streak_counts_consecutive_clean_days(acct):
    clean_day(acct, "2026-08-10")
    clean_day(acct, "2026-08-11")
    clean_day(acct, "2026-08-12")
    assert db.clean_day_streak(account=acct) == 3


def test_streak_breaks_on_a_violation(acct):
    clean_day(acct, "2026-08-10")
    dirty_day(acct, "2026-08-11")
    clean_day(acct, "2026-08-12")
    assert db.clean_day_streak(account=acct) == 1, "only the most recent run counts"


def test_streak_ignores_days_with_no_trades(acct):
    clean_day(acct, "2026-08-10")
    with db.get_conn() as conn:
        conn.execute("INSERT INTO sessions (date, total_pnl, trade_count) "
                     "VALUES ('2026-08-11', 0, 0)")
    assert db.clean_day_streak(account=acct) == 1


def test_streak_is_zero_on_a_fresh_account(acct):
    assert db.clean_day_streak(account=acct) == 0


def test_preflight_shows_the_streak(acct):
    clean_day(acct, "2026-08-10")
    out = CliRunner().invoke(cli_mod.cli, ["preflight"]).output
    assert "clean" in out.lower()


def test_dashboard_preflight_carries_the_streak(acct):
    clean_day(acct, "2026-08-10")
    v = views.preflight(account=acct, day="2026-08-11")
    assert v["clean_streak"] == 1


def test_missing_api_key_is_not_reported_as_an_error(acct, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    out = CliRunner().invoke(cli_mod.cli, ["preflight"]).output
    assert "[ERROR]" not in out
    assert "ANTHROPIC_API_KEY" in out, "still say why the assessment is missing"


def test_streak_is_not_reported_for_an_ungraded_account(tmp_path, monkeypatch):
    """Compliance only runs on the graded (0DTE) account. Everywhere else no
    violation is ever written, so every day would count as clean and the
    streak would read as a perfect record that was never actually scored."""
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("444444444", "longterm", graded=False)
    db.activate("444444444")
    store.add_manual_trade("2026-08-10", "NVDA", "call", 300.0, account="444444444")
    assert db.clean_day_streak(account="444444444") is None


def test_graded_account_still_reports_a_streak(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("555555555", "options", graded=True)
    db.activate("555555555")
    store.add_manual_trade("2026-08-10", "SPY", "call", 30.0, account="555555555")
    CliRunner().invoke(cli_mod.cli, ["close", "-d", "2026-08-10"])
    assert db.clean_day_streak(account="555555555") == 1


def test_dashboard_hides_the_streak_when_it_is_not_scored(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("444444444", "longterm", graded=False)
    db.activate("444444444")
    v = views.preflight(account="444444444", day="2026-08-11")
    assert v["clean_streak"] is None
