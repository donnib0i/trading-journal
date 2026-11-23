# Per-Account, Verified Robinhood Sync — Design

**Date:** 2026-07-24
**Status:** Approved (design), pending implementation plan

## Problem

The journal syncs option trades via `rh.get_all_option_orders()` with **no account
filter**. Dante's single Robinhood login holds three accounts — options trading
(the options account, individual cash), long-term investing (separate individual account),
and a Roth IRA. The unfiltered call **merges option orders from all three into one
pile**, so option trades made in the long-term account get folded into the daily
P&L used to grade the options-account rules ($100 target / -$75 stop). Numbers are
wrong and compliance grading is polluted.

Recently most option activity has been in the long-term account, making the
contamination worse.

## Decisions (locked with user)

1. **Account model:** *One account at a time.* The journal holds exactly one
   account's data. Picking a different account **wipes and rebuilds** from that
   account's real history. No side-by-side storage.
2. **Verification:** *Dry-run preview + confirm.* Sync fetches the chosen account's
   option trades and prints a full per-trade table. **Nothing is written until the
   user confirms** it matches the Robinhood app.
3. **Grading:** *Options account only.* Only the designated options account is graded
   against the 0DTE compliance rules (target/stop/violations/patterns). Long-term and
   Roth are stored as pure P&L records — trades, totals, history — with **no violations
   and no pattern scan**.

## Architecture

Everything is scoped to a single "active account" tracked in a new `meta` table.
Because fetches pass `account_number=...` to Robinhood, cross-account mixing is
impossible at the source. Switching accounts is a wipe-and-reimport.

### Components

**`db.py` — storage & accessors (new)**
- New table `meta(key TEXT PRIMARY KEY, value TEXT)`. Created via
  `CREATE TABLE IF NOT EXISTS` in `init_db()` (safe migration, no data change).
- Keys stored in `meta`:
  - `active_account` → account_number currently loaded in the journal.
  - `account_nicknames` → JSON map `{account_number: nickname}`.
  - `graded_account` → account_number that receives 0DTE compliance grading.
- New helpers:
  - `get_meta(key, default=None)` / `set_meta(key, value)`
  - `get_active_account()` / `set_active_account(number)`
  - `get_account_nicknames()` / `set_account_nickname(number, nickname)`
  - `get_graded_account()` / `set_graded_account(number)`
  - `wipe_all_trade_data()` — deletes all rows from `trades`, `violations`,
    `sessions`, `patterns` (patterns are derived and must not carry across accounts).
    Does **not** touch `meta`.

**`ingest.py` — Robinhood I/O (changed)**
- `list_accounts()` → logs in via `_rh_login()`, calls
  `rh.load_account_profile(dataType='results')`, returns a list of dicts:
  `{account_number, type, option_order_count, nickname_or_None, masked}`.
  `option_order_count` comes from `len(get_all_option_orders(account_number=n))`
  so the user can tell accounts apart by activity. `masked` = last 4 digits.
- `_build_trade_map(orders, cutoff_date=None)` — extend each emitted trade dict with
  `"qty"` (contracts matched) so the preview table can show contract counts. No logic
  change to matching.
- `sync_account_history(account_number)` → logs in, `orders =
  get_all_option_orders(account_number=account_number)`, builds trade_map, returns
  `{"account_number", "trade_map", "dates", "flat": [trades in date order], "total_pnl",
  "trade_count", "day_count"}`. **Read-only — no DB write.** This backs the preview.
- `write_trade_map(account_number, trade_map, graded)` → the write half. Wipes prior
  data if the account is switching (caller decides), then for each date calls
  `ingest_manual_session(..., grade=graded)`.
- `ingest_manual_session(..., grade=True)` — new `grade` param. When `grade=False`:
  skip `check_session`; write session with target/stop/hard-stop flags all 0 and
  zero violations. `total_pnl`/`trade_count` still computed and stored.
- `ingest_all_history()` / `sync_all_history()` — repointed to take an
  `account_number` (no more merged all-account import).

**`cli.py` — commands (changed)**
- `sync` rewritten:
  - `j sync` → account picker (from `list_accounts()`) → on first selection of an
    account, prompt for nickname and ask "Apply 0DTE compliance rules to this
    account? [y/N]" (sets `graded_account`) → preview table → confirm → write.
  - `j sync --account <nickname|number>` → resolves against nicknames / number
    suffix, skips picker.
  - `j sync -y/--yes` → skip the final write confirmation (still shows table).
  - **Switch guard:** if chosen account ≠ `active_account`, print
    `Replace current journal (<nick>, N sessions) with <nick>? [y/N]`, then
    `wipe_all_trade_data()` and set new `active_account` before writing.
  - `-d/--date DATE` retained: single-day sync of the **active** account only
    (top-up today). Errors if no active account set → tells user to run `j sync`.
- `login` — its `--import-history` / confirm path now routes through the account
  picker + preview + confirm flow instead of the merged import.
- `sync-all` — repointed to full-history import of the **active** account (with
  confirm). No longer merges accounts.
- `stats`, `history`, and session prints — add a header line:
  `Journal: <nickname> (#…NNNN)` from `active_account` + nicknames, so the active
  account is always visible.
- New `accounts` command: `j accounts` lists accounts (number, type, nickname,
  active marker, graded marker); `j accounts --rename <acct> <name>` updates a
  nickname; `j accounts --set-graded <acct>` designates the graded account.

### Preview table format

```
ACCOUNT: Long-term investing (#…7844)   [graded: no]
DATE        SYM   TYPE  QTY   P&L      ORDER
2026-07-21  NVDA  call   2   +142.00   a3f9e1
2026-07-22  AMD   put    1    -58.00   b7c2d0
...
TOTAL: +$412.00   (14 trades, 9 days)

Write to journal? [y/N]
```

## Data flow

1. `j sync [--account X]` → resolve account (picker or flag) → `list_accounts()` for
   labels.
2. `sync_account_history(number)` → read-only fetch scoped to that account → preview
   table.
3. User confirms. If switching accounts → switch guard → `wipe_all_trade_data()` +
   `set_active_account(number)`.
4. `write_trade_map(number, trade_map, graded=(number==graded_account))` → per-date
   `ingest_manual_session(grade=graded)`.
5. Reports read the active account for their header.

## Error handling

- Not logged in / MFA / no creds → existing `_rh_login()` error dicts, surfaced as-is.
- `--account X` doesn't match any known account → list valid options, exit non-zero.
- No accounts returned from Robinhood → clear error, no wipe.
- User answers `N` at preview → abort, **zero DB changes**, active account untouched.
- Wipe is guarded behind an explicit switch confirmation; same-account re-sync
  re-wipes only that account's data (which is the whole DB) after confirm.

## Testing

- `_build_trade_map` emits `qty` on matched trades and expired buys.
- `ingest_manual_session(grade=False)` writes session with no violations and
  zeroed compliance flags; `grade=True` preserves current behavior.
- Account resolution: nickname (case-insensitive), number suffix, and unknown input.
- Switch guard triggers wipe only when account changes and only after confirm.
- Preview `N` leaves DB and `active_account` unchanged.
- `sync_account_history` passes `account_number` through to
  `get_all_option_orders` (mock robin_stocks; assert the kwarg).
- Reports render the account header from `meta`.

## Follow-on (Phase 2 — separate spec)

Once per-account sync is correct, add a **visualized P&L calendar**: a month-grid
view coloring each day by P&L (green/red intensity), surfacing streaks, best/worst
days, weekday patterns, and compliance at a glance — scoped to the active account.
This depends on this spec landing first (clean, account-correct data is the input)
and gets its own brainstorm → spec → plan cycle. Captured here so it is not lost;
**not implemented as part of this work.**

## Out of scope (YAGNI)

- Side-by-side multi-account storage / cross-account reports.
- Equity (stock) trade ingestion — options only, as today.
- Automatic account-type → nickname inference (two individual accounts can't be told
  apart by type; user names them once).
