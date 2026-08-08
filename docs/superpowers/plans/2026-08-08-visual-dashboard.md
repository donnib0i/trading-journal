# Visual Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `j dash` — a localhost-only web app with preflight, live, and review views over the existing journal engine, with per-account editable rules, panel layout, and inline trade editing.

**Architecture:** A new `journal/dash/` package. `session.py` holds the live-session state machine as pure functions; `views.py` builds view-model dicts from `db`/`quant`/`patterns`/`settings`; `server.py` maps routes to those dicts and renders templates. The server computes, the browser displays. No new database — new tables are added to each existing per-account SQLite file.

**Tech Stack:** Python 3 stdlib only (`http.server`, `sqlite3`, `json`, `secrets`), `click` for the CLI command (already a dependency), pytest for tests. Plain HTML/CSS/JS on the front end — no npm, no framework, no build step.

**Spec:** `docs/superpowers/specs/2026-08-08-visual-dashboard-design.md`

## Global Constraints

- **Bind `127.0.0.1` only, never `0.0.0.0`.** No LAN exposure under any circumstance.
- **No external network requests from the page.** No CDN, no fonts, no telemetry. CSS and JS load from disk.
- **No new third-party dependencies.** Python stdlib plus `click` (already used).
- **All rule constants are defaults, never frozen.** Every value falls back to `journal/rules.py` and is overridable per-account via the settings table.
- **Sizing is always a percentage of `OPTIONS_BUYING_POWER` ($639), never of account equity.** Long options need 100% cash; the ~$27.9k in shares cannot back a position.
- **The live view does NOT hard-lock on consecutive losses.** Simulation ranked a two-reds stop at -$305. Hard locks fire only on `DAILY_STOP_HARD`. Consecutive losses produce an advisory.
- **`DAILY_TARGET` is `None` and stays `None`.** No daily target line anywhere in the UI.
- **Synced trades are read-only.** A trade is synced if `notes LIKE 'order:%'` or `notes = 'synced from robinhood'`. Editing one returns HTTP 409.
- **Parameterized SQL only.** Never string-format a query.
- **Every mutating route requires a valid CSRF token and a same-origin `Origin` header.**
- **All new tests live in `journal/tests/dash/` and use `tmp_path` databases. No test may touch a real account DB.**

---

## File Structure

| File | Responsibility |
|---|---|
| `journal/db.py` (modify) | Add `db_path_for()` / `connect()` — connections without global state. Add four new tables to `init_db()`. |
| `journal/dash/__init__.py` (create) | Package marker. Empty. |
| `journal/dash/settings.py` (create) | Per-account settings read/write, with `rules.py` fallback. Knows nothing about HTTP. |
| `journal/dash/session.py` (create) | Live-session state machine. Pure functions over a trade list. No DB, no HTTP. |
| `journal/dash/views.py` (create) | Builds view-model dicts for preflight / live / review. Calls db, quant, patterns, settings. Returns plain dicts. |
| `journal/dash/server.py` (create) | HTTP server, routing, CSRF, template rendering, JSON API. |
| `journal/dash/templates/*.html` (create) | Four templates: preflight, live, review, settings. |
| `journal/dash/static/dash.css` (create) | Design tokens extracted from `reports/build_edge_report.py`, plus layout. |
| `journal/dash/static/dash.js` (create) | Quick entry, inline edit, step-away timer, panel toggles. Presentation only. |
| `journal/cli.py` (modify) | Add the `dash` command. |
| `journal/tests/dash/test_*.py` (create) | Tests per module. |

---

## Task 1: Connections without global state, and the new tables

The dashboard serves requests for multiple accounts. `db.py` currently keeps the active account in a module-global `DB_PATH` that `activate()` mutates and `get_conn()` reads. Two accounts in one process will race and produce silently wrong numbers. This task removes that hazard without changing CLI behavior, and adds the four tables the dashboard needs.

**Files:**
- Modify: `journal/db.py` (`activate` at ~line 120, `get_conn` at ~line 140, `init_db` at ~line 155)
- Create: `journal/tests/__init__.py`, `journal/tests/dash/__init__.py`
- Test: `journal/tests/dash/test_db_connect.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `db.db_path_for(account_number: str) -> pathlib.Path`
  - `db.connect(account_number: str | None = None)` — context manager yielding `sqlite3.Connection` with `row_factory = sqlite3.Row`. `None` means "the process-global active DB", preserving current CLI behavior.
  - Tables `settings`, `dash_layout`, `dash_state`, `lockouts` in every account DB.

- [ ] **Step 1: Write the failing test**

Create `journal/tests/__init__.py` and `journal/tests/dash/__init__.py` as empty files, then `journal/tests/dash/test_db_connect.py`:

```python
"""db.connect() must not disturb the process-global active account."""
import sqlite3

import pytest

from journal import db


@pytest.fixture
def two_accounts(tmp_path, monkeypatch):
    """Two registered accounts in an isolated data directory."""
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "alpha")
    db.register_account("222222222", "beta")
    db.activate("111111111")
    return "111111111", "222222222"


def test_connect_does_not_change_active_db(two_accounts):
    alpha, beta = two_accounts
    before = db.DB_PATH
    with db.connect(beta) as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('who', 'beta')")
    assert db.DB_PATH == before, "connect() leaked into the global active account"


def test_connect_writes_to_the_named_account(two_accounts):
    alpha, beta = two_accounts
    with db.connect(beta) as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('who', 'beta')")
    with db.connect(alpha) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key='who'").fetchone()
    assert row is None, "alpha saw beta's write — the two DBs are not isolated"


def test_connect_none_uses_active_db(two_accounts):
    alpha, _ = two_accounts
    with db.connect() as conn:
        conn.execute("INSERT INTO meta (key, value) VALUES ('who', 'active')")
    with db.connect(alpha) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key='who'").fetchone()
    assert row["value"] == "active"


def test_connect_rolls_back_on_error(two_accounts):
    alpha, _ = two_accounts
    with pytest.raises(ValueError):
        with db.connect(alpha) as conn:
            conn.execute("INSERT INTO meta (key, value) VALUES ('k', 'v')")
            raise ValueError("boom")
    with db.connect(alpha) as conn:
        assert conn.execute("SELECT * FROM meta WHERE key='k'").fetchone() is None


@pytest.mark.parametrize("table", ["settings", "dash_layout", "dash_state", "lockouts"])
def test_dashboard_tables_exist(two_accounts, table):
    alpha, _ = two_accounts
    with db.connect(alpha) as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    assert row is not None, f"{table} was not created by init_db()"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_db_connect.py -v`
Expected: FAIL — `AttributeError: module 'journal.db' has no attribute 'connect'`

- [ ] **Step 3: Add `db_path_for` and `connect`**

In `journal/db.py`, replace the existing `activate` and `get_conn` with:

```python
def db_path_for(account_number: str) -> Path:
    """Path to one account's database. Registers the account on first use."""
    reg = load_registry()
    entry = reg.get(account_number)
    if entry is None:
        entry = register_account(account_number, account_number[-4:])
    return _db_dir() / entry["db"]


@contextmanager
def connect(account_number: Optional[str] = None):
    """
    A connection to one account's database.

    account_number=None means the process-global active database, which is what
    the CLI uses. Passing an explicit account never mutates global state — the
    dashboard serves several accounts in one process and must not race.
    """
    path = db_path_for(account_number) if account_number else DB_PATH
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def get_conn():
    """Backwards-compatible alias for the active account's connection."""
    with connect(None) as conn:
        yield conn


def activate(account_number: str) -> Path:
    """
    Point every subsequent global query at this account's own database.
    Creates and initialises the file on first use.
    """
    global DB_PATH
    DB_PATH = db_path_for(account_number)
    init_db(account_number)
    return DB_PATH
```

- [ ] **Step 4: Make `init_db` account-aware and add the four tables**

Change the `init_db` signature and append the new tables to its script:

```python
def init_db(account_number: Optional[str] = None) -> None:
    with connect(account_number) as conn:
        conn.executescript("""
        ... existing sessions / trades / violations / patterns / meta DDL unchanged ...

        -- Per-account rule and preference overrides. Values are JSON so a
        -- setting can be a number, a string or null. Absent key = use the
        -- default in journal/rules.py.
        CREATE TABLE IF NOT EXISTS settings (
            key        TEXT PRIMARY KEY,
            value      TEXT NOT NULL,
            updated_at TEXT DEFAULT (datetime('now'))
        );

        -- Panel visibility and order, per view.
        CREATE TABLE IF NOT EXISTS dash_layout (
            view       TEXT NOT NULL,
            panel      TEXT NOT NULL,
            visible    INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (view, panel)
        );

        -- Today's live counters, so a browser refresh cannot reset a session.
        CREATE TABLE IF NOT EXISTS dash_state (
            date           TEXT PRIMARY KEY,
            decision_count INTEGER NOT NULL DEFAULT 0,
            streak         INTEGER NOT NULL DEFAULT 0,
            updated_at     TEXT DEFAULT (datetime('now'))
        );

        -- Every time a hard lock fired, and whether it was overridden.
        -- pnl_at_override is the day's P&L when the override was granted; a
        -- further DAILY_STOP_HARD beyond that level re-locks the day.
        CREATE TABLE IF NOT EXISTS lockouts (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            date             TEXT NOT NULL,
            rule             TEXT NOT NULL,
            fired_at         TEXT DEFAULT (datetime('now')),
            overridden       INTEGER NOT NULL DEFAULT 0,
            override_reason  TEXT DEFAULT '',
            override_at      TEXT,
            pnl_at_override  REAL
        );
        """)
```

Leave the module-level `init_db()` call at the bottom of the file exactly as it is — it initialises the default active database at import, which the CLI relies on.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_db_connect.py -v`
Expected: PASS, 8 tests.

- [ ] **Step 6: Verify the CLI still works against the real ledger**

Run: `cd ~/AiAgent && python3 -m journal.cli -A longterm history 2>&1 | tail -5`
Expected: the 30-day stats block, unchanged. Total P&L still `$-404.00`.

Run: `cd ~/AiAgent && python3 -m pytest journal/test_rules_v2.py journal/test_per_account_sync.py -q`
Expected: PASS, no regressions.

- [ ] **Step 7: Commit**

```bash
cd ~/AiAgent/journal
git add db.py tests/
git commit -m "db: account-scoped connections, plus dashboard tables

get_conn() read a process-global DB_PATH, so serving two accounts in one
process would race. connect(account) takes an explicit account and never
mutates global state; get_conn() stays as the CLI's alias.

Adds settings, dash_layout, dash_state and lockouts to every account DB."
```

---

## Task 2: Per-account settings with `rules.py` fallback

Every rule constant must be editable per-account without a code edit, falling back to `journal/rules.py` when unset.

**Files:**
- Create: `journal/dash/__init__.py` (empty), `journal/dash/settings.py`
- Test: `journal/tests/dash/test_settings.py`

**Interfaces:**
- Consumes: `db.connect(account)` from Task 1.
- Produces:
  - `settings.DEFAULTS: dict[str, float | int | None]` — the eight rule keys mapped to their `rules.py` values.
  - `settings.get(key: str, account: str | None = None)` — returns the override, else the default. Raises `KeyError` for an unknown key.
  - `settings.set_value(key: str, value, account: str | None = None) -> None` — validates and stores. Raises `KeyError` for unknown key, `ValueError` for a bad value.
  - `settings.all_values(account: str | None = None) -> dict` — every key resolved, override-or-default.
  - `settings.overrides(account: str | None = None) -> dict[str, str]` — key → ISO date the override was last changed. Used to stamp "changed on".

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_settings.py`:

```python
import pytest

from journal import db, rules
from journal.dash import settings


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


def test_defaults_come_from_rules_module(acct):
    assert settings.get("PER_TRADE_CAP", acct) == rules.PER_TRADE_CAP
    assert settings.get("DAILY_STOP_HARD", acct) == rules.DAILY_STOP_HARD
    assert settings.get("MAX_CONSEC_LOSSES", acct) == rules.MAX_CONSEC_LOSSES


def test_daily_target_default_is_none(acct):
    """DAILY_TARGET is deliberately absent — day P&L ranges -854 to +818."""
    assert settings.get("DAILY_TARGET", acct) is None


def test_override_wins_over_default(acct):
    settings.set_value("PER_TRADE_CAP", -75.0, acct)
    assert settings.get("PER_TRADE_CAP", acct) == -75.0


def test_override_is_scoped_to_one_account(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "a")
    db.register_account("222222222", "b")
    db.activate("111111111")
    db.init_db("222222222")
    settings.set_value("PER_TRADE_CAP", -75.0, "111111111")
    assert settings.get("PER_TRADE_CAP", "222222222") == rules.PER_TRADE_CAP


def test_unknown_key_rejected(acct):
    with pytest.raises(KeyError):
        settings.get("NOT_A_RULE", acct)
    with pytest.raises(KeyError):
        settings.set_value("NOT_A_RULE", 1, acct)


@pytest.mark.parametrize("key,bad", [
    ("PER_TRADE_CAP", 50.0),        # a cap must be negative
    ("DAILY_STOP_HARD", 200.0),     # a stop must be negative
    ("MAX_TRADES_DAY", 0),          # must be >= 1
    ("MAX_CONSEC_LOSSES", -1),      # must be >= 1
    ("OPTIONS_BUYING_POWER", -5.0), # must be > 0
    ("PER_TRADE_CAP", float("nan")),
    ("PER_TRADE_CAP", "abc"),
])
def test_bad_values_rejected(acct, key, bad):
    with pytest.raises(ValueError):
        settings.set_value(key, bad, acct)


def test_all_values_covers_every_key(acct):
    vals = settings.all_values(acct)
    assert set(vals) == set(settings.DEFAULTS)


def test_overrides_records_change_date(acct):
    assert settings.overrides(acct) == {}
    settings.set_value("MAX_TRADES_DAY", 6, acct)
    stamped = settings.overrides(acct)
    assert "MAX_TRADES_DAY" in stamped
    assert stamped["MAX_TRADES_DAY"].count("-") == 2  # ISO date
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_settings.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'journal.dash'`

- [ ] **Step 3: Write the implementation**

Create empty `journal/dash/__init__.py`, then `journal/dash/settings.py`:

```python
"""Per-account rule overrides. Falls back to journal/rules.py.

Every constant in rules.py was calibrated 2026-08-05 against #…2157. Those are
defaults, not law — the account grows, contract sizes change, and a rule must be
changeable without a code edit.
"""
import json
import math

from .. import db, rules

# key -> default. Only these keys exist; anything else is a typo.
DEFAULTS = {
    "OPTIONS_BUYING_POWER": rules.OPTIONS_BUYING_POWER,
    "PER_TRADE_CAP":        rules.PER_TRADE_CAP,
    "DAILY_STOP_HARD":      rules.DAILY_STOP_HARD,
    "DAILY_STOP_SOFT":      rules.DAILY_STOP_SOFT,
    "DAILY_TARGET":         rules.DAILY_TARGET,     # None, deliberately
    "WEEKLY_TARGET":        rules.WEEKLY_TARGET,
    "MONTHLY_TARGET":       rules.MONTHLY_TARGET,
    "MAX_CONSEC_LOSSES":    rules.MAX_CONSEC_LOSSES,
    "MAX_TRADES_DAY":       rules.MAX_TRADES_DAY,
}

# key -> (python type, predicate, message)
_VALIDATORS = {
    "OPTIONS_BUYING_POWER": (float, lambda v: v > 0, "must be greater than 0"),
    "PER_TRADE_CAP":        (float, lambda v: v < 0, "must be negative (it is a loss cap)"),
    "DAILY_STOP_HARD":      (float, lambda v: v < 0, "must be negative"),
    "DAILY_STOP_SOFT":      (float, lambda v: v < 0, "must be negative"),
    "DAILY_TARGET":         (float, lambda v: v > 0, "must be positive, or unset"),
    "WEEKLY_TARGET":        (float, lambda v: v > 0, "must be positive"),
    "MONTHLY_TARGET":       (float, lambda v: v > 0, "must be positive"),
    "MAX_CONSEC_LOSSES":    (int,   lambda v: v >= 1, "must be at least 1"),
    "MAX_TRADES_DAY":       (int,   lambda v: v >= 1, "must be at least 1"),
}


def _check(key, value):
    if key not in DEFAULTS:
        raise KeyError(key)
    if value is None:
        return None
    typ, ok, msg = _VALIDATORS[key]
    try:
        cast = typ(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a {typ.__name__}")
    if isinstance(cast, float) and not math.isfinite(cast):
        raise ValueError(f"{key} must be a finite number")
    if not ok(cast):
        raise ValueError(f"{key} {msg}")
    return cast


def get(key, account=None):
    if key not in DEFAULTS:
        raise KeyError(key)
    with db.connect(account) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return DEFAULTS[key]
    return json.loads(row["value"])


def set_value(key, value, account=None):
    cast = _check(key, value)
    with db.connect(account) as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=datetime('now')",
            (key, json.dumps(cast)),
        )


def all_values(account=None):
    with db.connect(account) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    out = dict(DEFAULTS)
    for r in rows:
        if r["key"] in out:
            out[r["key"]] = json.loads(r["value"])
    return out


def overrides(account=None):
    """key -> ISO date the override was last changed. For 'changed on' stamps."""
    with db.connect(account) as conn:
        rows = conn.execute("SELECT key, date(updated_at) AS d FROM settings").fetchall()
    return {r["key"]: r["d"] for r in rows if r["key"] in DEFAULTS}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_settings.py -v`
Expected: PASS, 14 tests.

- [ ] **Step 5: Commit**

```bash
cd ~/AiAgent/journal
git add dash/__init__.py dash/settings.py tests/dash/test_settings.py
git commit -m "dash: per-account settings with rules.py fallback

Every calibrated constant is a default, overridable per account. Validation
rejects a positive loss cap, a non-finite number, and unknown keys."
```

---

## Task 3: The live-session state machine

The heaviest-tested module. Pure functions over a list of trades — no DB, no HTTP — because this is where correctness is behavioral and a bug is invisible.

**The rules, restated so the implementer does not have to infer them:**
- A **scratch** ($0) trade neither breaks nor extends a losing streak, and does not count as a decision.
- A **hard lock** fires when day P&L reaches or passes `DAILY_STOP_HARD` (-$200).
- **Consecutive losses reaching `MAX_CONSEC_LOSSES` produce an advisory, never a lock.** A two-reds stop tested -$305 because it forfeits recovery days.
- Exceeding `MAX_TRADES_DAY` produces an advisory.
- A single loss worse than `PER_TRADE_CAP` produces a cap warning naming that trade.
- An override clears the lock for the day. A further `DAILY_STOP_HARD` *beyond the P&L level at which the override was granted* re-locks.

**Files:**
- Create: `journal/dash/session.py`
- Test: `journal/tests/dash/test_session.py`

**Interfaces:**
- Consumes: `settings.all_values()` shape from Task 2 (a plain dict, passed in — this module never reads the DB itself).
- Produces:
  - `session.LiveState` — a dataclass with fields: `total_pnl: float`, `decision_count: int`, `streak: int`, `locked: bool`, `lock_rule: str | None`, `advisories: list[str]`, `cap_warnings: list[dict]`.
  - `session.compute(trades: list[dict], rules_values: dict, override: dict | None = None) -> LiveState` — `trades` are dicts with at least a `pnl` key, in chronological order. `override` is `None` or `{"pnl_at_override": float}`.

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_session.py`:

```python
"""The live state machine. Each test traces to a measured rule, not a preference."""
import pytest

from journal.dash import session, settings


@pytest.fixture
def rv():
    """Default rule values, as calibrated against #…2157."""
    return dict(settings.DEFAULTS)


def T(*pnls):
    return [{"pnl": p} for p in pnls]


def test_empty_day_is_clean(rv):
    s = session.compute([], rv)
    assert s.total_pnl == 0 and s.decision_count == 0 and s.streak == 0
    assert not s.locked and s.advisories == []


def test_total_and_count(rv):
    s = session.compute(T(20, -10, 30), rv)
    assert s.total_pnl == 40
    assert s.decision_count == 3


def test_two_consecutive_losses_advise_but_do_not_lock(rv):
    """Tilt is real (p=0.0009) but post-loss WR 43.0% vs 43.7% breakeven —
    flat, not negative. A hard two-reds stop simulated at -$305."""
    s = session.compute(T(-20, -20), rv)
    assert s.streak == 2
    assert "consec_losses" in s.advisories
    assert s.locked is False


def test_a_win_resets_the_streak(rv):
    s = session.compute(T(-20, -20, 5, -20), rv)
    assert s.streak == 1
    assert "consec_losses" not in s.advisories


def test_scratch_neither_breaks_nor_extends_a_streak(rv):
    """A $0 trade is neither a win nor a loss. Documented, not emergent."""
    s = session.compute(T(-20, 0, -20), rv)
    assert s.streak == 2, "a scratch must not reset the streak"
    assert s.decision_count == 2, "a scratch is not a decision"


def test_hard_lock_at_daily_stop(rv):
    s = session.compute(T(-100, -100), rv)
    assert s.total_pnl == -200
    assert s.locked is True
    assert s.lock_rule == "DAILY_STOP_HARD"


def test_not_locked_just_above_the_stop(rv):
    s = session.compute(T(-199), rv)
    assert s.locked is False


def test_soft_stop_advises_only(rv):
    s = session.compute(T(-130), rv)
    assert s.locked is False
    assert "daily_stop_soft" in s.advisories


def test_per_trade_cap_warns_and_names_the_trade(rv):
    s = session.compute(T(10, -80, 5), rv)
    assert s.locked is False
    assert len(s.cap_warnings) == 1
    assert s.cap_warnings[0]["index"] == 1
    assert s.cap_warnings[0]["pnl"] == -80


def test_loss_exactly_at_the_cap_does_not_warn(rv):
    s = session.compute(T(-50), rv)
    assert s.cap_warnings == []


def test_max_trades_advises_only(rv):
    s = session.compute(T(*([5] * 9)), rv)
    assert s.decision_count == 9
    assert "max_trades" in s.advisories
    assert s.locked is False


def test_override_unlocks_the_day(rv):
    s = session.compute(T(-100, -100), rv, override={"pnl_at_override": -200.0})
    assert s.locked is False


def test_further_stop_beyond_override_relocks(rv):
    """Overriding at -200 buys another DAILY_STOP_HARD of room, not immunity."""
    s = session.compute(T(-100, -100, -200), rv, override={"pnl_at_override": -200.0})
    assert s.total_pnl == -400
    assert s.locked is True
    assert s.lock_rule == "DAILY_STOP_HARD"


def test_override_still_allows_room_before_relock(rv):
    s = session.compute(T(-100, -100, -150), rv, override={"pnl_at_override": -200.0})
    assert s.locked is False


def test_custom_settings_are_honoured(rv):
    rv["DAILY_STOP_HARD"] = -100.0
    rv["PER_TRADE_CAP"] = -25.0
    s = session.compute(T(-100), rv)
    assert s.locked is True
    assert len(s.cap_warnings) == 1


def test_no_daily_target_state_ever(rv):
    """DAILY_TARGET is None by design; nothing may key off it."""
    assert rv["DAILY_TARGET"] is None
    s = session.compute(T(500), rv)
    assert "target_hit" not in s.advisories
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_session.py -v`
Expected: FAIL — `ImportError: cannot import name 'session' from 'journal.dash'`

- [ ] **Step 3: Write the implementation**

Create `journal/dash/session.py`:

```python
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


@dataclass
class LiveState:
    total_pnl: float = 0.0
    decision_count: int = 0
    streak: int = 0
    locked: bool = False
    lock_rule: Optional[str] = None
    advisories: List[str] = field(default_factory=list)
    cap_warnings: List[dict] = field(default_factory=list)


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
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_session.py -v`
Expected: PASS, 16 tests.

- [ ] **Step 5: Commit**

```bash
cd ~/AiAgent/journal
git add dash/session.py tests/dash/test_session.py
git commit -m "dash: live-session state machine

Hard lock on DAILY_STOP_HARD only. Consecutive losses and trade count are
advisory — a two-reds stop simulated at -\$305 by forfeiting recovery days.
Scratch trades neither break nor extend a streak, tested explicitly."
```

---

## Task 4: Live-session persistence and trade validation

The state machine is pure; this task gives it a database. Handles reading the day's trades, writing a new one, editing and deleting manual trades, refusing to touch synced ones, and recording overrides.

**Files:**
- Create: `journal/dash/store.py`
- Test: `journal/tests/dash/test_store.py`

**Interfaces:**
- Consumes: `db.connect()` (Task 1), `settings.all_values()` (Task 2), `session.compute()` (Task 3).
- Produces:
  - `store.SYNCED_ERROR` — the constant message string for a synced-trade edit attempt.
  - `store.SyncedTradeError(Exception)` — raised on any write to a synced trade.
  - `store.validate_trade(symbol, side, pnl) -> tuple[str, str, float]` — raises `ValueError` on bad input.
  - `store.is_synced(notes: str) -> bool`
  - `store.day_trades(day: str, account=None) -> list[dict]` — each dict has `id, symbol, side, pnl, notes, synced`.
  - `store.add_manual_trade(day, symbol, side, pnl, account=None) -> int`
  - `store.edit_trade(trade_id, symbol, side, pnl, account=None) -> None`
  - `store.delete_trade(trade_id, account=None) -> None`
  - `store.live_state(day, account=None) -> session.LiveState`
  - `store.record_override(day, reason, pnl_at_override, account=None) -> None`
  - `store.active_override(day, account=None) -> dict | None`
  - `store.override_history(days=30, account=None) -> dict` — `{"count": int, "avg_session_pnl": float}`

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_store.py`:

```python
import pytest

from journal import db
from journal.dash import store


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


DAY = "2026-08-10"


# ── validation ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("symbol", ["", "TOOLONGSYM", "spx;", "'; DROP TABLE", "AB CD"])
def test_bad_symbol_rejected(symbol):
    with pytest.raises(ValueError):
        store.validate_trade(symbol, "call", 10.0)


@pytest.mark.parametrize("side", ["", "long", "CALLS", "put "])
def test_bad_side_rejected(side):
    with pytest.raises(ValueError):
        store.validate_trade("SPY", side, 10.0)


@pytest.mark.parametrize("pnl", [float("nan"), float("inf"), 1e30, -1e30, "abc", None])
def test_bad_pnl_rejected(pnl):
    with pytest.raises(ValueError):
        store.validate_trade("SPY", "call", pnl)


def test_symbol_is_upcased_and_side_lowercased():
    assert store.validate_trade("spy", "CALL", -12.5) == ("SPY", "call", -12.5)


# ── synced trades are read-only ───────────────────────────────────────────

@pytest.mark.parametrize("notes,expected", [
    ("order:6a75dde1", True),
    ("synced from robinhood", True),
    ("order:6a75dde1 expired worthless", True),
    ("", False),
    ("manual", False),
])
def test_is_synced(notes, expected):
    assert store.is_synced(notes) is expected


def test_editing_a_synced_trade_raises(acct):
    sid = db.upsert_session(DAY, 0, 0)
    tid = db.add_trade(sid, "SPY", "call", -27.0, notes="order:6a74a991")
    with pytest.raises(store.SyncedTradeError):
        store.edit_trade(tid, "SPY", "call", -20.0, account=acct)
    with pytest.raises(store.SyncedTradeError):
        store.delete_trade(tid, account=acct)


def test_editing_a_manual_trade_works(acct):
    tid = store.add_manual_trade(DAY, "QQQ", "put", 23.0, account=acct)
    store.edit_trade(tid, "QQQ", "put", 69.0, account=acct)
    trades = store.day_trades(DAY, account=acct)
    assert trades[0]["pnl"] == 69.0
    assert trades[0]["synced"] is False


# ── session bookkeeping ───────────────────────────────────────────────────

def test_adding_a_trade_updates_the_session_row(acct):
    store.add_manual_trade(DAY, "TSLA", "call", 14.0, account=acct)
    store.add_manual_trade(DAY, "TSLA", "call", 39.0, account=acct)
    with db.connect(acct) as conn:
        row = conn.execute("SELECT * FROM sessions WHERE date=?", (DAY,)).fetchone()
    assert row["total_pnl"] == 53.0
    assert row["trade_count"] == 2


def test_deleting_a_trade_updates_the_session_row(acct):
    a = store.add_manual_trade(DAY, "TSLA", "call", 14.0, account=acct)
    store.add_manual_trade(DAY, "TSLA", "call", 39.0, account=acct)
    store.delete_trade(a, account=acct)
    with db.connect(acct) as conn:
        row = conn.execute("SELECT * FROM sessions WHERE date=?", (DAY,)).fetchone()
    assert row["total_pnl"] == 39.0
    assert row["trade_count"] == 1


def test_live_state_reflects_stored_trades(acct):
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    s = store.live_state(DAY, account=acct)
    assert s.total_pnl == -200.0
    assert s.locked is True


def test_live_state_survives_a_rebuild(acct):
    """The refresh path: state comes from rows, never browser memory."""
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    first = store.live_state(DAY, account=acct)
    second = store.live_state(DAY, account=acct)
    assert first == second and second.locked is True


# ── overrides ─────────────────────────────────────────────────────────────

def test_override_unlocks_and_is_recorded(acct):
    store.add_manual_trade(DAY, "SPY", "call", -200.0, account=acct)
    assert store.live_state(DAY, account=acct).locked is True
    store.record_override(DAY, "news spike, taking one more", -200.0, account=acct)
    assert store.live_state(DAY, account=acct).locked is False
    ov = store.active_override(DAY, account=acct)
    assert ov["pnl_at_override"] == -200.0


def test_override_history_counts_and_averages(acct):
    for day, pnl in (("2026-08-10", -300.0), ("2026-08-11", -100.0)):
        store.add_manual_trade(day, "SPY", "call", pnl, account=acct)
        store.record_override(day, "reason", pnl, account=acct)
    hist = store.override_history(days=3650, account=acct)
    assert hist["count"] == 2
    assert hist["avg_session_pnl"] == -200.0


def test_override_history_empty_is_safe(acct):
    hist = store.override_history(days=30, account=acct)
    assert hist == {"count": 0, "avg_session_pnl": 0.0}
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_store.py -v`
Expected: FAIL — `ImportError: cannot import name 'store' from 'journal.dash'`

- [ ] **Step 3: Write the implementation**

Create `journal/dash/store.py`:

```python
"""Database side of the live session: read, write, validate, record overrides.

session.py holds the rules; this module holds the rows. Keeping them apart is
what lets the rules be tested without a database.
"""
import math
import re

from .. import db
from . import session, settings

SYMBOL_RE = re.compile(r"^[A-Z][A-Z.]{0,7}$")
SIDES = ("call", "put")
PNL_LIMIT = 1_000_000.0

SYNCED_ERROR = "this came from Robinhood — re-sync to correct it"


class SyncedTradeError(Exception):
    """A write was attempted against a broker-verified trade."""


def is_synced(notes) -> bool:
    n = notes or ""
    return n.startswith("order:") or n == "synced from robinhood"


def validate_trade(symbol, side, pnl):
    """Reject rather than coerce. Returns the cleaned triple."""
    sym = (symbol or "").strip().upper()
    if not SYMBOL_RE.match(sym):
        raise ValueError("symbol must be 1-8 letters, A-Z or '.'")
    sd = (side or "").strip().lower()
    if sd not in SIDES:
        raise ValueError("side must be 'call' or 'put'")
    try:
        p = float(pnl)
    except (TypeError, ValueError):
        raise ValueError("P&L must be a number")
    if not math.isfinite(p) or abs(p) > PNL_LIMIT:
        raise ValueError("P&L must be a finite number under 1,000,000")
    return sym, sd, round(p, 2)


def _resync_session(day, account):
    """Recompute the session row from its trades. The trades table is truth."""
    with db.connect(account) as conn:
        row = conn.execute("SELECT id FROM sessions WHERE date=?", (day,)).fetchone()
        if row is None:
            return
        agg = conn.execute(
            "SELECT COALESCE(SUM(pnl),0) AS total, COUNT(*) AS n "
            "FROM trades WHERE session_id=?", (row["id"],)
        ).fetchone()
        conn.execute(
            "UPDATE sessions SET total_pnl=?, trade_count=?, "
            "updated_at=datetime('now') WHERE id=?",
            (round(agg["total"], 2), agg["n"], row["id"]),
        )


def _session_id(day, account):
    with db.connect(account) as conn:
        row = conn.execute("SELECT id FROM sessions WHERE date=?", (day,)).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO sessions (date, total_pnl, trade_count) VALUES (?,0,0)", (day,)
        )
        return cur.lastrowid


def day_trades(day, account=None):
    with db.connect(account) as conn:
        rows = conn.execute("""
            SELECT t.id, t.symbol, t.side, t.pnl, t.notes
            FROM trades t JOIN sessions s ON t.session_id = s.id
            WHERE s.date = ?
            ORDER BY t.trade_num, t.id
        """, (day,)).fetchall()
    return [{"id": r["id"], "symbol": r["symbol"], "side": r["side"],
             "pnl": r["pnl"], "notes": r["notes"] or "",
             "synced": is_synced(r["notes"])} for r in rows]


def add_manual_trade(day, symbol, side, pnl, account=None):
    sym, sd, p = validate_trade(symbol, side, pnl)
    sid = _session_id(day, account)
    with db.connect(account) as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS c FROM trades WHERE session_id=?", (sid,)
        ).fetchone()["c"]
        cur = conn.execute(
            "INSERT INTO trades (session_id, symbol, side, pnl, trade_num, notes) "
            "VALUES (?,?,?,?,?,'')", (sid, sym, sd, p, n + 1),
        )
        tid = cur.lastrowid
    _resync_session(day, account)
    return tid


def _guard_manual(trade_id, account):
    with db.connect(account) as conn:
        row = conn.execute(
            "SELECT t.notes, s.date FROM trades t "
            "JOIN sessions s ON t.session_id = s.id WHERE t.id=?", (trade_id,)
        ).fetchone()
    if row is None:
        raise ValueError("no such trade")
    if is_synced(row["notes"]):
        raise SyncedTradeError(SYNCED_ERROR)
    return row["date"]


def edit_trade(trade_id, symbol, side, pnl, account=None):
    day = _guard_manual(trade_id, account)
    sym, sd, p = validate_trade(symbol, side, pnl)
    with db.connect(account) as conn:
        conn.execute("UPDATE trades SET symbol=?, side=?, pnl=? WHERE id=?",
                     (sym, sd, p, trade_id))
    _resync_session(day, account)


def delete_trade(trade_id, account=None):
    day = _guard_manual(trade_id, account)
    with db.connect(account) as conn:
        conn.execute("DELETE FROM trades WHERE id=?", (trade_id,))
    _resync_session(day, account)


def live_state(day, account=None):
    return session.compute(
        day_trades(day, account),
        settings.all_values(account),
        active_override(day, account),
    )


def record_override(day, reason, pnl_at_override, account=None):
    with db.connect(account) as conn:
        conn.execute(
            "INSERT INTO lockouts (date, rule, overridden, override_reason, "
            "override_at, pnl_at_override) "
            "VALUES (?, 'DAILY_STOP_HARD', 1, ?, datetime('now'), ?)",
            (day, (reason or "").strip()[:500], float(pnl_at_override)),
        )


def active_override(day, account=None):
    with db.connect(account) as conn:
        row = conn.execute(
            "SELECT pnl_at_override FROM lockouts "
            "WHERE date=? AND overridden=1 AND pnl_at_override IS NOT NULL "
            "ORDER BY id DESC LIMIT 1", (day,)
        ).fetchone()
    return {"pnl_at_override": row["pnl_at_override"]} if row else None


def override_history(days=30, account=None):
    """How often the lock was overridden lately, and how those days ended."""
    with db.connect(account) as conn:
        row = conn.execute("""
            SELECT COUNT(DISTINCT l.date) AS c,
                   COALESCE(AVG(s.total_pnl), 0) AS avg_pnl
            FROM lockouts l
            LEFT JOIN sessions s ON s.date = l.date
            WHERE l.overridden = 1 AND l.date >= date('now', ?)
        """, (f"-{int(days)} days",)).fetchone()
    return {"count": row["c"], "avg_session_pnl": round(row["avg_pnl"], 2)}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_store.py -v`
Expected: PASS, 24 tests.

- [ ] **Step 5: Commit**

```bash
cd ~/AiAgent/journal
git add dash/store.py tests/dash/test_store.py
git commit -m "dash: live-session persistence and trade validation

Synced trades (notes matching 'order:%') are read-only — editing one raises
SyncedTradeError, so the 501/501 reconciliation cannot be broken from the UI.
Session totals are always recomputed from the trades table."
```

---

## Task 5: View models

The only module that knows what a screen needs. Returns plain dicts so the same shapes become API responses when this is productized.

**Files:**
- Create: `journal/dash/views.py`
- Test: `journal/tests/dash/test_views.py`

**Interfaces:**
- Consumes: `db`, `quant`, `patterns`, `settings` (Task 2), `store` (Task 4).
- Produces:
  - `views.preflight(account=None, day=None) -> dict` with keys `account, day, risk_budget, week, month, patterns, overrides, reconciled_through`.
  - `views.live(account=None, day=None) -> dict` with keys `account, day, state, trades, rules, markers`.
  - `views.review(account=None, day=None) -> dict` with keys `account, day, report, session_strip, daily`.
  - `views.header(account=None) -> dict` with keys `account, nickname, accounts, reconciled_through`.

`risk_budget` is `{"buying_power": float, "risk_per_trade": (float, float), "contract_size": (float, float), "max_concurrent": int}` — all derived from `OPTIONS_BUYING_POWER`, never from equity.

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_views.py`:

```python
import pytest

from journal import db, rules
from journal.dash import store, views


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    store.add_manual_trade("2026-08-10", "QQQ", "put", 23.0, account="999999999")
    store.add_manual_trade("2026-08-10", "SPY", "call", -80.0, account="999999999")
    return "999999999"


def test_preflight_shape(acct):
    v = views.preflight(account=acct, day="2026-08-10")
    for key in ("account", "day", "risk_budget", "week", "month",
                "patterns", "overrides", "reconciled_through"):
        assert key in v, f"preflight missing {key}"


def test_risk_budget_derives_from_buying_power_not_equity(acct):
    v = views.preflight(account=acct, day="2026-08-10")
    assert v["risk_budget"]["buying_power"] == rules.OPTIONS_BUYING_POWER
    assert v["risk_budget"]["max_concurrent"] == rules.MAX_CONCURRENT


def test_preflight_has_no_daily_target(acct):
    """DAILY_TARGET is None by design — no daily goal may appear."""
    v = views.preflight(account=acct, day="2026-08-10")
    assert "daily_target" not in v
    assert v["week"]["target"] == rules.WEEKLY_TARGET


def test_live_shape_and_numbers(acct):
    v = views.live(account=acct, day="2026-08-10")
    assert v["state"].total_pnl == -57.0
    assert len(v["trades"]) == 2
    assert v["markers"]["hard"] == rules.DAILY_STOP_HARD
    assert v["markers"]["soft"] == rules.DAILY_STOP_SOFT


def test_live_flags_the_cap_breach(acct):
    v = views.live(account=acct, day="2026-08-10")
    assert len(v["state"].cap_warnings) == 1


def test_review_session_strip_is_ordered(acct):
    v = views.review(account=acct, day="2026-08-10")
    assert [t["symbol"] for t in v["session_strip"]] == ["QQQ", "SPY"]


def test_header_lists_registered_accounts(acct):
    h = views.header(account=acct)
    assert any(a["number"] == acct for a in h["accounts"])
    assert h["nickname"] == "test"


def test_unreconciled_account_is_flagged(acct):
    h = views.header(account=acct)
    assert h["reconciled_through"] is None


def test_views_never_touch_the_real_ledger(acct, tmp_path):
    """Every read must be account-scoped, not process-global."""
    views.preflight(account=acct, day="2026-08-10")
    assert str(tmp_path) in str(db.db_path_for(acct))
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_views.py -v`
Expected: FAIL — `ImportError: cannot import name 'views' from 'journal.dash'`

- [ ] **Step 3: Write the implementation**

Create `journal/dash/views.py`:

```python
"""View models. The only module that knows what a screen needs.

Returns plain dicts, never HTML. When this becomes a hosted app these shapes
are the API responses unchanged; only the templates get thrown away.
"""
from datetime import date, timedelta

from .. import db, patterns as patterns_mod, quant, rules
from . import settings, store


def _today(day=None):
    return day or date.today().isoformat()


def _week_start(day):
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


def header(account=None):
    reg = db.load_registry()
    acct = account or db.get_active_account()
    accounts = [{"number": num, "nickname": e.get("nickname", num[-4:]),
                 "graded": bool(e.get("graded"))}
                for num, e in sorted(reg.items())]
    nickname = reg.get(acct, {}).get("nickname", (acct or "")[-4:])
    with db.connect(acct) as conn:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='reconciled_through'"
        ).fetchone()
    return {"account": acct, "nickname": nickname, "accounts": accounts,
            "reconciled_through": row["value"] if row else None}


def preflight(account=None, day=None):
    day = _today(day)
    vals = settings.all_values(account)
    h = header(account)

    ws = _week_start(day)
    with db.connect(account) as conn:
        week_pnl = conn.execute(
            "SELECT COALESCE(SUM(total_pnl),0) AS t FROM sessions "
            "WHERE date >= ? AND date < date(?, '+7 days')", (ws, ws)
        ).fetchone()["t"]
        month_pnl = conn.execute(
            "SELECT COALESCE(SUM(total_pnl),0) AS t FROM sessions "
            "WHERE strftime('%Y-%m', date) = ?", (day[:7],)
        ).fetchone()["t"]

    _, warnings = patterns_mod.get_preflight_warnings(day)

    return {
        "account": h["account"],
        "day": day,
        "risk_budget": {
            "buying_power": vals["OPTIONS_BUYING_POWER"],
            "risk_per_trade": rules.RISK_PER_TRADE,
            "contract_size": rules.CONTRACT_SIZE,
            "max_concurrent": rules.MAX_CONCURRENT,
        },
        "week": {"pnl": round(week_pnl, 2), "target": vals["WEEKLY_TARGET"],
                 "start": ws,
                 "days_left": 4 - date.fromisoformat(day).weekday()},
        "month": {"pnl": round(month_pnl, 2), "target": vals["MONTHLY_TARGET"]},
        "patterns": warnings,
        "overrides": store.override_history(30, account),
        "reconciled_through": h["reconciled_through"],
    }


def live(account=None, day=None):
    day = _today(day)
    vals = settings.all_values(account)
    return {
        "account": header(account)["account"],
        "day": day,
        "state": store.live_state(day, account),
        "trades": store.day_trades(day, account),
        "rules": vals,
        "markers": {"hard": vals["DAILY_STOP_HARD"],
                    "soft": vals["DAILY_STOP_SOFT"],
                    "cap": vals["PER_TRADE_CAP"],
                    "max_trades": vals["MAX_TRADES_DAY"]},
    }


def review(account=None, day=None):
    day = _today(day)
    report = quant.full_report(account)
    return {
        "account": header(account)["account"],
        "day": day,
        "report": report,
        "session_strip": store.day_trades(day, account),
        "daily": report["daily"],
    }
```

**Also in this task: make `quant.py` account-aware.** It currently reads the
process-global `DB_PATH` through `db.get_conn()`, which would force `views.review()`
to swap that global — undoing the guarantee Task 1 exists to establish. Change
`quant.load_decisions()` and `quant.full_report()` to take an optional `account`:

```python
def load_decisions(account=None):
    with db.connect(account) as conn:
        ...                       # body otherwise unchanged


def full_report(account=None):
    dec = load_decisions(account)
    ...                           # body otherwise unchanged
```

Both default to `None`, which means the active account — so `cli.quant` and the
report builders in `reports/` keep working untouched. Add this test to
`journal/tests/dash/test_views.py`:

```python
def test_quant_is_account_scoped_without_touching_the_global(acct):
    """review() must not mutate db.DB_PATH — Task 1's whole point."""
    from journal import quant
    before = db.DB_PATH
    report = quant.full_report(acct)
    assert db.DB_PATH == before
    assert report["baseline"]["n"] == 2


def test_review_uses_the_named_account(acct):
    v = views.review(account=acct, day="2026-08-10")
    assert v["report"]["baseline"]["n"] == 2
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_views.py -v`
Expected: PASS, 9 tests.

- [ ] **Step 5: Commit**

```bash
cd ~/AiAgent/journal
git add dash/views.py tests/dash/test_views.py
git commit -m "dash: view models for preflight, live and review

Plain dicts, no HTML — these shapes become API responses when productized.
Risk budget derives from OPTIONS_BUYING_POWER, never from account equity."
```

---

## Task 6: The server — routing, CSRF, localhost binding

**Files:**
- Create: `journal/dash/server.py`
- Test: `journal/tests/dash/test_server.py`

**Interfaces:**
- Consumes: `views` (Task 5), `store` (Task 4), `settings` (Task 2).
- Produces:
  - `server.make_server(account: str | None, port: int) -> http.server.HTTPServer` — bound to `127.0.0.1`.
  - `server.free_port(start: int) -> int`
  - `server.enforce_token_permissions() -> None` — chmods `~/.tokens` to 0700 and `robinhood*.pickle` to 0600; raises `PermissionError` if it cannot.
  - `server.CSRF_TOKEN` — per-process token, issued into every rendered page.
  - Routes: `GET /`, `/live`, `/review`, `/settings`, `/static/<file>`; `POST /api/trade`, `/api/trade/<id>`, `/api/trade/<id>/delete`, `/api/override`, `/api/settings`, `/api/layout`, `/api/account`, `/api/sync`.

**Security requirements, all tested:** bind `127.0.0.1` only; every POST requires header `X-CSRF-Token` equal to `CSRF_TOKEN`; every POST requires an `Origin` header matching our own host:port (absent `Origin` is rejected); no `Access-Control-Allow-*` headers ever; request log lines contain method, path and status only.

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_server.py`:

```python
import json
import socket
import threading
import urllib.error
import urllib.request

import pytest

from journal import db
from journal.dash import server, store


@pytest.fixture
def live_server(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    httpd = server.make_server("999999999", server.free_port(8899))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def post(base, path, payload, token=None, origin=None):
    req = urllib.request.Request(
        base + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    if token is not None:
        req.add_header("X-CSRF-Token", token)
    if origin is not None:
        req.add_header("Origin", origin)
    return urllib.request.urlopen(req, timeout=5)


def test_binds_to_loopback_only(live_server):
    httpd, _ = live_server
    assert httpd.server_address[0] == "127.0.0.1"


def test_not_reachable_on_lan_address(live_server):
    httpd, _ = live_server
    lan = socket.gethostbyname(socket.gethostname())
    if lan.startswith("127."):
        pytest.skip("host has no non-loopback address")
    s = socket.socket()
    s.settimeout(2)
    with pytest.raises((ConnectionRefusedError, OSError)):
        s.connect((lan, httpd.server_port))


def test_get_pages_render(live_server):
    _, base = live_server
    for path in ("/", "/live", "/review", "/settings"):
        with urllib.request.urlopen(base + path, timeout=5) as r:
            assert r.status == 200
            assert b"<html" in r.read().lower()


def test_no_cors_headers(live_server):
    _, base = live_server
    with urllib.request.urlopen(base + "/", timeout=5) as r:
        assert not any(k.lower().startswith("access-control-")
                       for k in r.headers.keys())


def test_post_without_csrf_token_is_403(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", {"symbol": "SPY", "side": "call", "pnl": 10},
             origin=base)
    assert e.value.code == 403


def test_post_with_foreign_origin_is_403(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", {"symbol": "SPY", "side": "call", "pnl": 10},
             token=server.CSRF_TOKEN, origin="http://evil.example")
    assert e.value.code == 403


def test_post_without_origin_is_403(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", {"symbol": "SPY", "side": "call", "pnl": 10},
             token=server.CSRF_TOKEN)
    assert e.value.code == 403


def test_valid_post_creates_a_trade(live_server):
    _, base = live_server
    r = post(base, "/api/trade", {"symbol": "spy", "side": "call", "pnl": -80},
             token=server.CSRF_TOKEN, origin=base)
    body = json.loads(r.read())
    assert body["state"]["total_pnl"] == -80.0
    assert len(body["state"]["cap_warnings"]) == 1


@pytest.mark.parametrize("payload", [
    {"symbol": "'; DROP TABLE trades;--", "side": "call", "pnl": 1},
    {"symbol": "SPY", "side": "long", "pnl": 1},
    {"symbol": "SPY", "side": "call", "pnl": "abc"},
    {"symbol": "SPY", "side": "call", "pnl": 1e30},
])
def test_invalid_trade_payload_is_400(live_server, payload):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", payload, token=server.CSRF_TOKEN, origin=base)
    assert e.value.code == 400


def test_editing_a_synced_trade_is_409(live_server):
    _, base = live_server
    sid = db.upsert_session("2026-08-10", 0, 0)
    tid = db.add_trade(sid, "SPY", "call", -27.0, notes="order:6a74a991")
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, f"/api/trade/{tid}", {"symbol": "SPY", "side": "call", "pnl": -1},
             token=server.CSRF_TOKEN, origin=base)
    assert e.value.code == 409
    assert store.SYNCED_ERROR in e.value.read().decode()


def test_unknown_static_path_cannot_escape(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + "/static/../../db.py", timeout=5)
    assert e.value.code in (403, 404)


def test_free_port_skips_a_busy_one():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    busy = s.getsockname()[1]
    assert server.free_port(busy) != busy
    s.close()
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_server.py -v`
Expected: FAIL — `ImportError: cannot import name 'server' from 'journal.dash'`

- [ ] **Step 3: Write the implementation**

Create `journal/dash/server.py`:

```python
"""Localhost-only HTTP server for the dashboard.

Bound to 127.0.0.1 and never 0.0.0.0 — the ledger and a live brokerage session
are on this machine. Localhost is still reachable by JavaScript on any page the
user has open, so every mutating request needs a CSRF token AND a same-origin
Origin header. Without both, a random website could write trades.
"""
import json
import os
import re
import secrets
import socket
import stat
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .. import db
from . import settings, store, views

HERE = Path(__file__).parent
STATIC = HERE / "static"
TEMPLATES = HERE / "templates"

CSRF_TOKEN = secrets.token_urlsafe(32)

CONTENT_TYPES = {".css": "text/css", ".js": "application/javascript",
                 ".html": "text/html; charset=utf-8"}


def enforce_token_permissions():
    """The Robinhood session pickle must not be group- or world-readable."""
    tdir = Path.home() / ".tokens"
    if not tdir.exists():
        return
    os.chmod(tdir, stat.S_IRWXU)                       # 0700
    for p in tdir.glob("robinhood*.pickle"):
        os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)       # 0600


def free_port(start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port in range")


def _render(name, ctx):
    """Minimal templating: replace {{key}} with the JSON-encoded value.

    All page data is delivered as one JSON blob and rendered by dash.js, so
    there is no user text interpolated into HTML and therefore no XSS surface.
    """
    html = (TEMPLATES / name).read_text()
    return html.replace("{{DATA}}", json.dumps(ctx, default=str)) \
               .replace("{{CSRF}}", CSRF_TOKEN)


class Handler(BaseHTTPRequestHandler):
    account = None
    server_version = "journal-dash"

    # ── plumbing ─────────────────────────────────────────────────────────
    def log_message(self, fmt, *args):
        """Method, path and status only — never tokens, never account numbers."""
        print(f"{self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}")

    def _send(self, code, body: bytes, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, default=str).encode())

    def _error(self, code, message):
        self._json(code, {"error": message})

    def _same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return False
        expected = f"http://127.0.0.1:{self.server.server_port}"
        return origin in (expected, f"http://localhost:{self.server.server_port}")

    def _authorised(self):
        return (self.headers.get("X-CSRF-Token") == CSRF_TOKEN
                and self._same_origin())

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 64_000:
            raise ValueError("payload too large")
        return json.loads(self.rfile.read(length) or b"{}")

    # ── GET ──────────────────────────────────────────────────────────────
    def do_GET(self):
        path = self.path.split("?")[0]
        try:
            if path.startswith("/static/"):
                return self._serve_static(path)
            if path == "/":
                ctx = views.preflight(self.account)
                page = "preflight.html"
            elif path == "/live":
                ctx = views.live(self.account)
                ctx["state"] = vars(ctx["state"])
                page = "live.html"
            elif path == "/review":
                ctx = views.review(self.account)
                page = "review.html"
            elif path == "/settings":
                ctx = {"header": views.header(self.account),
                       "values": settings.all_values(self.account),
                       "overrides": settings.overrides(self.account),
                       "defaults": settings.DEFAULTS}
                page = "settings.html"
            else:
                return self._error(404, "not found")
            ctx["header"] = ctx.get("header") or views.header(self.account)
            return self._send(200, _render(page, ctx).encode(),
                              "text/html; charset=utf-8")
        except Exception as exc:                      # never leak a traceback
            return self._error(500, str(exc))

    def _serve_static(self, path):
        name = path[len("/static/"):]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            return self._error(403, "forbidden")
        target = (STATIC / name).resolve()
        if not str(target).startswith(str(STATIC.resolve())) or not target.exists():
            return self._error(404, "not found")
        ctype = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype)

    # ── POST ─────────────────────────────────────────────────────────────
    def do_POST(self):
        if not self._authorised():
            return self._error(403, "forbidden")
        path = self.path.split("?")[0]
        try:
            body = self._body()
        except Exception:
            return self._error(400, "malformed request body")

        day = body.get("day") or date.today().isoformat()
        try:
            if path == "/api/trade":
                store.add_manual_trade(day, body.get("symbol"), body.get("side"),
                                       body.get("pnl"), account=self.account)
            elif re.fullmatch(r"/api/trade/\d+", path):
                store.edit_trade(int(path.rsplit("/", 1)[1]), body.get("symbol"),
                                 body.get("side"), body.get("pnl"),
                                 account=self.account)
            elif re.fullmatch(r"/api/trade/\d+/delete", path):
                store.delete_trade(int(path.split("/")[3]), account=self.account)
            elif path == "/api/override":
                state = store.live_state(day, self.account)
                store.record_override(day, body.get("reason", ""),
                                      state.total_pnl, account=self.account)
            elif path == "/api/settings":
                for key, value in body.get("values", {}).items():
                    settings.set_value(key, value, self.account)
                return self._json(200, {"values": settings.all_values(self.account)})
            elif path == "/api/layout":
                self._save_layout(body)
                return self._json(200, {"ok": True})
            elif path == "/api/account":
                Handler.account = body.get("account")
                db.set_active_account(Handler.account)
                return self._json(200, {"account": Handler.account})
            elif path == "/api/sync":
                return self._error(501, "run `j sync` in the terminal for now")
            else:
                return self._error(404, "not found")
        except store.SyncedTradeError as exc:
            return self._error(409, str(exc))
        except (ValueError, KeyError) as exc:
            return self._error(400, str(exc))
        except Exception as exc:
            return self._error(500, str(exc))

        state = store.live_state(day, self.account)
        return self._json(200, {"state": vars(state),
                                "trades": store.day_trades(day, self.account)})

    def _save_layout(self, body):
        with db.connect(self.account) as conn:
            for i, panel in enumerate(body.get("panels", [])):
                conn.execute(
                    "INSERT INTO dash_layout (view, panel, visible, sort_order) "
                    "VALUES (?,?,?,?) ON CONFLICT(view, panel) DO UPDATE SET "
                    "visible=excluded.visible, sort_order=excluded.sort_order",
                    (body["view"], panel["panel"], int(panel["visible"]), i),
                )


def make_server(account, port):
    enforce_token_permissions()
    Handler.account = account
    return HTTPServer(("127.0.0.1", port), Handler)
```

> **`/api/sync` returns 501 in this task.** Wiring the Robinhood sync into the
> server is Task 10; returning an explicit "not implemented" beats a silent
> failure in the meantime.

- [ ] **Step 4: Run the tests to verify they pass**

The tests need templates to exist. Create four placeholder templates so this task is independently testable — Task 7 replaces their contents:

```bash
cd ~/AiAgent/journal/dash && mkdir -p templates static
for f in preflight live review settings; do
  printf '<html><head><title>%s</title></head><body><script id="data" type="application/json">{{DATA}}</script><meta name="csrf" content="{{CSRF}}"></body></html>' "$f" > templates/$f.html
done
printf '/* placeholder */\n' > static/dash.css
printf '// placeholder\n' > static/dash.js
```

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_server.py -v`
Expected: PASS, 15 tests (one may skip if the host has no LAN address).

- [ ] **Step 5: Commit**

```bash
cd ~/AiAgent/journal
git add dash/server.py dash/templates dash/static tests/dash/test_server.py
git commit -m "dash: localhost server with CSRF and origin checks

Binds 127.0.0.1 only. Every mutating route requires both an X-CSRF-Token and a
same-origin Origin header — localhost is reachable by JS on any open page, so a
token alone is not enough. No CORS headers, no traceback leaks, static paths
cannot escape the static directory."
```

---

## Task 7: Templates, design tokens, and the front end

Three views plus settings, sharing one stylesheet whose tokens come from the existing report builders so the two cannot drift.

**Files:**
- Create: `journal/dash/static/dash.css` (replaces placeholder)
- Create: `journal/dash/static/dash.js` (replaces placeholder)
- Create/replace: `journal/dash/templates/{preflight,live,review,settings}.html`
- Test: `journal/tests/dash/test_render.py`

**Interfaces:**
- Consumes: the `{{DATA}}` JSON blob and `{{CSRF}}` token injected by `server._render` (Task 6). Each page reads `JSON.parse(document.getElementById('data').textContent)`.
- Produces: no Python interfaces. `dash.js` exposes `window.DASH` with `post(path, payload)`, `renderLive(data)`, `startStepAway(seconds)`.

**Design tokens** — copy verbatim from `reports/build_risk_card.py` so the report and the dashboard share one palette.

> **Deviation from the spec, deliberate.** The spec said the report builders
> should import their tokens from `dash.css`. They cannot: `build_edge_report.py`
> and `build_risk_card.py` emit standalone HTML files meant to open from disk or
> be sent as a PNG, with no server to serve `/static/dash.css` — linking it would
> break them. The tokens are therefore duplicated, with a comment at the top of
> `dash.css` naming `reports/build_risk_card.py` as the origin and stating that a
> change to one must be mirrored in the other. `test_render.py::test_css_defines_both_themes`
> pins the two values most likely to drift.



```css
:root {
  --bg:#F4F7F5; --surf:#FFFFFF; --line:#DDE5E1; --ink:#12211D; --ink2:#3E524C;
  --mut:#6B7F79; --gain:#00A184; --loss:#C93B22; --ref:#6E6AD6; --zero:#E6ECE9;
  --warn:#B0821F;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,monospace;
  --sans:system-ui,-apple-system,"Segoe UI",sans-serif;
}
@media (prefers-color-scheme:dark) { :root {
  --bg:#0D1412; --surf:#141D1A; --line:#243330; --ink:#E6EFEB; --ink2:#B4C6C0;
  --mut:#7E938C; --zero:#1B2724;
}}
```

**Panels, by view** (the ids the layout table stores):
- preflight: `risk_budget`, `week`, `month`, `patterns`, `overrides`
- live: `pnl`, `counter`, `streak`, `entry`, `trades`
- review: `verdict`, `calendar`, `tilt`, `stop_sim`, `by_decision`, `by_symbol`, `session_strip`

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_render.py`:

```python
"""The rendered pages must carry their data and never leak the CSRF token
into a place a foreign page could read it."""
import json
import re

import pytest

from journal import db
from journal.dash import server


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


@pytest.mark.parametrize("page", ["preflight.html", "live.html",
                                  "review.html", "settings.html"])
def test_template_has_data_and_csrf_placeholders(page):
    text = (server.TEMPLATES / page).read_text()
    assert "{{DATA}}" in text, f"{page} must receive its view model"
    assert "{{CSRF}}" in text, f"{page} must receive the CSRF token"


@pytest.mark.parametrize("page", ["preflight.html", "live.html",
                                  "review.html", "settings.html"])
def test_template_loads_only_local_assets(page):
    """No CDN, no fonts, no telemetry — nothing about the P&L leaves the box."""
    text = (server.TEMPLATES / page).read_text()
    for url in re.findall(r'(?:href|src)="([^"]+)"', text):
        assert url.startswith("/static/"), f"{page} loads external asset {url}"


def test_rendered_data_is_valid_json(acct):
    html = server._render("preflight.html", {"day": "2026-08-10", "x": 1})
    blob = re.search(r'id="data"[^>]*>(.*?)</script>', html, re.S).group(1)
    assert json.loads(blob)["day"] == "2026-08-10"


def test_css_defines_both_themes():
    css = (server.STATIC / "dash.css").read_text()
    assert "--gain:#00A184" in css.replace(" ", "")
    assert "prefers-color-scheme:dark" in css.replace(" ", "")


def test_js_does_no_pnl_arithmetic():
    """The server computes, the browser displays. Presentation only."""
    js = (server.STATIC / "dash.js").read_text()
    for banned in ("total_pnl +", "total_pnl+", "streak +", "streak+"):
        assert banned not in js, f"dash.js computes state: {banned!r}"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_render.py -v`
Expected: FAIL — the placeholder templates have no `/static/` links and `dash.css` lacks the tokens.

- [ ] **Step 3: Write `dash.css`**

Create `journal/dash/static/dash.css` starting with the token block above, then:

```css
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font-family:var(--sans); }
header.top { display:flex; gap:1rem; align-items:center; padding:.75rem 1.25rem;
  border-bottom:1px solid var(--line); background:var(--surf); }
header.top nav a { color:var(--ink2); text-decoration:none; margin-right:1rem; }
header.top nav a.on { color:var(--ink); font-weight:600; }
.banner { padding:.5rem 1.25rem; background:var(--warn); color:#fff; font-size:.85rem; }
main { padding:1.25rem; display:grid; gap:1rem;
  grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); }
.panel { background:var(--surf); border:1px solid var(--line);
  border-radius:10px; padding:1rem; }
.panel h2 { margin:0 0 .5rem; font-size:.7rem; letter-spacing:.08em;
  text-transform:uppercase; color:var(--mut); font-weight:600; }
.num { font-family:var(--mono); font-variant-numeric:tabular-nums; }
.big { font-size:2.5rem; font-weight:700; }
.gain { color:var(--gain); } .loss { color:var(--loss); }
.state-ok    { border-color:var(--line); }
.state-warn  { border-color:var(--warn); box-shadow:0 0 0 2px var(--warn) inset; }
.state-lock  { border-color:var(--loss); box-shadow:0 0 0 3px var(--loss) inset; }
table { width:100%; border-collapse:collapse; font-family:var(--mono); font-size:.85rem; }
td, th { padding:.35rem .5rem; border-bottom:1px solid var(--line); text-align:left; }
tr.synced td { color:var(--mut); }
button { font:inherit; padding:.45rem .8rem; border-radius:6px;
  border:1px solid var(--line); background:var(--surf); color:var(--ink); cursor:pointer; }
button.danger { border-color:var(--loss); color:var(--loss); }
input, select, textarea { font:inherit; padding:.4rem; border-radius:6px;
  border:1px solid var(--line); background:var(--bg); color:var(--ink); }
.hidden { display:none; }
```

- [ ] **Step 4: Write `dash.js`**

Create `journal/dash/static/dash.js`. It formats server values and runs presentation-only behavior — no P&L, streak, or rule evaluation:

```javascript
const DATA = JSON.parse(document.getElementById('data').textContent);
const CSRF = document.querySelector('meta[name="csrf"]').content;

async function post(path, payload) {
  const res = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': CSRF},
    body: JSON.stringify(payload || {})
  });
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || 'request failed');
  return body;
}

const money = n => (n < 0 ? '-' : '+') + '$' + Math.abs(n).toFixed(2);
const cls = n => (n < 0 ? 'loss' : 'gain');

function renderLive(data) {
  const s = data.state;
  document.querySelector('#pnl .big').textContent = money(s.total_pnl);
  document.querySelector('#pnl .big').className = 'big num ' + cls(s.total_pnl);
  document.querySelector('#counter .big').textContent = s.decision_count;
  document.querySelector('#streak .big').textContent = s.streak;

  const shell = document.querySelector('main');
  shell.dataset.locked = s.locked ? '1' : '0';
  document.querySelector('#lockout').classList.toggle('hidden', !s.locked);
  document.querySelector('#lock-rule').textContent = s.lock_rule || '';

  const advisory = document.querySelector('#advisory');
  advisory.textContent = s.advisories.map(a => ({
    consec_losses: 'Two losers in a row. Step away — take 15. Not a stop, a pause.',
    max_trades: 'Past 8 decisions. Expectancy from here has been negative.',
    daily_stop_soft: 'Soft stop reached. Reassess before the next entry.'
  }[a] || a)).join('  ·  ');
  advisory.classList.toggle('hidden', s.advisories.length === 0);

  const tbody = document.querySelector('#trades tbody');
  tbody.innerHTML = '';
  data.trades.forEach((t, i) => {
    const tr = document.createElement('tr');
    if (t.synced) tr.className = 'synced';
    tr.innerHTML = `<td>${i + 1}</td><td>${t.symbol}</td><td>${t.side}</td>` +
      `<td class="${cls(t.pnl)}">${money(t.pnl)}</td>` +
      `<td>${t.synced ? 'synced' : '<button data-edit="' + t.id + '">edit</button>' +
        '<button class="danger" data-del="' + t.id + '">×</button>'}</td>`;
    tbody.appendChild(tr);
  });
}

function startStepAway(seconds) {
  const el = document.querySelector('#stepaway');
  let left = seconds;
  el.classList.remove('hidden');
  const tick = () => {
    const m = String(Math.floor(left / 60)).padStart(2, '0');
    const s = String(left % 60).padStart(2, '0');
    el.textContent = `step away — ${m}:${s}`;
    if (left-- <= 0) { clearInterval(id); el.textContent = 'clear. one setup, then reassess.'; }
  };
  tick();
  const id = setInterval(tick, 1000);
}

window.DASH = {post, renderLive, startStepAway, DATA, money, cls};
```

- [ ] **Step 5: Write the four templates**

Create `journal/dash/templates/live.html` (the others follow the same shell — header, banner, `<main>` of panels, the data blob, and the two `/static/` links):

```html
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Live — trading journal</title>
  <link rel="stylesheet" href="/static/dash.css">
  <meta name="csrf" content="{{CSRF}}">
</head>
<body>
  <header class="top">
    <strong>journal</strong>
    <nav><a href="/">preflight</a><a href="/live" class="on">live</a>
         <a href="/review">review</a><a href="/settings">settings</a></nav>
    <span id="acct" class="num"></span>
  </header>
  <div id="unreconciled" class="banner hidden">
    This account has never been reconciled against the broker. Numbers are unverified.
  </div>
  <div id="advisory" class="banner hidden"></div>
  <main data-locked="0">
    <section class="panel" id="pnl"><h2>day P&amp;L</h2><div class="big num"></div></section>
    <section class="panel" id="counter"><h2>decisions</h2><div class="big num"></div></section>
    <section class="panel" id="streak"><h2>losing streak</h2><div class="big num"></div>
      <div id="stepaway" class="num hidden"></div></section>
    <section class="panel" id="entry"><h2>quick entry</h2>
      <form id="quick">
        <input name="symbol" placeholder="SPY" maxlength="8" required>
        <select name="side"><option value="call">call</option><option value="put">put</option></select>
        <input name="pnl" type="number" step="0.01" placeholder="-25" required>
        <button type="submit">log</button>
      </form>
    </section>
    <section class="panel" id="lockout" class="hidden"><h2>locked — <span id="lock-rule"></span></h2>
      <p>Day P&amp;L reached the hard stop. This is the -$854 circuit breaker.</p>
      <textarea id="reason" rows="3" placeholder="why are you overriding?"></textarea>
      <button class="danger" id="override">override anyway</button>
    </section>
    <section class="panel" id="trades"><h2>today</h2>
      <table><thead><tr><th>#</th><th>sym</th><th>side</th><th>P&amp;L</th><th></th></tr></thead>
      <tbody></tbody></table></section>
  </main>
  <script id="data" type="application/json">{{DATA}}</script>
  <script src="/static/dash.js"></script>
  <script>
    DASH.renderLive(DASH.DATA);
    document.querySelector('#quick').addEventListener('submit', async e => {
      e.preventDefault();
      const f = new FormData(e.target);
      try {
        const r = await DASH.post('/api/trade', {
          symbol: f.get('symbol'), side: f.get('side'), pnl: parseFloat(f.get('pnl'))
        });
        DASH.renderLive(r);
        e.target.reset();
        if (r.state.advisories.includes('consec_losses')) DASH.startStepAway(900);
      } catch (err) { alert(err.message); }
    });
    document.querySelector('#override').addEventListener('click', async () => {
      const reason = document.querySelector('#reason').value.trim();
      if (!reason) { alert('type a reason — it goes in your review'); return; }
      DASH.renderLive(await DASH.post('/api/override', {reason}));
    });
    document.querySelector('#trades').addEventListener('click', async e => {
      const del = e.target.dataset.del;
      if (del) { DASH.renderLive(await DASH.post(`/api/trade/${del}/delete`, {})); return; }
      const edit = e.target.dataset.edit;
      if (!edit) return;
      const row = e.target.closest('tr');
      const t = DASH.DATA.trades.find(x => String(x.id) === edit)
             || {symbol: row.children[1].textContent, side: row.children[2].textContent};
      const pnl = prompt('new P&L for ' + t.symbol, '');
      if (pnl === null) return;
      try {
        DASH.renderLive(await DASH.post(`/api/trade/${edit}`, {
          symbol: t.symbol, side: t.side, pnl: parseFloat(pnl)
        }));
      } catch (err) { alert(err.message); }
    });
  </script>
</body>
</html>
```

Create `preflight.html`, `review.html` and `settings.html` on the same shell — same `<header class="top">`, same `#unreconciled` banner, same two `/static/` links, same `{{DATA}}` / `{{CSRF}}` placeholders. Each has one `<section class="panel" id="...">` per panel id listed above, and an inline script that fills them from `DASH.DATA`. The exact field for each panel:

| Template | Panel id | Fills from |
|---|---|---|
| preflight | `risk_budget` | `DATA.risk_budget.buying_power`, `.risk_per_trade`, `.contract_size`, `.max_concurrent` |
| preflight | `week` | `DATA.week.pnl` vs `.target`, `.days_left` |
| preflight | `month` | `DATA.month.pnl` vs `.target` |
| preflight | `patterns` | `DATA.patterns` — one `<li>` per string |
| preflight | `overrides` | `DATA.overrides.count` and `.avg_session_pnl` |
| review | `verdict` | `DATA.report.baseline` — `win_rate`, `payoff`, `edge_pp`, `p_edge_pos` |
| review | `calendar` | `DATA.daily` — one cell per day, `DASH.cls()` for color |
| review | `tilt` | `DATA.report.tilt` |
| review | `stop_sim` | `DATA.report.loss_cap` |
| review | `by_decision` | `DATA.report.sequence` |
| review | `by_symbol` | `DATA.report.symbols` |
| review | `session_strip` | `DATA.session_strip` — same row markup as the live trades table |
| settings | rules tab | `DATA.values`, `DATA.defaults`, `DATA.overrides` — one labelled input per key, posting to `/api/settings` |
| settings | accounts tab | `DATA.header.accounts` — a radio per account posting to `/api/account` |
| settings | data tab | `DATA.header.reconciled_through`, plus a button posting to `/api/sync` |

Every page also runs, on load: `document.querySelector('#unreconciled').classList.toggle('hidden', !!DASH.DATA.header.reconciled_through)`.

All numbers are printed with `DASH.money()` and colored with `DASH.cls()`. No page recomputes a total.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_render.py journal/tests/dash/test_server.py -v`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
cd ~/AiAgent/journal
git add dash/static dash/templates tests/dash/test_render.py
git commit -m "dash: templates, shared design tokens, front end

Palette copied from build_risk_card.py so the report and dashboard cannot
drift. Page data ships as one JSON blob rendered by JS, so no user text is
interpolated into HTML. Assets are local only — no CDN, no fonts, no telemetry."
```

---

## Task 8: Panel layout — show, hide, reorder

**Files:**
- Modify: `journal/dash/views.py` (add `layout()`, include it in each view model)
- Modify: `journal/dash/templates/settings.html` (panels tab)
- Test: `journal/tests/dash/test_layout.py`

**Interfaces:**
- Consumes: `dash_layout` table (Task 1), `/api/layout` route (Task 6).
- Produces:
  - `views.PANELS: dict[str, list[str]]` — the canonical panel ids per view, in default order.
  - `views.layout(view: str, account=None) -> list[dict]` — `[{"panel": str, "visible": bool}]`, defaults applied for any panel with no stored row, unknown stored panels dropped.

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_layout.py`:

```python
import pytest

from journal import db
from journal.dash import views


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


def test_defaults_show_every_panel(acct):
    lay = views.layout("live", acct)
    assert [p["panel"] for p in lay] == views.PANELS["live"]
    assert all(p["visible"] for p in lay)


def test_hidden_panel_is_respected(acct):
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','streak',0,0)")
    lay = {p["panel"]: p["visible"] for p in views.layout("live", acct)}
    assert lay["streak"] is False
    assert lay["pnl"] is True


def test_stored_order_wins(acct):
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','trades',1,0)")
    assert views.layout("live", acct)[0]["panel"] == "trades"


def test_unknown_stored_panel_is_ignored(acct):
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','bogus',1,0)")
    assert "bogus" not in [p["panel"] for p in views.layout("live", acct)]


def test_unknown_view_raises(acct):
    with pytest.raises(KeyError):
        views.layout("nope", acct)


@pytest.mark.parametrize("view", ["preflight", "live", "review"])
def test_every_view_model_carries_its_layout(acct, view):
    v = getattr(views, view)(account=acct, day="2026-08-10")
    assert [p["panel"] for p in v["layout"]] == views.PANELS[view]
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_layout.py -v`
Expected: FAIL — `AttributeError: module 'journal.dash.views' has no attribute 'PANELS'`

- [ ] **Step 3: Add `PANELS` and `layout()` to `views.py`**

```python
PANELS = {
    "preflight": ["risk_budget", "week", "month", "patterns", "overrides"],
    "live":      ["pnl", "counter", "streak", "entry", "trades"],
    "review":    ["verdict", "calendar", "tilt", "stop_sim",
                  "by_decision", "by_symbol", "session_strip"],
}


def layout(view, account=None):
    """Panel order and visibility. Defaults applied, unknown panels dropped."""
    known = PANELS[view]                      # KeyError on an unknown view
    with db.connect(account) as conn:
        rows = conn.execute(
            "SELECT panel, visible, sort_order FROM dash_layout WHERE view=? "
            "ORDER BY sort_order", (view,)
        ).fetchall()
    stored = {r["panel"]: (bool(r["visible"]), r["sort_order"])
              for r in rows if r["panel"] in known}
    return sorted(
        ({"panel": p, "visible": stored.get(p, (True, 0))[0]} for p in known),
        key=lambda d: stored.get(d["panel"], (True, known.index(d["panel"]) + 1000))[1],
    )
```

Then add `"layout": layout("preflight", account)` to the `preflight()` return, `layout("live", account)` to `live()`, and `layout("review", account)` to `review()`.

- [ ] **Step 4: Add the panels tab to `settings.html`**

Inside the settings page, a section that reads `DASH.DATA.layouts` and renders one checkbox row per panel per view, with up/down buttons, posting to `/api/layout`:

```html
<section class="panel" id="panels-tab">
  <h2>panels</h2>
  <div id="panel-lists"></div>
</section>
<script>
  const lists = document.querySelector('#panel-lists');
  Object.entries(DASH.DATA.layouts).forEach(([view, panels]) => {
    const box = document.createElement('div');
    box.innerHTML = `<h3>${view}</h3>`;
    panels.forEach(p => {
      const row = document.createElement('label');
      row.innerHTML = `<input type="checkbox" ${p.visible ? 'checked' : ''}
        data-view="${view}" data-panel="${p.panel}"> ${p.panel}
        <button data-up="${view}:${p.panel}">↑</button>`;
      box.appendChild(row);
    });
    lists.appendChild(box);
  });
  lists.addEventListener('change', async e => {
    const view = e.target.dataset.view;
    const panels = [...lists.querySelectorAll(`[data-view="${view}"]`)]
      .map(i => ({panel: i.dataset.panel, visible: i.checked}));
    await DASH.post('/api/layout', {view, panels});
  });
</script>
```

Add `"layouts": {v: layout(v, self.account) for v in views.PANELS}` to the settings context in `server.do_GET`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/ -v`
Expected: PASS, all tests.

- [ ] **Step 6: Commit**

```bash
cd ~/AiAgent/journal
git add dash/views.py dash/templates/settings.html tests/dash/test_layout.py
git commit -m "dash: per-view panel visibility and order"
```

---

## Task 9: The `j dash` command

**Files:**
- Modify: `journal/cli.py` (add the command near the other `@cli.command()` definitions)
- Test: `journal/tests/dash/test_cli_dash.py`

**Interfaces:**
- Consumes: `server.make_server`, `server.free_port`, `server.enforce_token_permissions` (Task 6); `db.resolve_registered` (existing).
- Produces: the `dash` CLI command. Flags: `--port/-P` (default 8765), `--no-open`.

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_cli_dash.py`:

```python
from click.testing import CliRunner

from journal import cli


def test_dash_command_is_registered():
    assert "dash" in cli.cli.commands


def test_dash_help_documents_the_flags():
    out = CliRunner().invoke(cli.cli, ["dash", "--help"]).output
    assert "--port" in out and "--no-open" in out


def test_dash_reports_the_bound_url(monkeypatch):
    """It must print a 127.0.0.1 URL — never 0.0.0.0 or a LAN address."""
    class FakeServer:
        server_port = 8765
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    monkeypatch.setattr(cli.dash_server, "make_server", lambda a, p: FakeServer())
    monkeypatch.setattr(cli.dash_server, "free_port", lambda p: p)
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: None)
    out = CliRunner().invoke(cli.cli, ["dash", "--no-open"]).output
    assert "127.0.0.1:8765" in out
    assert "0.0.0.0" not in out
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_cli_dash.py -v`
Expected: FAIL — `assert 'dash' in cli.cli.commands`

- [ ] **Step 3: Add the command**

At the top of `journal/cli.py`, alongside the existing imports:

```python
import webbrowser

from .dash import server as dash_server
```

Then, next to the other commands:

```python
@cli.command()
@click.option("--port", "-P", default=8765, help="Port on 127.0.0.1 (default 8765)")
@click.option("--no-open", "no_open", is_flag=True, default=False,
              help="Don't open a browser")
def dash(port, no_open):
    """Open the visual dashboard — preflight, live and review."""
    account = db.get_active_account()
    try:
        dash_server.enforce_token_permissions()
    except PermissionError as exc:
        p("Refusing to start: cannot secure ~/.tokens", "red")
        p(str(exc), "dim")
        return

    chosen = dash_server.free_port(port)
    if chosen != port:
        p(f"Port {port} busy — using {chosen}", "yellow")
    httpd = dash_server.make_server(account, chosen)
    url = f"http://127.0.0.1:{chosen}"

    p(f"Dashboard on {url}  (loopback only — not reachable from your network)", "green")
    p("Ctrl-C to stop.", "dim")
    if not no_open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        p("\nStopped.", "dim")
    finally:
        httpd.server_close()
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_cli_dash.py -v`
Expected: PASS, 3 tests.

- [ ] **Step 5: Commit**

```bash
cd ~/AiAgent/journal
git add cli.py tests/dash/test_cli_dash.py
git commit -m "cli: j dash — start the dashboard on loopback"
```

---

## Task 10: Wire sync into the dashboard, and the accounts tab

Completes `/api/sync` (501 in Task 6) and the accounts tab.

**Files:**
- Modify: `journal/dash/server.py` (`/api/sync`, `/api/account`)
- Modify: `journal/dash/templates/settings.html` (accounts + data tabs)
- Test: `journal/tests/dash/test_sync_route.py`

**Interfaces:**
- Consumes: the existing sync entry point in `journal/ingest.py`; `db.load_registry`, `db.register_account`, `db.set_account_nickname`, `db.set_graded_account`.
- Produces: `/api/sync` returning `{"reconciliation": {...}}` or a 502 carrying the broker's real message; `/api/account` switching the active account and returning the new header.

- [ ] **Step 1: Write the failing test**

Create `journal/tests/dash/test_sync_route.py`:

```python
import json
import threading
import urllib.error
import urllib.request

import pytest

from journal import db, rh_auth
from journal.dash import server


@pytest.fixture
def live_server(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    httpd = server.make_server("999999999", server.free_port(8899))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd, f"http://127.0.0.1:{httpd.server_port}", monkeypatch
    httpd.shutdown()


def post(base, path, payload):
    req = urllib.request.Request(
        base + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "X-CSRF-Token": server.CSRF_TOKEN, "Origin": base},
        method="POST")
    return urllib.request.urlopen(req, timeout=5)


def test_expired_session_surfaces_the_real_broker_message(live_server):
    _, base, monkeypatch = live_server

    def boom(*a, **k):
        raise rh_auth.RHLoginError("HTTP 401: token expired", status=401, body="{}")

    monkeypatch.setattr(server, "run_sync", boom)
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/sync", {})
    assert e.value.code == 502
    assert "token expired" in e.value.read().decode()


def test_successful_sync_returns_the_reconciliation(live_server):
    _, base, monkeypatch = live_server
    monkeypatch.setattr(server, "run_sync",
                        lambda account: {"orders": 501, "legs": 501,
                                         "matched": 280, "total": 3464.0})
    body = json.loads(post(base, "/api/sync", {}).read())
    assert body["reconciliation"]["legs"] == 501


def test_sync_never_returns_a_token(live_server):
    _, base, monkeypatch = live_server
    monkeypatch.setattr(server, "run_sync",
                        lambda account: {"orders": 1, "legs": 1,
                                         "access_token": "SECRET", "total": 0.0})
    body = post(base, "/api/sync", {}).read().decode()
    assert "SECRET" not in body, "sync response leaked a credential"


def test_account_switch_changes_the_header(live_server):
    _, base, _ = live_server
    db.register_account("888888888", "other")
    db.init_db("888888888")
    body = json.loads(post(base, "/api/account", {"account": "888888888"}).read())
    assert body["account"] == "888888888"


def test_account_switch_rejects_an_unregistered_account(live_server):
    _, base, _ = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/account", {"account": "000000000"})
    assert e.value.code == 400
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/test_sync_route.py -v`
Expected: FAIL — `AttributeError: module 'journal.dash.server' has no attribute 'run_sync'`

- [ ] **Step 3: Implement `run_sync` and tighten the two routes**

In `journal/dash/server.py`, add near the imports:

```python
from .. import rh_auth

# Allowlist of keys that may cross into the browser. The sync internals carry
# session material; nothing outside this set is ever serialised.
RECON_KEYS = ("orders", "legs", "matched", "expired", "still_open", "total")


def run_sync(account):
    """Run the existing verified sync. Split out so tests can substitute it."""
    from .. import ingest
    return ingest.sync_account(account)
```

> **Implementer note:** confirm the exact callable in `journal/ingest.py` before
> writing this — the sync entry point used by `cli.sync` is the one to call, and
> it must be invoked in its non-interactive form. If it only exists inline in
> `cli.sync`, extract it to `ingest.sync_account(account) -> dict` as part of
> this task and have `cli.sync` call the extracted function, so the CLI and the
> dashboard share one code path.

Replace the `/api/sync` branch:

```python
elif path == "/api/sync":
    try:
        raw = run_sync(self.account)
    except rh_auth.RHLoginError as exc:
        return self._error(502, str(exc))
    recon = {k: raw[k] for k in RECON_KEYS if k in raw}
    return self._json(200, {"reconciliation": recon})
```

Replace the `/api/account` branch:

```python
elif path == "/api/account":
    target = str(body.get("account", ""))
    if target not in db.load_registry():
        return self._error(400, "unknown account")
    Handler.account = target
    db.set_active_account(target)
    return self._json(200, views.header(target))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd ~/AiAgent && python3 -m pytest journal/tests/dash/ -v`
Expected: PASS, all tests across the suite.

- [ ] **Step 5: Commit**

```bash
cd ~/AiAgent/journal
git add dash/server.py dash/templates/settings.html tests/dash/test_sync_route.py
git commit -m "dash: sync route and account switching

Sync responses are built from an allowlist so session material can never reach
the browser. A login failure surfaces Robinhood's real status and message as a
502 rather than a bare KeyError."
```

---

## Task 11: Full-suite verification and manual walkthrough

No new behavior. This task proves the whole thing works against the real ledger before it is called done.

**Files:** none created or modified.

- [ ] **Step 1: Run the entire test suite**

Run: `cd ~/AiAgent && python3 -m pytest journal/ -v`
Expected: PASS. No test may have touched a real account DB — confirm `journal.db`, `journal-longterm.db` and `journal-roth.db` are unmodified:

Run: `cd ~/AiAgent/journal && git status --porcelain *.db`
Expected: no output.

- [ ] **Step 2: Confirm the CLI is unregressed**

Run: `cd ~/AiAgent && python3 -m journal.cli -A longterm history 2>&1 | tail -8`
Expected: 30-day total still `$-404.00`, 14 sessions.

Run: `cd ~/AiAgent && python3 -m journal.cli -A longterm quant 2>&1 | head -8`
Expected: win rate 56.4%, edge +12.1pp.

- [ ] **Step 3: Manual walkthrough**

Start it: `cd ~/AiAgent && python3 -m journal.cli -A longterm dash`

Then, in the browser, confirm each in order:

1. Preflight loads; the risk budget shows $639 of buying power, not $24k.
2. No daily target appears anywhere on any view.
3. `/live` — log a losing trade of -$80. A per-trade cap warning appears (worse than -$50). The day is **not** locked.
4. Log a second loser. The streak reads 2, the advisory says *step away*, the timer starts, and the day is **still not locked** — this is the rule the simulation supports.
5. Log losers until day P&L passes -$200. The page locks and names `DAILY_STOP_HARD`.
6. Try to override with an empty reason — refused. Type a reason and override; the page unlocks.
7. Reload the page. The state is identical — the lockout and counters survived, because they come from rows and not browser memory.
8. Delete the manual trades you just created (each row's × button), and confirm the day returns to its synced state.
9. `/review` — the session strip for 2026-08-06 shows the five consecutive SPY losers as a chain.
10. `/settings` — change `PER_TRADE_CAP` to -$40, return to `/live`, confirm the warning threshold moved. Change it back to -$50.
11. Hide a panel; reload; it stays hidden.
12. Switch accounts in the header; numbers change and the un-reconciled banner behaves correctly.

- [ ] **Step 4: Confirm the security posture by hand**

```bash
# Must refuse — the server is loopback-only.
curl -s -m 3 "http://$(ipconfig getifaddr en0):8765/" || echo "correctly unreachable on LAN"

# Must return 403 — no CSRF token.
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/api/trade \
  -H 'Origin: http://127.0.0.1:8765' -d '{}'

# Must return 403 — foreign origin.
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/api/trade \
  -H "X-CSRF-Token: $(grep -o 'content="[^"]*"' <(curl -s http://127.0.0.1:8765/) | head -1)" \
  -H 'Origin: http://evil.example' -d '{}'

# Token permissions.
ls -la ~/.tokens/
```

Expected: unreachable on LAN, `403`, `403`, and `drwx------` / `-rw-------`.

- [ ] **Step 5: Commit the verification record**

```bash
cd ~/AiAgent/journal
git commit --allow-empty -m "verify: dashboard suite green, CLI unregressed, walkthrough passed

Confirmed by hand: loopback-only, CSRF and origin enforced, two losers advise
rather than lock, hard lock fires at -\$200, lockout survives a page reload."
```

---

## Deferred

Productization — multi-user auth, hosting, other users' broker connections,
billing — is out of scope and gets its own spec cycle. The engine (`quant`,
`rules`, `store`, `session`, verified sync) is stack-agnostic and carries over;
only templates and CSS would be rebuilt.
