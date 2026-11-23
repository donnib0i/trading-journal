# Visual Dashboard — design

**Date:** 2026-08-08
**Status:** approved, ready for implementation planning
**Scope:** personal dashboard only. Productizing into a shareable app is a
separate spec cycle, deliberately deferred.

---

## Problem

The journal is a CLI with a verified ledger and a real quant engine behind it,
but nothing you look at while trading. The one visual artifact that exists
(`reports/build_edge_report.py` → `report-full.png`) is a static one-shot HTML
dump built against account the options account — the account Dante no longer trades. Its
headline conclusion ("your win rate is not the problem, 48.4%") is wrong for the
book that matters.

Account #541372157 was verified on 2026-08-08: 291 trades, 43 days, **+$3,464
realized**, 501/501 legs reconciled. It has a statistically significant edge
(56.4% win rate vs 44.3% breakeven, +12.1pp, P(edge>0)=99.1%, payoff 1.26,
Sharpe 4.36). The losses are concentrated: the 5 worst days account for -$1,597,
46% of total realized.

The gap is not analysis. It is that nothing exists at the moment of the decision.

## Goals

1. One local app with three views — preflight, live, review — against any
   registered account.
2. The live view is usable beside Robinhood during a session and is the first
   thing in this system that operates at decision time.
3. Every displayed number traces to `journal.quant` or `journal.db`, and can be
   reproduced by a `j` command.
4. Rules, panels, accounts, and manual trades are all editable from the UI.
5. Structured so productization later is a UI rewrite, not an engine rewrite.

## Non-goals

- Multi-user, auth, hosting, or anyone else's broker connection.
- Network exposure of any kind. Localhost only.
- Replacing the CLI. The dashboard is an additional surface over the same code.
- Order placement or any write to Robinhood. Read-only against the broker,
  forever.

---

## Rule constants — source of truth

`journal/rules.py` was recalibrated 2026-08-05 against #…2157 (41 sessions, 210
decisions, reconciled to within $7). **Those constants are the dashboard's
defaults.** They supersede the numbers in `CLAUDE.md`, which were set in April
for account the options account and are stale for this book.

| Constant | Value | Status |
|---|---|---|
| `OPTIONS_BUYING_POWER` | $639 | The real bankroll. Long options need 100% cash, so the ~$27.9k in shares can never back a position. **All sizing is % of buying power, never equity.** |
| `PER_TRADE_CAP` | -$50 | Hard rule. The only one monotonic under a parameter sweep (-$40 +1,803 / -$50 +1,601 / -$75 +1,217). |
| `DAILY_STOP_HARD` | -$200 | Circuit breaker for the -$854 tail. Tighter (-$100) tested worse — it stops recoverable days. |
| `DAILY_STOP_SOFT` | -$125 | Reassess point. Not a violation. |
| `MAX_TRADES_DAY` | 8 | Advisory. #9+ expectancy is negative (-15.51) but the whole-day sweep favours more. Conflicted, small n. |
| `MAX_CONSEC_LOSSES` | 2 | Advisory. Tilt is real (p=0.0009) but post-loss win rate is 43.0% against 43.7% breakeven — flat, not negative. |
| `DAILY_TARGET` | `None` | Deliberately absent. Day P&L ranges -$854 to +$818; a daily goal is noise-chasing. The month is the unit. |
| `WEEKLY_TARGET` | $375 | Mean week +$328, median +$70. Expect lumpiness. |
| `MONTHLY_TARGET` | $2,000 | ~7% of the account. |

**No constant is frozen.** Every value above is a default, editable per-account
from the Rules tab, with `rules.py` as the fallback when unset. This includes
`PER_TRADE_CAP` — confirmed 2026-08-08 that -$50 matches current sizing
($100–160 premium, cut at 40–50%), but it must be changeable without a code
edit as the account and contract size grow.

**Decision:** the live view does **not** hard-lock on consecutive losses. The
full-history simulation ranked a two-reds stop at **-$305** because it forfeits
recovery days. Hard locks fire only on rules the data supports: `PER_TRADE_CAP`
and `DAILY_STOP_HARD`. Consecutive losses produce an advisory amber state and a
step-away timer.

Because `DAILY_TARGET` is `None`, the live view shows no daily target line by
default. Week-to-date against `WEEKLY_TARGET` and month-to-date against
`MONTHLY_TARGET` take its place.

---

## Architecture

```
journal/
  dash/
    __init__.py
    server.py      # HTTP server, routes, JSON API, CSRF
    views.py       # builds view-model dicts (no HTML, no HTTP)
    session.py     # live-session state machine: streak, caps, lockout, overrides
    settings.py    # per-account settings read/write with rules.py fallback
    static/
      dash.css     # design tokens lifted from build_edge_report.py
      dash.js      # live view interactivity
      *.html       # templates
```

New CLI command: `j dash [-A account] [--port 8765] [--no-open]`. Starts the
server, opens the browser (unless `--no-open`), runs until Ctrl-C.

**Layering.** `views.py` is the only module that knows what a screen needs; it
calls `db`, `quant`, `patterns`, and `settings`, and returns plain dicts.
`server.py` maps URLs to those dicts and renders. `session.py` owns live rules
and knows nothing about HTTP or templates. This split is what makes
productization cheap: `views.py` output becomes API response shapes verbatim.

**Stack:** Python stdlib `http.server`, no framework, no npm, no build step.
Front end is plain HTML/CSS/JS. Rationale: inherits the zero-dependency
character of the existing tool, nothing to install or maintain, and the live
view needs roughly 60 lines of JavaScript. If this proves limiting, swapping in
Flask is a change contained to `server.py`.

**Visual language:** reuse the tokens already defined in
`reports/build_edge_report.py` and `build_risk_card.py` — the green/red,
mono-numeral, light/dark system. Extract them into `dash.css` as the shared
source, and have the report builders import from there so the two cannot drift.

### Pre-existing defect to fix

`db.py` uses process-global active-account state: `activate()` mutates module
state and `get_conn()` reads it. A server handling requests for two accounts
will race on this and produce silently wrong numbers.

Fix as part of this work: add `db.connect(account_number)` returning a
connection without touching global state, and reimplement `activate()` in terms
of it. CLI behavior is unchanged; the dashboard uses the explicit form only.

### Persistence

No new database. Live trades write to the existing `trades` and `sessions`
tables in the active account's DB. New tables, created per account DB by
`init_db()`:

- `lockouts` — `id, date, rule, fired_at, overridden, override_reason, override_at`
- `dash_state` — `date, decision_count, streak, updated_at` (survives refresh)
- `settings` — `key TEXT PRIMARY KEY, value TEXT` (JSON values)
- `dash_layout` — `view TEXT, panel TEXT, visible INTEGER, sort_order INTEGER`

---

## Views

All three share a header: account switcher (defaults to last-used, mirroring
`j -A`), a link to settings, and a reconciliation state line — *reconciled
through `<date>`*, or a warning banner if the account has never been reconciled.

### Preflight (`/`)

- Today's risk budget derived from `OPTIONS_BUYING_POWER`, not equity:
  `RISK_PER_TRADE` $40–50, `CONTRACT_SIZE` $100–160, `MAX_CONCURRENT` 4.
- Week-to-date against `WEEKLY_TARGET`, month-to-date against `MONTHLY_TARGET`,
  with days remaining.
- Active patterns from `patterns.get_preflight_warnings()`.
- **Override history** — how many times the lockout was overridden in the last
  30 days and what those sessions averaged. The highest-value panel on the page,
  and it only exists because overrides are logged.

### Live (`/live`)

- Running day P&L against `DAILY_STOP_SOFT` and `DAILY_STOP_HARD` markers. No
  daily target line (see rule constants).
- **Decision counter**, colored by measured expectancy: 1–2 green, 3 amber,
  4–8 neutral, 9+ red.
- **Streak indicator.** At `MAX_CONSEC_LOSSES` the page goes amber with a
  step-away timer. Advisory — it does not gate.
- **Quick entry:** symbol, side, P&L, submit. Writes a real trade row.
- **Hard lockout** fires on `DAILY_STOP_HARD` only. Red state, a textarea, and
  an "override anyway" button. Override and reason are written to `lockouts`.
- **Per-trade cap warning** when an entered loss exceeds `PER_TRADE_CAP`, naming
  the rule and the measured cost of breaking it.

### Review (`/review`)

- The existing edge report content, live and account-aware: verdict tiles, P&L
  calendar, tilt bars, stop simulation, by-decision-number, by-symbol.
- **Session strip** for the selected day: every trade in order, so a chain like
  2026-08-06's five consecutive SPY losers reads as a chain rather than a total.
- Post-sync accuracy line: how far the day's manual live tracking was from the
  broker-verified result.

---

## Settings and editing

`/settings`, reachable from every view header, four tabs:

**Rules** — every constant in the table above, per-account, so #…2157 and #7144
can carry different rules. Values fall back to `rules.py` when unset. Changes
take effect immediately and are stamped with a date, so a later review can say
"this rule changed on 2026-08-12" rather than silently rewriting history.

**Panels** — visibility and order per view, stored in `dash_layout`. Defaults
ship with everything visible.

**Accounts** — nickname, graded flag, active account, hide from switcher. Shares
the registry code used by `j accounts` so the two cannot drift.

**Data** — per-account reconciliation status, last-synced timestamps, and a
"sync now" button.

**Trade editing is inline, not in settings.** Clicking a trade row on Live or
Review opens it in place: P&L, symbol, side, delete.

- **Synced trades are read-only.** They carry a Robinhood order id and are the
  verified record; editing them would break the 501/501 reconciliation that
  makes this ledger trustworthy. Attempting it returns 409 with *"this came from
  Robinhood — re-sync to correct it."*
- **Manual trades are freely editable** until the day's sync replaces them.

---

## Data flow

**Trade during the session:** quick-entry form → `POST /api/trade` →
`session.py` records it and recomputes streak and decision count → writes to
`trades` and `sessions` → returns new live state → page re-renders. No polling;
the response is the update. Advisory or lockout state rides along in that same
response.

**Override:** `POST /api/override` with the typed reason → row in `lockouts` →
unlocked for the rest of the day. The next preflight reads that table.

**At the close:** `POST /api/sync` runs the existing verified sync for the
active account, replacing the day's manual rows with broker-verified ones and
showing the reconciliation line (legs matched, expired, still open). Manual
numbers are approximations; after sync the day is exact.

### Failure modes

| Failure | Behavior |
|---|---|
| Robinhood session expired | Sync returns the real `rh_auth.RHLoginError` status and body. Live view unaffected — it never depended on the broker. |
| Sync fails partway | Nothing is replaced. The dashboard surfaces the existing sync confirmation rather than auto-accepting. |
| Browser refresh mid-session | State rebuilt from `trades` + `dash_state`, never browser memory. Lockout survives refresh — otherwise refreshing becomes the override. |
| Two tabs open | Server is the single source of state; both read the same session row. Last write wins, correct for one user. |
| Account never reconciled | Banner on every view. Numbers still display, labeled untrusted. |
| Port in use | `j dash` picks the next free port and reports it. |

Underlying rule: **the server computes, the browser displays.** No P&L, streak,
expectancy, or rule evaluation happens in JavaScript. The front end formats
server-supplied values and runs presentation-only behavior (the step-away
countdown, showing and hiding panels, opening an inline edit row).

---

## Security

The machine holds the ledger and a live brokerage session. Defaults matter.

- **Bind `127.0.0.1` only, never `0.0.0.0`.** Unreachable from the LAN. Phone
  access, if ever wanted, is a deliberate change with auth attached.
- **Robinhood credentials never enter the browser.** Login stays in the terminal
  (`j login`) where MFA already works. The dashboard drives the existing session
  in `~/.tokens/robinhood.pickle`; it cannot initiate a login and has no
  password field.
- **Token permissions enforced on startup** — `~/.tokens/` to `0700`, the pickle
  to `0600`. `j dash` checks, fixes, and refuses to start if it cannot.
- **CSRF protection on every mutating route.** A localhost server is reachable
  by JavaScript on any page the user has open. Every state-changing request
  requires a per-session token issued in the page and validated server-side, and
  rejects requests whose `Origin` is not our own. Without this, an arbitrary
  website could write trades or clear a lockout.
- **No CORS headers.** Same-origin only.
- **Parameterized SQL everywhere.** Input validation on every field: P&L a
  bounded float, symbol `^[A-Z.]{1,8}$`, side an enum, dates ISO and parseable.
  Reject rather than coerce.
- **No secrets in logs or responses.** Sync errors surface Robinhood's status
  and message; request logs record method, path, status — never tokens, never
  full account numbers.
- **No telemetry, no external requests, no CDN.** CSS and JS load from disk.
  Nothing about the P&L leaves the machine.

Explicitly not covered: anyone with the unlocked Mac has the journal. Full-disk
encryption is the control there, not this app.

---

## Testing

pytest, matching the style of `test_rules_v2.py` — each test traces to a
measured behavior, not a preference.

**`session.py`** (heaviest coverage; pure functions over a trade list, no HTTP,
no DB):
- Consecutive losses reach `MAX_CONSEC_LOSSES` → advisory amber, **not** locked.
- A win between two losses resets the streak.
- A scratch trade ($0) neither breaks nor extends a streak. Tested explicitly so
  the rule is documented rather than emergent.
- Day P&L crossing `DAILY_STOP_HARD` → locked.
- A single loss worse than `PER_TRADE_CAP` → cap warning, day not locked.
- Decision count crossing `MAX_TRADES_DAY` → red counter, advisory only.
- Override unlocks for the day; a subsequent `DAILY_STOP_HARD` breach re-locks.
- Lockout state survives rebuild from DB rows (the refresh path).

**`views.py`** — against seeded `tmp_path` account DBs (never the real ledger),
each view returns the expected shape and numbers.

**`db.connect(account)`** — two connections to two accounts do not
cross-contaminate. This is the pre-empted bug.

**Security regressions** (they fail silently, so they get tests):
- Server binds `127.0.0.1`; connection to the LAN address is refused.
- POST without CSRF token → 403.
- POST with foreign `Origin` → 403.
- Validators reject `"'; DROP TABLE"`, `NaN`, `1e30`, empty string.
- Editing a synced trade → 409 with the re-sync message.

**Not unit-tested:** CSS and layout; the sync's Robinhood calls (covered by
`test_per_account_sync.py` and inherently network-bound).

**Manual verification before done:** start `j dash`, enter two losing trades,
confirm advisory amber fires and the day is *not* locked, drive day P&L past
-$200, confirm the hard lock, override with a reason, confirm it lands in
`lockouts` and appears on the next preflight.

---

## Deferred to a later spec

Productization: multi-user auth, hosted deployment, other users' broker
connections, billing. The engine (`quant`, `rules`, verified sync,
reconciliation) is stack-agnostic and carries over unchanged; only the UI would
be rebuilt. The right time is after a month of personal use has shown which
views actually get opened.
