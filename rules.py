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
) -> ComplianceResult:
    """
    Evaluate a completed session against system rules.

    running_pnl_sequence: e.g. [30, 55, 40, 10] means after trade 1 you were up $30,
    after trade 2 up $55 (target hit), then you kept going and gave some back.
    If not provided, we can only do end-of-session checks.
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
