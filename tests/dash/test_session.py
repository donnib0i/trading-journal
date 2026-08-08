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
