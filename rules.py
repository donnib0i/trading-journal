"""Rules compliance engine. Checks every session against Dante's system rules."""

from dataclasses import dataclass
from typing import List

# ── Rule constants ────────────────────────────────────────────────────────────

DAILY_TARGET     = 50.0   # stop when you hit this
DAILY_STOP_HARD  = -50.0  # absolute floor
DAILY_STOP_SOFT  = -35.0  # preferred stop zone
WEEKLY_TARGET    = 250.0  # done for the week
MONTHLY_TARGET   = 1000.0
MAX_TRADES_DAY   = 4      # flag if exceeded — not a hard rule but a signal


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

    # ── Was the target hit? ──────────────────────────────────────────────────
    target_hit = False
    target_hit_at_trade = None

    if sequence:
        for i, pnl in enumerate(sequence):
            if pnl >= DAILY_TARGET and not target_hit:
                target_hit = True
                target_hit_at_trade = i + 1
    else:
        # no sequence — infer from final pnl
        target_hit = total_pnl >= DAILY_TARGET

    # ── Did you stop after hitting target? ───────────────────────────────────
    stopped_correctly = False

    if target_hit and target_hit_at_trade is not None:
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
    elif target_hit and not sequence:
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
                            f"Hit -${abs(pnl):.2f} on trade {i+1} (hard stop = -$50). "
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
                f"Ended ${total_pnl:.2f}. Below soft stop zone (-$35). "
                f"Should have stopped earlier."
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
            severity="medium" if trade_count <= 6 else "high",
        ))

    # ── Weekly target already hit? ────────────────────────────────────────────
    if weekly_pnl_before >= WEEKLY_TARGET:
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
