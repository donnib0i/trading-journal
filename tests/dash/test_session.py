"""The live state machine. Each test traces to a measured rule, not a preference."""
import pytest

from journal.dash import session, settings


@pytest.fixture
def rv():
    """Default rule values, as calibrated against #…2157."""
    return dict(settings.DEFAULTS)


def T(*pnls):
    return [{"pnl": p} for p in pnls]


def test_empty_day_is_clean(rv):
    s = session.compute([], rv)
    assert s.total_pnl == 0 and s.decision_count == 0 and s.streak == 0
    assert not s.locked and s.advisories == []


def test_total_and_count(rv):
    s = session.compute(T(20, -10, 30), rv)
    assert s.total_pnl == 40
    assert s.decision_count == 3


def test_two_consecutive_losses_advise_but_do_not_lock(rv):
    """Tilt is real (p=0.0009) but post-loss WR 43.0% vs 43.7% breakeven —
    flat, not negative. A hard two-reds stop simulated at -$305."""
    s = session.compute(T(-20, -20), rv)
    assert s.streak == 2
    assert "consec_losses" in s.advisories
    assert s.locked is False


def test_a_win_resets_the_streak(rv):
    s = session.compute(T(-20, -20, 5, -20), rv)
    assert s.streak == 1
    assert "consec_losses" not in s.advisories


def test_scratch_neither_breaks_nor_extends_a_streak(rv):
    """A $0 trade is neither a win nor a loss. Documented, not emergent."""
    s = session.compute(T(-20, 0, -20), rv)
    assert s.streak == 2, "a scratch must not reset the streak"
    assert s.decision_count == 2, "a scratch is not a decision"


def test_hard_lock_at_daily_stop(rv):
    s = session.compute(T(-100, -100), rv)
    assert s.total_pnl == -200
    assert s.locked is True
    assert s.lock_rule == "DAILY_STOP_HARD"


def test_not_locked_just_above_the_stop(rv):
    s = session.compute(T(-199), rv)
    assert s.locked is False


def test_soft_stop_advises_only(rv):
    s = session.compute(T(-130), rv)
    assert s.locked is False
    assert "daily_stop_soft" in s.advisories


def test_per_trade_cap_warns_and_names_the_trade(rv):
    s = session.compute(T(10, -80, 5), rv)
    assert s.locked is False
    assert len(s.cap_warnings) == 1
    assert s.cap_warnings[0]["index"] == 1
    assert s.cap_warnings[0]["pnl"] == -80


def test_loss_exactly_at_the_cap_does_not_warn(rv):
    s = session.compute(T(-50), rv)
    assert s.cap_warnings == []


def test_max_trades_advises_only(rv):
    s = session.compute(T(*([5] * 9)), rv)
    assert s.decision_count == 9
    assert "max_trades" in s.advisories
    assert s.locked is False


def test_override_unlocks_the_day(rv):
    s = session.compute(T(-100, -100), rv, override={"pnl_at_override": -200.0})
    assert s.locked is False


def test_further_stop_beyond_override_relocks(rv):
    """Overriding at -200 buys another DAILY_STOP_HARD of room, not immunity."""
    s = session.compute(T(-100, -100, -200), rv, override={"pnl_at_override": -200.0})
    assert s.total_pnl == -400
    assert s.locked is True
    assert s.lock_rule == "DAILY_STOP_HARD"


def test_override_still_allows_room_before_relock(rv):
    s = session.compute(T(-100, -100, -150), rv, override={"pnl_at_override": -200.0})
    assert s.locked is False


def test_custom_settings_are_honoured(rv):
    rv["DAILY_STOP_HARD"] = -100.0
    rv["PER_TRADE_CAP"] = -25.0
    s = session.compute(T(-100), rv)
    assert s.locked is True
    assert len(s.cap_warnings) == 1


def test_no_daily_target_state_ever(rv):
    """DAILY_TARGET is None by design; nothing may key off it."""
    assert rv["DAILY_TARGET"] is None
    s = session.compute(T(500), rv)
    assert "target_hit" not in s.advisories


# ── position-level cap ────────────────────────────────────────────────────────
#
# `trades` here carry a symbol and side because store.day_trades supplies them.
# Fills of one scale-out are separate rows in the trades table, so the per-fill
# cap only ever sees the largest slice; these tests pin the position view.

def P(*rows):
    """rows: (symbol, side, pnl) triples, in fill order."""
    return [{"symbol": s, "side": sd, "pnl": p} for s, sd, p in rows]


def test_scale_out_past_the_cap_warns_once_for_the_position(rv):
    """2026-08-12: four TSLA fills of -158/-69/-44/-44. One position, -$315."""
    s = session.compute(P(("TSLA", "call", -158.0), ("TSLA", "call", -69.0),
                          ("TSLA", "call", -44.0), ("TSLA", "call", -44.0)), rv)

    assert len(s.position_warnings) == 1, "one position, so one message"
    w = s.position_warnings[0]
    assert w["symbol"] == "TSLA"
    assert w["pnl"] == -315.0
    assert w["fill_count"] == 4
    assert w["fills"] == [0, 1, 2, 3], "the UI needs the rows to mark"


def test_position_warning_fires_where_no_fill_breaches(rv):
    """Three -$44 fills each obey the fill cap and still lose $132."""
    s = session.compute(P(("GLD", "call", -44.0), ("GLD", "call", -44.0),
                          ("GLD", "call", -44.0)), rv)

    assert s.cap_warnings == []
    assert len(s.position_warnings) == 1
    assert s.position_warnings[0]["pnl"] == -132.0


def test_single_fill_breach_is_not_repeated_as_a_position(rv):
    """A one-fill position is exactly the loss cap_warnings already carries.
    The two lists partition the breaches; nothing appears in both."""
    s = session.compute(P(("TSLA", "call", -158.0)), rv)

    assert len(s.cap_warnings) == 1
    assert s.position_warnings == [], "same dollars, do not say it twice"


def test_a_scale_out_with_one_oversized_fill_reports_both(rv):
    """Deliberate overlap: the position was too big AND one fill of it was.
    The note shows the position sentence; the row keeps its fill chip."""
    s = session.compute(P(("TSLA", "call", -158.0), ("TSLA", "call", -30.0)), rv)

    assert [w["index"] for w in s.cap_warnings] == [0], "only fill 1 broke it alone"
    assert len(s.position_warnings) == 1
    assert s.position_warnings[0]["pnl"] == -188.0


def test_position_exactly_at_the_cap_does_not_warn(rv):
    """Mirrors test_loss_exactly_at_the_cap_does_not_warn: landing on the cap
    obeyed it, at either level."""
    s = session.compute(P(("GLD", "call", -25.0), ("GLD", "call", -25.0)), rv)
    assert s.position_warnings == []


def test_winning_fills_offset_inside_a_position(rv):
    """Scaling out at a profit is part of the same position's result."""
    s = session.compute(P(("AAPL", "call", -80.0), ("AAPL", "call", 60.0)), rv)

    assert [w["index"] for w in s.cap_warnings] == [0], "the fill still breached"
    assert s.position_warnings == [], "the position netted -$20"


def test_calls_and_puts_on_one_symbol_are_separate_positions(rv):
    """Opposite directions are two bets, not a scale-out; they must not net."""
    s = session.compute(P(("SPY", "call", -40.0), ("SPY", "put", -40.0)), rv)
    assert s.position_warnings == []


def test_two_breached_positions_get_two_messages(rv):
    s = session.compute(P(("TSLA", "call", -60.0), ("GLD", "call", -60.0),
                          ("TSLA", "call", -60.0), ("GLD", "call", -60.0)), rv)

    assert [w["symbol"] for w in s.position_warnings] == ["TSLA", "GLD"]
    assert all(w["pnl"] == -120.0 for w in s.position_warnings)
    assert s.position_warnings[0]["fills"] == [0, 2], "non-contiguous fills group"


def test_a_clean_day_has_no_position_warnings(rv):
    s = session.compute(P(("MSFT", "call", 4.0), ("MSFT", "call", 42.0)), rv)
    assert s.position_warnings == []


def test_position_cap_follows_the_configured_threshold(rv):
    """Same setting as the fill cap — there is one cap, seen two ways."""
    rv["PER_TRADE_CAP"] = -25.0
    s = session.compute(P(("GLD", "call", -15.0), ("GLD", "call", -15.0)), rv)
    assert len(s.position_warnings) == 1


def test_a_position_breach_does_not_lock_the_day(rv):
    """The cap is a correction, not a gate. Only DAILY_STOP_HARD locks."""
    s = session.compute(P(("TSLA", "call", -60.0), ("TSLA", "call", -60.0)), rv)
    assert s.locked is False
