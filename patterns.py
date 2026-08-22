"""
Behavioral pattern detector.

Scans session history and surfaces repeating behavioral patterns
BEFORE they bite again. Called at session end + pre-session preflight.
"""

from datetime import date, datetime, timedelta
from typing import List, Dict, Tuple
import json

from . import db

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _weekday(s: str) -> int:
    """0=Mon … 6=Sun"""
    return _parse_date(s).weekday()


# ── Individual pattern detectors ─────────────────────────────────────────────

def detect_weekday_overtrade(sessions: list, min_occurrences: int = 2) -> List[dict]:
    """Flags if you consistently overtrade on a specific day of the week."""
    results = []
    by_day: Dict[int, list] = {i: [] for i in range(5)}  # Mon-Fri only

    for s in sessions:
        wd = _weekday(s["date"])
        if wd <= 4:
            by_day[wd].append(s)

    for wd, day_sessions in by_day.items():
        if len(day_sessions) < min_occurrences:
            continue
        bad = [s for s in day_sessions if s["trade_count"] > 3 or s["total_pnl"] < -20]
        if len(bad) >= min_occurrences:
            avg_pnl = sum(s["total_pnl"] for s in bad) / len(bad)
            dates = [s["date"] for s in bad]
            results.append({
                "key": f"weekday_overtrade_{WEEKDAY_NAMES[wd].lower()}",
                "description": (
                    f"{WEEKDAY_NAMES[wd]} problem: {len(bad)} of last {len(day_sessions)} "
                    f"{WEEKDAY_NAMES[wd]}s had bad sessions (avg ${avg_pnl:.2f}, "
                    f"high trade count or big loss). Watch {WEEKDAY_NAMES[wd]}s."
                ),
                "dates": dates,
                "severity": "high" if len(bad) >= 3 else "medium",
            })
    return results


def detect_target_then_giveback(sessions: list, min_occurrences: int = 2) -> List[dict]:
    """Flags the March 2026 pattern: big win day followed by giving it all back."""
    results = []
    bad_sequences = []

    sorted_sessions = sorted(sessions, key=lambda s: s["date"])
    for i in range(1, len(sorted_sessions)):
        prev = sorted_sessions[i - 1]
        curr = sorted_sessions[i]

        # consecutive days?
        prev_date = _parse_date(prev["date"])
        curr_date = _parse_date(curr["date"])
        if (curr_date - prev_date).days > 4:  # allow weekends
            continue

        # big win followed by a loss
        if prev["total_pnl"] >= 100 and curr["total_pnl"] < -20:
            bad_sequences.append((prev["date"], curr["date"], prev["total_pnl"], curr["total_pnl"]))

    if len(bad_sequences) >= min_occurrences:
        total_given_back = sum(abs(b[3]) for b in bad_sequences)
        results.append({
            "key": "big_win_giveback",
            "description": (
                f"Pattern ({len(bad_sequences)}x): Big win day → loss the next day. "
                f"Total given back across these: ${total_given_back:.2f}. "
                f"Day after a big win you trade looser."
            ),
            "dates": [b[0] for b in bad_sequences] + [b[1] for b in bad_sequences],
            "severity": "critical",
        })
    return results


def detect_gave_back_a_winning_day(sessions: list, min_occurrences: int = 2,
                                   account=None) -> List[dict]:
    """Ran a day up, then handed it back.

    Replaces detect_target_hit_then_overtrade, which keyed off
    sessions.target_hit — written from DAILY_TARGET, None since the
    recalibration, so the flag is always 0 and that detector could never fire.
    A detector that cannot fire is worse than no detector: it looks like
    coverage.

    No target is needed to measure this. Walk the day's trades, take the peak
    running P&L, and compare it to the close. The thresholds come from the
    per-trade cap — a give-back smaller than one capped loss is noise, not a
    behaviour.
    """
    from .rules import PER_TRADE_CAP
    floor = abs(PER_TRADE_CAP)

    results = []
    bad = []
    worst = 0.0
    for s in sessions:
        peak = 0.0
        running = 0.0
        for t in db.get_trades(s["id"], account=account):
            running = round(running + t["pnl"], 2)
            peak = max(peak, running)
        if peak < floor:
            continue                      # never meaningfully up
        given = round(peak - running, 2)
        if given >= floor:
            bad.append(s["date"])
            worst = max(worst, given)

    if len(bad) >= min_occurrences:
        results.append({
            "key": "gave_back_winning_day",
            "description": (
                f"{len(bad)} sessions where you were up and gave it back — "
                f"worst was ${worst:.2f} handed back from the day's peak. "
                f"There is no daily target to stop at, so the question is not "
                f"'why didn't you quit while up' — it is why the losers after "
                f"the peak were allowed to run."
            ),
            "dates": bad,
            "severity": "critical",
        })
    return results


def detect_consecutive_losses(sessions: list) -> List[dict]:
    """3+ losing days in a row."""
    results = []
    sorted_sessions = sorted(sessions, key=lambda s: s["date"])
    streak = []

    for s in sorted_sessions:
        if s["total_pnl"] < 0:
            streak.append(s["date"])
        else:
            if len(streak) >= 3:
                results.append({
                    "key": f"loss_streak_{streak[0]}",
                    "description": (
                        f"{len(streak)}-day loss streak ending {streak[-1]}. "
                        f"When in a drawdown, size down or sit out."
                    ),
                    "dates": streak.copy(),
                    "severity": "high",
                })
            streak = []

    if len(streak) >= 3:
        results.append({
            "key": f"loss_streak_current",
            "description": (
                f"Active {len(streak)}-day loss streak. "
                f"Stop. Reassess. Do not add to the hole."
            ),
            "dates": streak.copy(),
            "severity": "critical",
        })
    return results


def detect_revenge_trading(sessions: list, min_occurrences: int = 2) -> List[dict]:
    """Session where you hit soft/hard stop, then trade count spikes — revenge pattern."""
    results = []
    revenge_days = []

    for s in sessions:
        # down early AND high trade count
        if s["total_pnl"] <= -20 and s["trade_count"] >= 4:
            revenge_days.append(s["date"])

    if len(revenge_days) >= min_occurrences:
        results.append({
            "key": "revenge_trading",
            "description": (
                f"{len(revenge_days)} sessions: down $20+ AND 4+ trades. "
                f"Classic revenge pattern — trying to fight back instead of stopping."
            ),
            "dates": revenge_days,
            "severity": "high",
        })
    return results


def detect_monday_fresh_start_fails(sessions: list, min_occurrences: int = 2) -> List[dict]:
    """Mondays are supposed to be clean. Check if Mondays are bad."""
    mondays = [s for s in sessions if _weekday(s["date"]) == 0]
    bad_mondays = [s["date"] for s in mondays if s["total_pnl"] < -20]

    if len(bad_mondays) >= min_occurrences:
        return [{
            "key": "monday_bad_start",
            "description": (
                f"{len(bad_mondays)} of last {len(mondays)} Mondays went bad. "
                f"Week is starting in the hole repeatedly. Smaller size Mondays."
            ),
            "dates": bad_mondays,
            "severity": "medium",
        }]
    return []


def detect_time_of_day_pattern(sessions: list, trades_list: list) -> List[dict]:
    """If you have trade time data, flag if late-session trades are consistently bad."""
    # Group trades by session and look at late trades
    late_trade_losses = []
    session_map = {s["id"]: s for s in sessions}

    for trade in trades_list:
        trade = dict(trade) if not isinstance(trade, dict) else trade
        if not trade.get("exit_time"):
            continue
        try:
            hour = int(trade["exit_time"].split(":")[0])
            minute = int(trade["exit_time"].split(":")[1]) if ":" in trade["exit_time"] else 0
            # Market closes 1pm PT / 4pm ET. "Late" = after 12:30pm PT
            if hour >= 12 and minute >= 30 and trade["pnl"] < -10:
                late_trade_losses.append(trade)
        except (ValueError, IndexError):
            continue

    if len(late_trade_losses) >= 3:
        return [{
            "key": "late_session_losses",
            "description": (
                f"{len(late_trade_losses)} losing trades after 12:30pm PT. "
                f"You're probably chasing at the close. Best trades are first 90 min."
            ),
            "dates": [],
            "severity": "medium",
        }]
    return []


# ── Main scan ─────────────────────────────────────────────────────────────────

def run_pattern_scan(today: str = None, account=None) -> List[dict]:
    """
    Run all pattern detectors on the last 60 days of sessions.
    Persists found patterns to DB. Returns list of active patterns.
    """
    today = today or date.today().isoformat()
    sessions = db.get_sessions(limit=60, account=account,
                               traded_only=True)

    if not sessions:
        return []

    all_detected = []
    all_detected += detect_weekday_overtrade(sessions)
    all_detected += detect_target_then_giveback(sessions)
    all_detected += detect_gave_back_a_winning_day(sessions, account=account)
    all_detected += detect_consecutive_losses(sessions)
    all_detected += detect_revenge_trading(sessions)
    all_detected += detect_monday_fresh_start_fails(sessions)

    # get all trades for time-of-day analysis (last 30 sessions)
    all_trades = []
    for s in sessions[:30]:
        all_trades.extend(db.get_trades(s["id"], account=account))
    all_detected += detect_time_of_day_pattern(sessions, all_trades)

    # persist to DB
    for p in all_detected:
        # use most recent date from the pattern's date list
        last_date = sorted(p["dates"])[-1] if p["dates"] else today
        db.upsert_pattern(
            key=p["key"],
            description=p["description"],
            day=last_date,
            account=account,
        )

    return all_detected


def get_preflight_warnings(today: str = None, account=None) -> Tuple[List[dict], List[str]]:
    """
    Called before session starts.
    Returns (active_patterns, warning_messages).
    """
    today = today or date.today().isoformat()
    today_date = _parse_date(today)
    weekday = today_date.weekday()

    # run fresh scan
    run_pattern_scan(today, account=account)

    patterns = db.get_active_patterns(account=account)
    warnings = []

    # filter to patterns relevant to today
    for p in patterns:
        desc = p["description"]
        key = p["pattern_key"]

        # always surface critical + high
        # check if today's weekday is implicated
        today_name = WEEKDAY_NAMES[weekday].lower()
        if today_name in key or p["occurrences"] >= 2:
            warnings.append(f"[{p['occurrences']}x] {desc}")

    return patterns, warnings
