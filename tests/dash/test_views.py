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


def test_live_flags_a_scale_out_past_the_cap(acct):
    """End to end through the store: three GLD fills, each inside the fill cap,
    one position $107 down — the 2026-08-28 case from the real ledger."""
    for pnl in (-75.0, -23.0, -9.0):
        store.add_manual_trade("2026-08-13", "GLD", "call", pnl, account=acct)
    v = views.live(account=acct, day="2026-08-13")

    assert len(v["state"].position_warnings) == 1
    w = v["state"].position_warnings[0]
    assert w["symbol"] == "GLD" and w["pnl"] == -107.0 and w["fill_count"] == 3


def test_position_warnings_index_into_the_rendered_trade_rows(acct):
    """The UI marks rows by index, so the fill indexes must line up with the
    trades list the same view returns — not with some other ordering."""
    store.add_manual_trade("2026-08-14", "AAPL", "call", 13.0, account=acct)
    for pnl in (-60.0, -60.0):
        store.add_manual_trade("2026-08-14", "TSLA", "call", pnl, account=acct)
    v = views.live(account=acct, day="2026-08-14")

    fills = v["state"].position_warnings[0]["fills"]
    assert fills == [1, 2]
    assert all(v["trades"][i]["symbol"] == "TSLA" for i in fills)


def test_review_session_strip_is_ordered(acct):
    v = views.review(account=acct, day="2026-08-10")
    assert [t["symbol"] for t in v["session_strip"]] == ["QQQ", "SPY"]


def test_review_honours_an_explicit_day(acct):
    store.add_manual_trade("2026-08-06", "GLD", "call", 20.0, account=acct)
    store.add_manual_trade("2026-08-06", "SPY", "call", -27.0, account=acct)
    v = views.review(account=acct, day="2026-08-06")
    assert v["day"] == "2026-08-06"
    assert [t["symbol"] for t in v["session_strip"]][:2] == ["GLD", "SPY"]


def test_calendar_is_a_month_grid(acct):
    v = views.calendar(account=acct, month="2026-08")
    assert v["month"] == "2026-08"
    assert v["label"] == "August 2026"
    assert v["prev"] == "2026-07" and v["next"] == "2026-09"
    assert all(len(week) == 7 for week in v["weeks"]), "weeks are Mon–Sun rows"
    assert v["weeks"][0][0]["weekday"] == 0, "weeks start on Monday"


def test_calendar_cells_carry_the_days_pnl(acct):
    v = views.calendar(account=acct, month="2026-08")
    cells = {c["date"]: c for week in v["weeks"] for c in week if c["in_month"]}
    assert cells["2026-08-10"]["pnl"] == -57.0
    assert cells["2026-08-10"]["trades"] == 2
    assert cells["2026-08-11"]["pnl"] is None, "a day with no session is blank, not 0"


def test_calendar_pads_with_out_of_month_cells(acct):
    """The grid stays rectangular; padding days are marked, never clickable."""
    v = views.calendar(account=acct, month="2026-08")
    pad = [c for week in v["weeks"] for c in week if not c["in_month"]]
    assert pad, "August 2026 starts on a Saturday — there is padding"
    assert all(c["pnl"] is None for c in pad)


def test_calendar_ignores_sessions_with_no_trades(acct):
    """A sync can leave a session row with zero trades. That is a day you did
    not trade — it must not colour the grid or count toward the month."""
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO sessions (date, total_pnl, trade_count) "
                     "VALUES ('2026-08-14', 0, 0)")
    v = views.calendar(account=acct, month="2026-08")
    cell = next(c for week in v["weeks"] for c in week if c["date"] == "2026-08-14")
    assert cell["pnl"] is None
    assert v["totals"]["days"] == 1, "the empty session is not a traded day"
    assert v["totals"]["best"] != 0


def test_calendar_totals_summarise_the_month(acct):
    v = views.calendar(account=acct, month="2026-08")
    assert v["totals"]["pnl"] == -57.0
    assert v["totals"]["days"] == 1
    assert v["totals"]["red"] == 1 and v["totals"]["green"] == 0


def test_calendar_carries_the_whole_history_not_just_this_month(acct):
    store.add_manual_trade("2026-06-02", "SPY", "call", 120.0, account=acct)
    store.add_manual_trade("2026-07-09", "SPY", "put", -40.0, account=acct)
    v = views.calendar(account=acct, month="2026-08")
    months = {m["month"]: m for m in v["history"]}
    assert set(months) == {"2026-06", "2026-07", "2026-08"}
    assert [m["month"] for m in v["history"]] == sorted(months), "oldest first"
    assert months["2026-06"]["pnl"] == 120.0
    assert months["2026-06"]["label"] == "Jun 2026"
    assert months["2026-08"]["is_current"] is True


def test_alltime_totals_span_every_month(acct):
    store.add_manual_trade("2026-06-02", "SPY", "call", 120.0, account=acct)
    v = views.calendar(account=acct, month="2026-08")
    a = v["alltime"]
    assert a["pnl"] == round(120.0 - 57.0, 2)
    assert a["days"] == 2
    assert a["green"] == 1 and a["red"] == 1
    assert a["best_day"] == {"date": "2026-06-02", "pnl": 120.0}
    assert a["worst_day"] == {"date": "2026-08-10", "pnl": -57.0}
    assert a["best_month"]["month"] == "2026-06"
    assert a["first"] == "2026-06-02" and a["last"] == "2026-08-10"


def test_alltime_is_empty_not_broken_on_a_fresh_account(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "fresh")
    v = views.calendar(account="111111111", month="2026-08")
    assert v["history"] == []
    assert v["alltime"]["pnl"] == 0 and v["alltime"]["days"] == 0
    assert v["alltime"]["best_day"] is None
    assert v["alltime"]["best_month"] is None


def test_calendar_defaults_to_the_month_of_today(acct):
    v = views.calendar(account=acct)
    from datetime import date
    assert v["month"] == date.today().strftime("%Y-%m")


def test_calendar_rejects_a_bad_month(acct):
    with pytest.raises(ValueError):
        views.calendar(account=acct, month="2026-13")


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
