# Risk Rules — account #…2157 (`longterm`)

Calibrated **2026-08-05** against 41 sessions / 210 decisions, reconciled to the
broker within $7. Encoded in `rules.py`, covered by `test_rules_v2.py`.

Every rule below was simulated over the full per-decision history. Rules that
did not pay were **demoted, not kept for tidiness.**

---

## The card

### Hard rules — these two

| | |
|---|---|
| **Per-trade cap** | **−$50** — no single decision loses more |
| **Daily stop** | **−$200** — circuit breaker, not a daily target |

```
all 41 sessions:   $3,269  →  $5,020   (+$1,751, +54%)
```

### Sizing

| | |
|---|---|
| Risk per trade | $40–50 (6–8% of BP) |
| Contract size | $100–160, stop at 40–50% of premium |
| Concurrent | 2–4 positions |

### Guardrails — judgment, not law

| | |
|---|---|
| Max decisions | 8 (advisory) |
| Two reds | step away 10 min — do **not** hard-stop the day |

### Goals

| | |
|---|---|
| Daily target | **none, by design** |
| Weekly | $375 — but the median week is only $70 |
| Monthly | $2,000 (7% on the account) |

---

## What the simulation actually said

```
actual (no rules)                    $3,269
per-trade cap -$75 only              $4,066    +797
max 8 decisions only                 $4,084    +815
cap + max 8                          $4,486  +1,217
  + daily stop -$100                 $4,339  +1,070    -147
  + two-reds hard stop               $4,181    +912    -305
cap -$50 + daily stop -$200          $5,020  +1,751   ← adopted
```

Adding the daily stop at −$100 and the two-reds rule each made things **worse**.
They bind on days that recover.

### Why the per-trade cap is the real rule

It is the only parameter that improves **monotonically**:

```
-$40  +1,803      -$50  +1,601      -$60  +1,420
-$75  +1,217      -$100 +1,052      -$150   +879
```

Clear mechanism: losers run too long. −$50 on a $125 contract *is* the 40% stop,
so the cap and the contract sizing agree with each other.

−$40 tested better but is inside the noise, and tighter stops get whipsawed in
ways the simulation cannot model.

### Why "two reds" was demoted

Tilt is real — 65.5% after a win, 43.0% after a loss, runs test p=0.0009. But
breakeven is **43.7%**. Post-loss trading is *flat*, not negative. Stopping there
avoids almost no loss and forfeits the recovery days.

Real statistical finding ≠ profitable rule.

### Why the decision limit is advisory

Two methods disagree:

- per-decision buckets: `#9+` expectancy **−15.51** (and −18.11 in #…7144)
- whole-day sweep: `max 8 +1,217`, `max 10 +1,437`, `max 12 +1,584`

Conflicting evidence on n=41 is not a hard rule.

### Why the daily stop is wide

```
-$100  +1,070      -$150  +1,046      -$200  +1,266
-$250  +1,233      -$300  +1,217
```

Its job is the **−$854** session — 26% of all available benefit. Next-worst is
−$250. At −$100 it strangles recoverable days.

### On not chasing the maximum

```
consecutive-loss stop:  2 reds +912   3 reds +509   4 reds +1,255
```

3 is worse than both 2 and 4. No mechanism explains that — it is noise, and
picking its peak is overfitting to 41 sessions. Only monotonic, mechanistically
explainable effects were adopted.

**Simulation caveat:** it truncates a loss but keeps every later trade identical.
Real stop-outs change what follows, so these are upper bounds, not forecasts.

---

## Buying power is $639, not $28,541

```
equity          $28,541
market value    $27,902   locked in shares
options BP         $639   ← the real bankroll
margin_limit         $0
```

**Long options cannot be bought on margin** — regulatory, not a Robinhood
setting. They require 100% cash regardless of collateral. The $27.9k in shares
can never back a position.

Size off **buying power**, never equity. At $57 average loss against $639, size
is already ~**0.4 Kelly** — correct-to-rich. **Do not size up.**

---

## No daily target

Day P&L ranges **−$854 to +$818**. A daily dollar goal is noise-chasing and was
the mechanism behind forcing trades.

```
8 five-day blocks:  mean +$328   median +$70   range -$123 to +$1,757
```

Half of all weeks land under $70; a couple carry the month. Normal for a 1.29
payoff ratio. **Do not chase the weekly number on a Thursday.** The month is the
unit.

---

## The edge being protected

```
win rate       55.7%   95% CI 49.0-62.3   n=210
payoff ratio    1.29   avg win $73.03 / avg loss $56.73
breakeven WR   43.7%
EDGE          +12.0pp  P(edge>0) = 98.5%
Sharpe         +4.30
green days     24/41 (59%)
```

The CI's lower bound (49.0%) still clears breakeven — hence P(edge>0) = 98.5%.

**Caveat:** n=210 over 41 sessions. A 4.30 Sharpe will not persist. Re-measure
monthly.

---

## Do not

- **Refund #…7144.** $0.87, structurally broken — the sub-$50 contract cap
  *causes* its 0.81 payoff. Discipline cannot fix a delta problem.
- **Size up on Kelly.** +21.3% is computed on 41 sessions.
- **Trust any stat before reconciling.** Run
  `j -A longterm reconcile <broker figure> --since <date>` first.

---

## Growing buying power

Share-rich, cash-poor. The constraint is BP, not edge.

1. **Covered calls** — generates credit, consumes no BP, collateral already held.
   ONDS 370sh → 3 contracts, SOFI 160sh → 1. The clean path.
2. **Sell shares** — works, but that is the long-term book.
3. **Gold margin** — leverage plus interest on a 41-session sample. Wait for
   100+ more decisions.

---

## Monthly review

```
j -A longterm reconcile <broker figure> --since <month start>
j -A longterm stats --quant
```

Recalibrate if **payoff drops below 1.0** or **P(edge>0) falls under 90%**.
