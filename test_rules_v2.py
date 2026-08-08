"""
Tests for the risk rules calibrated 2026-08-05 against account #…2157.

Each rule here traces to a measured number, so the tests assert the behaviour
the ledger justified — not a preference.
"""

import pytest

from journal.rules import (
    check_session, DAILY_STOP_HARD, DAILY_STOP_SOFT, PER_TRADE_CAP,
    MAX_CONSEC_LOSSES, MAX_TRADES_DAY, DAILY_TARGET,
)


def _seq(*deltas):
    """Cumulative sequence from per-decision P&L."""
    out, run = [], 0.0
    for d in deltas:
        run = round(run + d, 2)
        out.append(run)
    return out


def _rules(result):
    return {v.rule for v in result.violations}


# ── no daily target by design ─────────────────────────────────────────────────

def test_no_daily_target_configured():
    assert DAILY_TARGET is None


def test_a_big_green_day_is_not_a_violation():
    """Under the old $50 target this tripped STOP_AT_TARGET. It shouldn't now."""
    d = (60.0, 45.0, 80.0, 35.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "STOP_AT_TARGET" not in _rules(r)
    assert r.green


# ── per-decision cap ──────────────────────────────────────────────────────────

def test_single_loss_over_the_cap_is_flagged():
    d = (20.0, -90.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "PER_TRADE_CAP" in _rules(r)
    assert not r.green


def test_loss_inside_the_cap_is_clean():
    d = (20.0, -45.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "PER_TRADE_CAP" not in _rules(r)


# ── two consecutive reds ──────────────────────────────────────────────────────

def test_two_reds_is_advisory_not_disqualifying():
    """Tilt is real but post-loss expectancy is flat, so this must not fail a day."""
    d = (-30.0, -25.0, 40.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "TWO_REDS" in _rules(r)
    assert [v.severity for v in r.violations if v.rule == "TWO_REDS"] == ["low"]
    assert r.green            # advisory guardrails do not redden a session


def test_stopping_on_the_second_red_is_clean():
    d = (-30.0, -25.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "TWO_REDS" not in _rules(r)


def test_a_win_between_losses_resets_the_streak():
    d = (-30.0, 20.0, -25.0, 15.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "TWO_REDS" not in _rules(r)


# ── daily stop, recalibrated ──────────────────────────────────────────────────

def test_daily_stop_is_a_wide_circuit_breaker():
    """-$100 tested worse than -$200: it stops days that recover."""
    assert DAILY_STOP_HARD == -200.0
    assert PER_TRADE_CAP == -50.0


def test_trading_past_the_daily_stop_is_critical():
    d = (-50.0, -50.0, -50.0, -50.0, -30.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "HARD_STOP" in _rules(r)
    assert r.hard_stop_triggered
    assert not r.hard_stop_honored


def test_stopping_at_the_daily_floor_is_honored():
    d = (-50.0, -50.0, -50.0, -50.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert r.hard_stop_triggered
    assert r.hard_stop_honored


# ── decision count ────────────────────────────────────────────────────────────

def test_eight_decisions_is_allowed():
    d = tuple([10.0] * 8)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert MAX_TRADES_DAY == 8
    assert "OVERTRADE" not in _rules(r)


def test_ninth_decision_is_advisory():
    d = tuple([10.0] * 9)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "OVERTRADE" in _rules(r)
    assert [v.severity for v in r.violations if v.rule == "OVERTRADE"] == ["low"]
    assert r.green            # conflicted evidence must not fail a green day


# ── a session that follows every rule ─────────────────────────────────────────

def test_a_compliant_session_is_green():
    d = (45.0, -35.0, 70.0, 30.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert r.violations == []
    assert r.green
