import pytest

from journal import db, rules
from journal.dash import settings


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


def test_defaults_come_from_rules_module(acct):
    assert settings.get("PER_TRADE_CAP", acct) == rules.PER_TRADE_CAP
    assert settings.get("DAILY_STOP_HARD", acct) == rules.DAILY_STOP_HARD
    assert settings.get("MAX_CONSEC_LOSSES", acct) == rules.MAX_CONSEC_LOSSES


def test_daily_target_default_is_none(acct):
    """DAILY_TARGET is deliberately absent — day P&L ranges -854 to +818."""
    assert settings.get("DAILY_TARGET", acct) is None


def test_override_wins_over_default(acct):
    settings.set_value("PER_TRADE_CAP", -75.0, acct)
    assert settings.get("PER_TRADE_CAP", acct) == -75.0


def test_override_is_scoped_to_one_account(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "a")
    db.register_account("222222222", "b")
    db.activate("111111111")
    db.init_db("222222222")
    settings.set_value("PER_TRADE_CAP", -75.0, "111111111")
    assert settings.get("PER_TRADE_CAP", "222222222") == rules.PER_TRADE_CAP


def test_unknown_key_rejected(acct):
    with pytest.raises(KeyError):
        settings.get("NOT_A_RULE", acct)
    with pytest.raises(KeyError):
        settings.set_value("NOT_A_RULE", 1, acct)


@pytest.mark.parametrize("key,bad", [
    ("PER_TRADE_CAP", 50.0),        # a cap must be negative
    ("DAILY_STOP_HARD", 200.0),     # a stop must be negative
    ("MAX_TRADES_DAY", 0),          # must be >= 1
    ("MAX_CONSEC_LOSSES", -1),      # must be >= 1
    ("OPTIONS_BUYING_POWER", -5.0), # must be > 0
    ("PER_TRADE_CAP", float("nan")),
    ("PER_TRADE_CAP", "abc"),
])
def test_bad_values_rejected(acct, key, bad):
    with pytest.raises(ValueError):
        settings.set_value(key, bad, acct)


def test_all_values_covers_every_key(acct):
    vals = settings.all_values(acct)
    assert set(vals) == set(settings.DEFAULTS)


def test_overrides_records_change_date(acct):
    assert settings.overrides(acct) == {}
    settings.set_value("MAX_TRADES_DAY", 6, acct)
    stamped = settings.overrides(acct)
    assert "MAX_TRADES_DAY" in stamped
    assert stamped["MAX_TRADES_DAY"].count("-") == 2  # ISO date


def test_none_clears_an_override(acct):
    settings.set_value("PER_TRADE_CAP", -75.0, acct)
    assert settings.get("PER_TRADE_CAP", acct) == -75.0
    settings.set_value("PER_TRADE_CAP", None, acct)
    assert settings.get("PER_TRADE_CAP", acct) == rules.PER_TRADE_CAP
    assert "PER_TRADE_CAP" not in settings.overrides(acct)


def test_clearing_an_unset_key_is_a_no_op(acct):
    settings.set_value("MAX_TRADES_DAY", None, acct)
    assert settings.get("MAX_TRADES_DAY", acct) == rules.MAX_TRADES_DAY


def test_none_is_still_rejected_for_an_unknown_key(acct):
    with pytest.raises(KeyError):
        settings.set_value("NOT_A_RULE", None, acct)


def test_daily_target_still_reads_none_when_unset(acct):
    assert settings.get("DAILY_TARGET", acct) is None
