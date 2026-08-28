"""
Tests for the risk rules calibrated 2026-08-05 against account #…2157.

Each rule here traces to a measured number, so the tests assert the behaviour
the ledger justified — not a preference.
"""

import pytest

from journal.rules import (
    check_session, DAILY_STOP_HARD, DAILY_STOP_SOFT, PER_TRADE_CAP,
    MAX_CONSEC_LOSSES, MAX_TRADES_DAY, DAILY_TARGET,
    group_positions, position_cap_breaches,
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


# ── position-level cap ────────────────────────────────────────────────────────
#
# The trades table stores fills, not positions. Scaling out of one position
# writes one row per fill, so a position that lost $315 reaches the fill-level
# cap as -158/-69/-44/-44 and only the first slice trips it. Every case below
# is taken from real rows in journal-longterm.db.

def _fills(*rows):
    """rows: (symbol, side, pnl) triples, in fill order."""
    return [{"symbol": s, "side": sd, "pnl": p} for s, sd, p in rows]


def test_fills_of_one_symbol_and_side_are_one_position():
    """2026-08-12: four TSLA call fills, one position, -$315."""
    pos = group_positions(_fills(("TSLA", "call", -158.0), ("TSLA", "call", -69.0),
                                 ("TSLA", "call", -44.0), ("TSLA", "call", -44.0)))

    assert len(pos) == 1
    assert pos[0]["pnl"] == -315.0
    assert pos[0]["fill_count"] == 4
    assert pos[0]["fills"] == [0, 1, 2, 3]


def test_exit_time_is_not_part_of_the_grouping_key():
    """2026-08-28 MSFT scaled out at 14:53, 14:54 and 14:55. Keying on the
    minute would split one position into three and reproduce the undercount."""
    rows = _fills(("MSFT", "call", -30.0), ("MSFT", "call", -30.0),
                  ("MSFT", "call", -30.0))
    for r, t in zip(rows, ("14:53", "14:54", "14:55")):
        r["exit_time"] = t

    pos = group_positions(rows)
    assert len(pos) == 1 and pos[0]["pnl"] == -90.0


def test_a_missing_exit_time_still_groups():
    """2026-08-27 SPXW has three fills with an empty exit_time."""
    rows = _fills(("SPXW", "call", -50.0), ("SPXW", "call", -20.0),
                  ("SPXW", "call", -15.0))
    for r in rows:
        r["exit_time"] = None

    pos = group_positions(rows)
    assert len(pos) == 1 and pos[0]["pnl"] == -85.0


def test_different_symbols_are_different_positions():
    pos = group_positions(_fills(("TSLA", "call", -158.0), ("GLD", "call", -75.0)))
    assert [p["symbol"] for p in pos] == ["TSLA", "GLD"]


def test_opposite_sides_of_one_symbol_are_different_positions():
    """A call and a put on the same name are two directional bets, not a
    scale-out of one, so they must not net against each other."""
    pos = group_positions(_fills(("SPY", "call", -60.0), ("SPY", "put", 60.0)))
    assert len(pos) == 2
    assert {p["pnl"] for p in pos} == {-60.0, 60.0}


def test_symbol_and_side_are_normalised_before_grouping():
    """Manual entry and broker sync do not agree on case or padding."""
    pos = group_positions(_fills(("tsla ", "Call", -40.0), ("TSLA", "call", -40.0)))
    assert len(pos) == 1 and pos[0]["symbol"] == "TSLA" and pos[0]["side"] == "call"


def test_positions_keep_first_fill_order():
    pos = group_positions(_fills(("GLD", "call", 5.0), ("TSLA", "call", -10.0),
                                 ("GLD", "call", 5.0)))
    assert [p["symbol"] for p in pos] == ["GLD", "TSLA"]


def test_position_breach_is_reported_with_its_total():
    breaches = position_cap_breaches(
        _fills(("SPCX", "call", -71.0), ("SPCX", "call", -45.0),
               ("SPCX", "call", -39.0), ("SPCX", "call", -33.0),
               ("SPCX", "call", -10.0)))

    assert len(breaches) == 1
    assert breaches[0]["pnl"] == -198.0      # 2026-08-27, verified against the db
    assert breaches[0]["fill_count"] == 5


def test_a_position_exactly_at_the_cap_is_not_a_breach():
    """Same strict comparison the fill-level rule uses: landing on the cap
    obeyed it."""
    assert position_cap_breaches(_fills(("GLD", "call", -25.0),
                                        ("GLD", "call", -25.0))) == []


def test_winning_fills_offset_inside_the_position():
    """Scaling out at a profit is part of the same position's result. Only the
    net matters, because the net is what the account felt."""
    assert position_cap_breaches(_fills(("AAPL", "call", -80.0),
                                        ("AAPL", "call", 60.0))) == []


def test_scale_out_past_the_cap_raises_position_cap():
    """The headline case: four fills, none over -$100, position lost $315."""
    rows = _fills(("TSLA", "call", -158.0), ("TSLA", "call", -69.0),
                  ("TSLA", "call", -44.0), ("TSLA", "call", -44.0))
    d = tuple(r["pnl"] for r in rows)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d), trades=rows)

    assert "POSITION_CAP" in _rules(r)
    assert not r.green
    v = [v for v in r.violations if v.rule == "POSITION_CAP"][0]
    assert v.severity == "high"
    assert "$315.00" in v.description and "4 fills" in v.description


def test_position_cap_fires_where_no_single_fill_breaches():
    """The whole point of the rule: three fills of -$44 each obey the fill cap
    and still lose $132 on one position."""
    rows = _fills(("GLD", "call", -44.0), ("GLD", "call", -44.0),
                  ("GLD", "call", -44.0))
    d = tuple(r["pnl"] for r in rows)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d), trades=rows)

    assert "PER_TRADE_CAP" not in _rules(r), "no single fill broke the fill cap"
    assert "POSITION_CAP" in _rules(r)


def test_a_single_fill_breach_is_not_double_reported():
    """A one-fill position is the same dollars PER_TRADE_CAP already named.
    The two rules partition the breaches rather than overlapping."""
    rows = _fills(("TSLA", "call", -158.0))
    r = check_session(-158.0, 1, running_pnl_sequence=_seq(-158.0), trades=rows)

    assert "PER_TRADE_CAP" in _rules(r)
    assert "POSITION_CAP" not in _rules(r)


def test_multi_fill_breach_may_also_flag_the_oversized_fill():
    """Intentional overlap: 'this fill was too big' and 'the position was too
    big' are different corrections, and the -$158 slice broke both."""
    rows = _fills(("TSLA", "call", -158.0), ("TSLA", "call", -69.0))
    d = tuple(r["pnl"] for r in rows)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d), trades=rows)

    assert {"PER_TRADE_CAP", "POSITION_CAP"} <= _rules(r)


def test_position_cap_is_skipped_when_no_fills_are_supplied():
    """The cumulative sequence cannot say which fills shared a position, so a
    caller that has only the sequence must not get a phantom violation. This
    is what keeps every existing call site behaving exactly as before."""
    d = (-44.0, -44.0, -44.0)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d))

    assert "POSITION_CAP" not in _rules(r)


def test_a_clean_multi_fill_session_stays_green():
    rows = _fills(("MSFT", "call", 4.0), ("MSFT", "call", 42.0),
                  ("AAPL", "call", 13.0), ("AAPL", "call", -20.0))
    d = tuple(r["pnl"] for r in rows)
    r = check_session(sum(d), len(d), running_pnl_sequence=_seq(*d), trades=rows)

    assert "POSITION_CAP" not in _rules(r)
    assert r.green


def test_grouping_reads_sqlite_rows_as_well_as_dicts():
    """`j close` hands db.get_trades() straight through, and sqlite3.Row has
    no .get — the grouper must not assume a dict."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE t (symbol TEXT, side TEXT, pnl REAL)")
    conn.executemany("INSERT INTO t VALUES (?,?,?)",
                     [("TSLA", "call", -158.0), ("TSLA", "call", -69.0)])
    rows = conn.execute("SELECT * FROM t").fetchall()

    pos = group_positions(rows)
    assert len(pos) == 1 and pos[0]["pnl"] == -227.0
