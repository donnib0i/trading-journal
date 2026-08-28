"""Rules compliance engine. Checks every session against Dante's system rules."""

from dataclasses import dataclass
from typing import List

# ── Rule constants ────────────────────────────────────────────────────────────

# Calibrated 2026-08-05 against account #…2157 (41 sessions, 210 decisions,
# reconciled to the broker within $7). Every number below is what the ledger
# says, not a preference:
#   payoff 1.29, win rate 55.7%, edge +12.0pp, P(edge>0)=98.5%
#   options buying power is $639 — long options need 100% cash, so the $27.9k
#   in shares can never back a position. All sizing is % of BP, not equity.

OPTIONS_BUYING_POWER = 639.0   # the real bankroll; equity is irrelevant here

DAILY_TARGET     = None   # deliberately none — the month is the unit, not the day.
                          # Day P&L ranges -$854 to +$818; a daily goal is noise-chasing.
# Full-history simulation (41 sessions, per-decision) ranked the rules:
#   per-trade cap alone        +797
#   max-8 alone                +815
#   cap + max 8              +1,217   <- best combination
#   + daily stop -$100       +1,070   (-147: binds on days that recover)
#   + two-reds stop            +912   (-305: forfeits recovery days)
# Only the per-trade cap is monotonic under a parameter sweep, so it is the
# only one treated as a hard edge rule. The rest are guardrails.
DAILY_STOP_HARD  = -200.0 # circuit breaker for the -$854 tail, not a daily target.
                          # Tighter (-$100) tested WORSE: it stops recoverable days.
DAILY_STOP_SOFT  = -125.0 # reassess here; not a violation on its own
PER_TRADE_CAP    = -50.0  # the one rule the data really supports. Monotonic:
                          # -$40 +1,803 / -$50 +1,601 / -$75 +1,217. On a $125
                          # contract this IS the 40% stop, so it is self-consistent.
MAX_CONSEC_LOSSES = 2     # ADVISORY. Tilt is real (p=0.0009) but post-loss win rate
                          # is 43.0% against a 43.7% breakeven — i.e. flat, not
                          # negative. Step away; do not hard-stop the day.
WEEKLY_TARGET    = 375.0  # mean week +$328; median is only +$70, so expect lumpiness
MONTHLY_TARGET   = 2000.0 # 7% on the account — reachable, unlike the old $2k on $650
MAX_TRADES_DAY   = 8      # ADVISORY. #9+ expectancy is negative by decision-bucket
                          # (-15.51), but the whole-day sweep favours more. Conflicted, small n.

RISK_PER_TRADE   = (40.0, 50.0)    # 6-8% of buying power
CONTRACT_SIZE    = (100.0, 160.0)  # stop at 40-50% of premium
MAX_CONCURRENT   = 4               # what $639 of BP actually holds


# ── Positions vs fills ────────────────────────────────────────────────────────
# The trades table stores individual option *fills*. Scaling out of a single
# position writes one row per fill, so a position that lost $315 reaches the
# per-trade cap as four separate losses of -158/-69/-44/-44 and only the first
# one trips it. The cap therefore under-reports real risk by 2x or more: across
# August 2026, 11 positions breached the $50 cap for -$1,348, and capping at the
# position level turns that month from -$305 into +$493.
#
# Grouping key: session + symbol + side, and deliberately nothing else.
# exit_time looks like the obvious third key but breaks on real rows:
#   * 2026-08-27 SPXW has three fills with an empty exit_time, so they would
#     each become their own "position" (or share a bogus NULL bucket).
#   * 2026-08-28 MSFT scales out across 14:53/14:54/14:55 — one position, three
#     distinct timestamps — and keying on the minute re-splits it.
# Symbol+side inside one session over-groups only if he genuinely opens the same
# symbol and direction twice in a day and wants them judged apart. That is the
# rarer case, and merging two same-symbol losers into one over-cap position is
# the conservative error: it warns, it never hides risk.

def _field(row, key):
    """Read a column from either a dict or a sqlite3.Row.

    Callers hand us both: the dashboard builds plain dicts, while `j close`
    passes db.get_trades() rows straight through, and sqlite3.Row has no .get.
    """
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def group_positions(trades):
    """Collapse a session's fills into positions, in order of first fill.

    trades: list of dicts with 'symbol', 'side' and 'pnl' (the shape
    dash.store.day_trades and ingest both already produce).

    Returns a list of dicts: symbol, side, pnl (the position total),
    fill_count, and fills (the indexes into `trades` that make it up) so a
    caller can mark the exact rows it came from.
    """
    order = []
    groups = {}
    for i, t in enumerate(trades or []):
        # Normalise so "TSLA"/"tsla " and "Call"/"call" are one position; a
        # missing symbol still groups rather than raising.
        symbol = str(_field(t, "symbol") or "").strip().upper()
        side = str(_field(t, "side") or "").strip().lower()
        key = (symbol, side)
        if key not in groups:
            groups[key] = {"symbol": symbol, "side": side, "pnl": 0.0,
                           "fill_count": 0, "fills": []}
            order.append(key)
        g = groups[key]
        g["pnl"] += float(_field(t, "pnl") or 0.0)
        g["fill_count"] += 1
        g["fills"].append(i)
    positions = [groups[k] for k in order]
    for p in positions:
        p["pnl"] = round(p["pnl"], 2)   # float noise must not create a breach
    return positions


def position_cap_breaches(trades, cap=PER_TRADE_CAP):
    """Positions whose *total* is past the per-trade cap.

    Same strict comparison the fill-level rule uses: a loss landing exactly on
    the cap obeyed it.
    """
    return [p for p in group_positions(trades) if p["pnl"] < cap]


@dataclass
class Violation:
    rule: str
    description: str
    severity: str  # low | medium | high | critical


@dataclass
class ComplianceResult:
    target_hit: bool
    stopped_correctly: bool
    hard_stop_triggered: bool
    hard_stop_honored: bool
    violations: List[Violation]
    green: bool  # True if zero critical/high violations


def check_session(
    total_pnl: float,
    trade_count: int,
    running_pnl_sequence: list = None,  # ordered list of cumulative PnL after each trade
    weekly_pnl_before: float = 0.0,
    monthly_pnl_before: float = 0.0,
    trades: list = None,   # the raw fills, for position-level checks
) -> ComplianceResult:
    """
    Evaluate a completed session against system rules.

    running_pnl_sequence: e.g. [30, 55, 40, 10] means after trade 1 you were up $30,
    after trade 2 up $55 (target hit), then you kept going and gave some back.
    If not provided, we can only do end-of-session checks.

    trades: optional list of the session's fills ({'symbol','side','pnl'}).
    The cumulative sequence alone cannot tell which fills belong to the same
    position, so POSITION_CAP is only checked when the fills are supplied.
    Callers that have them (ingest, `j regrade`) should pass them.
    """
    violations: List[Violation] = []
    sequence = running_pnl_sequence or []

    # Per-decision P&L, recovered from the cumulative sequence. The per-trade
    # cap and the consecutive-loss rule both operate at this level.
    deltas = []
    if sequence:
        prev = 0.0
        for cum in sequence:
            deltas.append(round(cum - prev, 2))
            prev = cum

    # ── Was the target hit? ──────────────────────────────────────────────────
    target_hit = False
    target_hit_at_trade = None

    if DAILY_TARGET is None:
        # No daily target by design. Skip every target/giveback check below.
        pass
    elif sequence:
        for i, pnl in enumerate(sequence):
            if pnl >= DAILY_TARGET and not target_hit:
                target_hit = True
                target_hit_at_trade = i + 1
    elif DAILY_TARGET is not None:
        # no sequence — infer from final pnl
        target_hit = total_pnl >= DAILY_TARGET

    # ── Did you stop after hitting target? ───────────────────────────────────
    stopped_correctly = False

    if DAILY_TARGET is not None and target_hit and target_hit_at_trade is not None:
        trades_after_target = trade_count - target_hit_at_trade
        if trades_after_target == 0:
            stopped_correctly = True
        elif trades_after_target > 0:
            # kept trading after target — biggest rule violation
            pnl_at_target = sequence[target_hit_at_trade - 1]
            pnl_given_back = pnl_at_target - total_pnl
            if pnl_given_back > 0:
                violations.append(Violation(
                    rule="STOP_AT_TARGET",
                    description=(
                        f"Hit +${pnl_at_target:.2f} on trade {target_hit_at_trade}, "
                        f"kept going for {trades_after_target} more trade(s), "
                        f"gave back ${pnl_given_back:.2f}. "
                        f"Final: ${total_pnl:.2f}."
                    ),
                    severity="critical" if pnl_given_back > 20 else "high",
                ))
            elif trades_after_target > 0:
                # traded after target but ended higher
                violations.append(Violation(
                    rule="STOP_AT_TARGET",
                    description=(
                        f"Hit target on trade {target_hit_at_trade}, "
                        f"took {trades_after_target} more trade(s). "
                        f"Got lucky this time — still a rule break."
                    ),
                    severity="medium",
                ))
    elif DAILY_TARGET is not None and target_hit and not sequence:
        # ended above target, no sequence — assume stopped correctly if total > target
        stopped_correctly = total_pnl >= DAILY_TARGET and total_pnl < DAILY_TARGET + 30
        if total_pnl >= DAILY_TARGET and trade_count > 3:
            violations.append(Violation(
                rule="STOP_AT_TARGET",
                description=(
                    f"Ended +${total_pnl:.2f} with {trade_count} trades. "
                    f"High trade count after target suggests overtrading."
                ),
                severity="medium",
            ))

    if target_hit and not any(v.rule == "STOP_AT_TARGET" for v in violations):
        stopped_correctly = True

    # ── Hard stop ─────────────────────────────────────────────────────────────
    hard_stop_triggered = False
    hard_stop_honored = False

    if sequence:
        for i, pnl in enumerate(sequence):
            if pnl <= DAILY_STOP_HARD:
                hard_stop_triggered = True
                trades_after_stop = trade_count - (i + 1)
                if trades_after_stop == 0:
                    hard_stop_honored = True
                else:
                    violations.append(Violation(
                        rule="HARD_STOP",
                        description=(
                            f"Hit -${abs(pnl):.2f} on trade {i+1} "
                            f"(hard stop = ${DAILY_STOP_HARD:.0f}). "
                            f"Took {trades_after_stop} more trade(s) after the floor. "
                            f"Final: ${total_pnl:.2f}."
                        ),
                        severity="critical",
                    ))
                break
    else:
        if total_pnl <= DAILY_STOP_HARD:
            hard_stop_triggered = True
            # can't tell if honored without sequence — assume triggered + ended at stop
            hard_stop_honored = abs(total_pnl - DAILY_STOP_HARD) < 15

    # ── Soft stop warning ─────────────────────────────────────────────────────
    if total_pnl <= DAILY_STOP_SOFT and total_pnl > DAILY_STOP_HARD:
        violations.append(Violation(
            rule="SOFT_STOP",
            description=(
                f"Ended ${total_pnl:.2f}. Past the soft stop "
                f"(${DAILY_STOP_SOFT:.0f}). Reassess before the next entry."
            ),
            severity="medium",
        ))

    # ── Overtrade detection ───────────────────────────────────────────────────
    if trade_count > MAX_TRADES_DAY:
        violations.append(Violation(
            rule="OVERTRADE",
            description=(
                f"{trade_count} trades today. "
                f"Above {MAX_TRADES_DAY}-trade threshold. "
                f"More trades = more exposure to impulse decisions."
            ),
            severity="low",  # advisory — the whole-day sweep does not support a hard cap
        ))

    # ── Weekly target already hit? ────────────────────────────────────────────
    if WEEKLY_TARGET and weekly_pnl_before >= WEEKLY_TARGET:
        if total_pnl < 0:
            violations.append(Violation(
                rule="WEEKLY_TARGET_HIT",
                description=(
                    f"Weekly target of ${WEEKLY_TARGET:.0f} was already hit before this session "
                    f"(weekly P&L was +${weekly_pnl_before:.2f}). "
                    f"Trading anyway and losing ${abs(total_pnl):.2f} is a rule break."
                ),
                severity="high",
            ))

    # ── Per-decision cap ──────────────────────────────────────────────────────
    # The single highest-value rule in the ledger: capping every loser at -$75
    # turns +$3,269 into +$4,653.
    for i, d in enumerate(deltas):
        if d < PER_TRADE_CAP:
            violations.append(Violation(
                rule="PER_TRADE_CAP",
                description=(
                    f"Decision {i+1} lost ${abs(d):.2f} — over the ${abs(PER_TRADE_CAP):.0f} "
                    f"per-trade cap. Capping every loser here is worth +42% on your "
                    f"realised history."
                ),
                severity="high",
            ))

    # ── Per-position cap ──────────────────────────────────────────────────────
    # Same threshold, applied to the whole position instead of one fill of it.
    # Only multi-fill positions are reported here: a one-fill position is the
    # same dollars the PER_TRADE_CAP loop above already named, and emitting
    # both would double-count a single loss in the violation list and in
    # anything that counts violations. So the two rules partition the breaches
    # rather than overlapping — PER_TRADE_CAP owns single fills, POSITION_CAP
    # owns scale-outs. Note a multi-fill breach can still also raise
    # PER_TRADE_CAP for the one oversized fill inside it; that is intended, it
    # is the difference between "this fill was too big" and "the position was".
    for p in position_cap_breaches(trades or [], PER_TRADE_CAP):
        if p["fill_count"] < 2:
            continue
        violations.append(Violation(
            rule="POSITION_CAP",
            description=(
                f"{p['symbol']} {p['side']} lost ${abs(p['pnl']):.2f} across "
                f"{p['fill_count']} fills — over the ${abs(PER_TRADE_CAP):.0f} "
                f"per-trade cap. Scaling out does not make it four small losses; "
                f"it is one position and the cap applies to the position."
            ),
            severity="high",
        ))

    # ── Two consecutive losers ────────────────────────────────────────────────
    # Outcomes are not independent (runs test z=-3.31, p=0.0009). One loss
    # predicts the next, so the second red is the signal to stop.
    streak = 0
    for i, d in enumerate(deltas):
        streak = streak + 1 if d < 0 else 0
        if streak >= MAX_CONSEC_LOSSES:
            after = len(deltas) - (i + 1)
            if after > 0:
                violations.append(Violation(
                    rule="TWO_REDS",
                    description=(
                        f"{MAX_CONSEC_LOSSES} straight losers by decision {i+1}, then took "
                        f"{after} more. Post-loss win rate is 43.0% vs a 43.7% breakeven "
                        f"— flat, not negative. Step away 10 minutes; this is a "
                        f"tilt guardrail, not a hard stop."
                    ),
                    severity="low",
                ))
            break

    # ── Green check ───────────────────────────────────────────────────────────
    high_violations = [v for v in violations if v.severity in ("high", "critical")]
    green = len(high_violations) == 0

    return ComplianceResult(
        target_hit=target_hit,
        stopped_correctly=stopped_correctly,
        hard_stop_triggered=hard_stop_triggered,
        hard_stop_honored=hard_stop_honored,
        violations=violations,
        green=green,
    )


def check_weekly(weekly_pnl: float, sessions_this_week: int) -> List[Violation]:
    """Standalone weekly check — run at start of each session."""
    violations = []
    if weekly_pnl >= WEEKLY_TARGET:
        violations.append(Violation(
            rule="WEEKLY_DONE",
            description=(
                f"Weekly target already hit: +${weekly_pnl:.2f} / ${WEEKLY_TARGET:.0f}. "
                f"You do NOT need to trade today."
            ),
            severity="high",
        ))
    return violations


def summarize_violations(violations: List[Violation]) -> str:
    if not violations:
        return "Clean session. No violations."
    lines = []
    for v in violations:
        icon = {"critical": "🚨", "high": "⚠️", "medium": "⚡", "low": "·"}.get(v.severity, "·")
        lines.append(f"{icon} [{v.rule}] {v.description}")
    return "\n".join(lines)
