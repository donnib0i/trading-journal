import pytest

from journal import db, rules
from journal.dash import store, views


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    store.add_manual_trade("2026-08-10", "QQQ", "put", 23.0, account="999999999")
    store.add_manual_trade("2026-08-10", "SPY", "call", -80.0, account="999999999")
    return "999999999"


def test_preflight_shape(acct):
    v = views.preflight(account=acct, day="2026-08-10")
    for key in ("account", "day", "risk_budget", "week", "month",
                "patterns", "overrides", "reconciled_through"):
        assert key in v, f"preflight missing {key}"


def test_risk_budget_derives_from_buying_power_not_equity(acct):
    v = views.preflight(account=acct, day="2026-08-10")
    assert v["risk_budget"]["buying_power"] == rules.OPTIONS_BUYING_POWER
    assert v["risk_budget"]["max_concurrent"] == rules.MAX_CONCURRENT


def test_preflight_has_no_daily_target(acct):
    """DAILY_TARGET is None by design — no daily goal may appear."""
    v = views.preflight(account=acct, day="2026-08-10")
    assert "daily_target" not in v
    assert v["week"]["target"] == rules.WEEKLY_TARGET


def test_live_shape_and_numbers(acct):
    v = views.live(account=acct, day="2026-08-10")
    assert v["state"].total_pnl == -57.0
    assert len(v["trades"]) == 2
    assert v["markers"]["hard"] == rules.DAILY_STOP_HARD
    assert v["markers"]["soft"] == rules.DAILY_STOP_SOFT


def test_live_flags_the_cap_breach(acct):
    v = views.live(account=acct, day="2026-08-10")
    assert len(v["state"].cap_warnings) == 1


def test_review_session_strip_is_ordered(acct):
    v = views.review(account=acct, day="2026-08-10")
    assert [t["symbol"] for t in v["session_strip"]] == ["QQQ", "SPY"]


def test_review_honours_an_explicit_day(acct):
    store.add_manual_trade("2026-08-06", "GLD", "call", 20.0, account=acct)
    store.add_manual_trade("2026-08-06", "SPY", "call", -27.0, account=acct)
    v = views.review(account=acct, day="2026-08-06")
    assert v["day"] == "2026-08-06"
    assert [t["symbol"] for t in v["session_strip"]][:2] == ["GLD", "SPY"]


def test_header_lists_registered_accounts(acct):
    h = views.header(account=acct)
    assert any(a["number"] == acct for a in h["accounts"])
    assert h["nickname"] == "test"


def test_unreconciled_account_is_flagged(acct):
    h = views.header(account=acct)
    assert h["reconciled_through"] is None


def test_views_never_touch_the_real_ledger(acct, tmp_path):
    """Every read must be account-scoped, not process-global."""
    views.preflight(account=acct, day="2026-08-10")
    assert str(tmp_path) in str(db.db_path_for(acct))


def test_quant_is_account_scoped_without_touching_the_global(acct):
    """review() must not mutate db.DB_PATH — Task 1's whole point."""
    from journal import quant
    before = db.DB_PATH
    report = quant.full_report(acct)
    assert db.DB_PATH == before
    assert report["baseline"]["n"] == 2


def test_report_publishes_the_symbol_threshold(acct):
    """`symbols` is empty until a symbol has enough graded decisions. The UI
    has to say so, which means it needs the threshold, not a magic 25."""
    from journal import quant
    report = quant.full_report(acct)
    assert report["symbols"] == []
    assert report["symbols_min_n"] == quant.SYMBOL_MIN_N


def test_review_uses_the_named_account(acct):
    v = views.review(account=acct, day="2026-08-10")
    assert v["report"]["baseline"]["n"] == 2


@pytest.mark.parametrize("day,expected", [
    ("2026-08-03", 4),   # Monday
    ("2026-08-06", 1),   # Thursday
    ("2026-08-07", 0),   # Friday
    ("2026-08-08", 0),   # Saturday — no trading days left, never negative
    ("2026-08-09", 0),   # Sunday
])
def test_days_left_never_goes_negative(acct, day, expected):
    v = views.preflight(account=acct, day=day)
    assert v["week"]["days_left"] == expected
