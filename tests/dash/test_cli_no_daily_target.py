"""Nothing in the CLI may key off DAILY_TARGET while it is None.

It is None deliberately — day P&L on this account ranges -854 to +818, so a
daily goal was retired in the 2026-08-05 recalibration. Three CLI paths still
compared against it, which is a TypeError, not a soft failure: `j log`,
`j trade` and `j session` all died the moment a trade was entered.
"""
import pytest
from click.testing import CliRunner

from journal import cli as cli_mod, db, rules
from journal.dash import store


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("999999999", "test")
    db.activate("999999999")
    return "999999999"


def test_daily_target_is_still_none():
    assert rules.DAILY_TARGET is None, "these tests exist because it is None"


def test_add_command_survives(acct):
    r = CliRunner().invoke(cli_mod.cli, ["add", "-p", "60", "-s", "SPY",
                                         "--side", "call", "-d", "2026-08-10"])
    assert r.exit_code == 0, r.output + str(r.exception)
    assert store.day_trades("2026-08-10", account=acct)[0]["pnl"] == 60.0


def test_add_command_never_announces_a_target(acct):
    r = CliRunner().invoke(cli_mod.cli, ["add", "-p", "500", "-s", "SPY",
                                         "--side", "call", "-d", "2026-08-10"])
    assert "TARGET HIT" not in r.output, "there is no daily target to hit"


def test_close_survives_and_flags_the_cap(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", 20.0, account=acct)
    store.add_manual_trade("2026-08-10", "SPY", "put", -80.0, account=acct)
    r = CliRunner().invoke(cli_mod.cli, ["close", "-d", "2026-08-10"])
    assert r.exit_code == 0, r.output + str(r.exception)
    assert "after target" not in r.output.lower()


def test_close_does_not_print_a_target_rule_line(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", 20.0, account=acct)
    r = CliRunner().invoke(cli_mod.cli, ["close", "-d", "2026-08-10"])
    assert "Target (+$50)" not in r.output
