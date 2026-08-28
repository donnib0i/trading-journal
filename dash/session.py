"""Live-session state machine.

Pure functions over a trade list. No database, no HTTP, no formatting — so the
rules can be tested exhaustively and reasoned about in one screen.

The rules encoded here are the ones the ledger supports. Notably absent: a hard
stop on consecutive losses. Full-history simulation ranked a two-reds stop at
-$305 because it forfeits recovery days; post-loss win rate is 43.0% against a
43.7% breakeven, i.e. flat rather than negative. Tilt gets an advisory.
"""
from dataclasses import dataclass, field
from typing import List, Optional

from ..rules import position_cap_breaches


@dataclass
class LiveState:
    total_pnl: float = 0.0
    decision_count: int = 0
    streak: int = 0
    locked: bool = False
    lock_rule: Optional[str] = None
    advisories: List[str] = field(default_factory=list)
    # Per-fill cap breaches. Unchanged meaning: one entry per row of the trades
    # table that on its own lost more than the cap.
    cap_warnings: List[dict] = field(default_factory=list)
    # Per-position cap breaches — a scale-out whose *total* went past the cap.
    # Only multi-fill positions land here; see the partition note below.
    position_warnings: List[dict] = field(default_factory=list)


def compute(trades, rules_values, override=None):
    """Fold a day's trades into the live state.

    trades: chronological list of dicts with a 'pnl' key.
    rules_values: resolved settings dict (see dash.settings.all_values).
    override: None, or {'pnl_at_override': float} from the lockouts table.
    """
    cap = rules_values["PER_TRADE_CAP"]
    hard = rules_values["DAILY_STOP_HARD"]
    soft = rules_values["DAILY_STOP_SOFT"]
    max_streak = rules_values["MAX_CONSEC_LOSSES"]
    max_trades = rules_values["MAX_TRADES_DAY"]

    state = LiveState()
    for i, t in enumerate(trades):
        pnl = float(t.get("pnl") or 0.0)
        state.total_pnl += pnl
        if pnl == 0:
            continue                      # a scratch is neither a win nor a loss
        state.decision_count += 1
        if pnl < 0:
            state.streak += 1
            if pnl < cap:
                state.cap_warnings.append({"index": i, "pnl": pnl})
        else:
            state.streak = 0
    state.total_pnl = round(state.total_pnl, 2)

    # Position view of the same cap. He routinely scales out of one position
    # across several fills, and each fill is its own row, so the per-fill rule
    # only ever sees the largest slice — on 2026-08-12 that was -$158 of a
    # position that actually lost $315.
    #
    # A one-fill position is exactly the loss cap_warnings already carries, so
    # reporting it twice would say the same dollars in two voices. The two
    # lists therefore partition the breaches: cap_warnings owns single fills,
    # position_warnings owns scale-outs. A scale-out that also contains one
    # oversized fill still appears in both, and that is deliberate — the UI
    # shows the position message and keeps the row chip, because "this fill was
    # too big" and "the position was too big" are different corrections.
    for p in position_cap_breaches(trades, cap):
        if p["fill_count"] < 2:
            continue
        state.position_warnings.append(p)

    # Hard lock. An override buys one more DAILY_STOP_HARD of room from the
    # level at which it was granted — not immunity for the rest of the day.
    threshold = hard
    if override is not None:
        threshold = override["pnl_at_override"] + hard
    if state.total_pnl <= threshold:
        state.locked = True
        state.lock_rule = "DAILY_STOP_HARD"

    # Advisories never gate.
    if state.streak >= max_streak:
        state.advisories.append("consec_losses")
    if state.decision_count > max_trades:
        state.advisories.append("max_trades")
    if not state.locked and state.total_pnl <= soft:
        state.advisories.append("daily_stop_soft")

    return state
