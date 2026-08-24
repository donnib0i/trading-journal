"""Database layer — SQLite, no ORM, just clean SQL."""

import sqlite3
import json
import os
from contextlib import contextmanager
from pathlib import Path
from datetime import date, datetime
from typing import Optional

# JOURNAL_DB_DIR points the whole journal — registry and every account
# database — at another directory. It exists so a checkout other than the one
# holding your ledger (a worktree, a branch under test) can be run against
# real data without copying database files around and risking two divergent
# copies of the truth. Unset, everything lives beside this file as before.
DB_PATH = Path(os.environ.get("JOURNAL_DB_DIR") or Path(__file__).parent) / "journal.db"

# ── multi-account registry ────────────────────────────────────────────────────
# Each Robinhood account gets its OWN database file. The journal's stats, tilt
# and pattern detectors all assume one trader, one strategy, one book — pooling
# a $650 0DTE account with a $24k long-term account would make every number
# meaningless. Separate files also mean syncing one account can never destroy
# another, which the old single-DB + wipe-on-switch design could and did.

def _db_dir() -> Path:
    """All account DBs and the registry live beside the active DB file."""
    return DB_PATH.parent


def _registry_path() -> Path:
    return _db_dir() / "accounts.json"


def _legacy_db() -> Path:
    return _db_dir() / "journal.db"


def load_registry() -> dict:
    """
    {account_number: {"nickname": str, "db": filename, "graded": bool}}

    Seeded on first read from the legacy single-account DB so an existing
    journal keeps working and keeps its file.
    """
    registry = _registry_path()
    if registry.exists():
        try:
            return json.loads(registry.read_text())
        except (ValueError, OSError):
            pass

    reg = {}
    legacy = _legacy_db()
    if legacy.exists():
        try:
            conn = sqlite3.connect(legacy, timeout=10)
            conn.row_factory = sqlite3.Row
            rows = dict(
                (r["key"], r["value"])
                for r in conn.execute("select key, value from meta")
            )
            conn.close()
            nicknames = json.loads(rows.get("account_nicknames") or "{}")
            graded = rows.get("graded_account") or ""
            for number, nick in nicknames.items():
                reg[number] = {
                    "nickname": nick,
                    "db": legacy.name,   # keep existing data where it is
                    "graded": number == graded,
                }
        except (sqlite3.Error, ValueError, OSError):
            reg = {}
    if reg:
        save_registry(reg)
    return reg


def save_registry(reg: dict) -> None:
    _registry_path().write_text(json.dumps(reg, indent=2, sort_keys=True))


def _slug(nickname: str) -> str:
    keep = "".join(c if c.isalnum() else "-" for c in (nickname or "").lower())
    return "-".join(filter(None, keep.split("-"))) or "account"


def register_account(number: str, nickname: str, graded: bool = False) -> dict:
    """Add or update an account in the registry. Never moves an existing db file."""
    reg = load_registry()
    entry = reg.get(number, {})
    entry["nickname"] = nickname
    entry.setdefault("db", f"journal-{_slug(nickname)}.db")
    entry["graded"] = graded
    reg[number] = entry
    save_registry(reg)
    return entry


def resolve_registered(selector: str) -> Optional[str]:
    """Account number from a nickname or a number tail. None if no match."""
    if not selector:
        return None
    sel = str(selector).strip().lower().lstrip("#.…")
    for number, entry in load_registry().items():
        if (entry.get("nickname") or "").lower() == sel:
            return number
        if number.lower() == sel or number.endswith(sel):
            return number
    return None


def set_account_login(number: str, profile: Optional[str]) -> None:
    """Record which Robinhood login reaches this account (None = primary)."""
    reg = load_registry()
    entry = reg.setdefault(number, {"nickname": number[-4:],
                                    "db": f"journal-{number[-4:]}.db",
                                    "graded": False})
    entry["login"] = profile or ""
    save_registry(reg)


def get_account_login(number: str) -> Optional[str]:
    return (load_registry().get(number, {}).get("login") or "") or None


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
    # A registry entry (db_path_for) does not guarantee the file has been
    # initialised — an account can be registered without ever having been
    # activate()d, e.g. a second account added to accounts.json that hasn't
    # been synced yet. Detect that case *before* opening the connection:
    # sqlite3.connect() itself creates the file, so checking existence
    # afterwards would always say "not new". A zero-byte file counts as
    # new too — a previously aborted attempt can leave one on disk with
    # no tables.
    first_time = not path.exists() or path.stat().st_size == 0
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        if first_time:
            # Every statement in _SCHEMA_SQL is CREATE TABLE IF NOT EXISTS,
            # but we still only pay for it once per file — running it on
            # every connection would put a write-lock/commit boundary on
            # every read-only call through get_conn(), including tight
            # loops like add_trade() during a sync.
            conn.executescript(_SCHEMA_SQL)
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


def active_db_name() -> str:
    return DB_PATH.name


def current_account() -> Optional[str]:
    """The account number whose database is currently active.

    Derived from DB_PATH rather than from a meta key, so it always reflects
    what activate() actually did — including the -A flag on this invocation.
    The `active_account` meta key is written only by the dashboard's own
    switcher and does not track the CLI flag.
    """
    name = DB_PATH.name
    for number, entry in load_registry().items():
        if entry.get("db") == name:
            return number
    return None


def init_db(account_number: Optional[str] = None) -> None:
    with connect(account_number) as conn:
        conn.executescript(_SCHEMA_SQL)


def ensure_schema(account_number: Optional[str] = None) -> None:
    """Bring an existing database up to the current schema.

    connect() only runs _SCHEMA_SQL when it creates the file, so a database
    written before a table existed never grows it. Every statement is CREATE
    TABLE IF NOT EXISTS, so this is safe to call on any file — but it takes a
    write lock, so call it once at startup, not per request.
    """
    init_db(account_number)


_SCHEMA_SQL = """
        CREATE TABLE IF NOT EXISTS sessions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            date        TEXT NOT NULL UNIQUE,          -- YYYY-MM-DD
            total_pnl   REAL NOT NULL DEFAULT 0,
            trade_count INTEGER NOT NULL DEFAULT 0,
            target_hit  INTEGER DEFAULT 0,             -- 1 if +$50 reached
            stopped_correctly INTEGER DEFAULT 0,       -- 1 if stopped at/after target
            hard_stop_triggered INTEGER DEFAULT 0,     -- 1 if hit -$50
            hard_stop_honored INTEGER DEFAULT 0,       -- 1 if stopped at -$50
            notes       TEXT DEFAULT '',
            created_at  TEXT DEFAULT (datetime('now')),
            updated_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS trades (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  INTEGER NOT NULL REFERENCES sessions(id),
            symbol      TEXT NOT NULL,                 -- SPX, QQQ, etc.
            side        TEXT NOT NULL,                 -- call, put
            pnl         REAL NOT NULL,
            entry_time  TEXT,                          -- HH:MM
            exit_time   TEXT,                          -- HH:MM
            trade_num   INTEGER,                       -- trade # within session
            notes       TEXT DEFAULT '',
            created_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS violations (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  INTEGER NOT NULL REFERENCES sessions(id),
            date        TEXT NOT NULL,
            rule        TEXT NOT NULL,
            description TEXT NOT NULL,
            severity    TEXT NOT NULL DEFAULT 'high',  -- low, medium, high, critical
            created_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS patterns (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern_key TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL,
            occurrences INTEGER DEFAULT 1,
            session_dates TEXT DEFAULT '[]',           -- JSON list of dates
            last_seen   TEXT,
            active      INTEGER DEFAULT 1,
            created_at  TEXT DEFAULT (datetime('now')),
            updated_at  TEXT DEFAULT (datetime('now'))
        );

        -- Key-value store, scoped to THIS account's database file. Holds the
        -- account number this file represents, its nickname, grading flag and
        -- broker-reconciliation state. Cross-account routing lives in
        -- accounts.json — see the registry helpers at the top of this module.
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        );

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

        -- Your own note on a trade: the setup, what you saw, why you took it.
        -- Deliberately NOT trades.notes — that column carries provenance
        -- ("order:…" marks a broker-synced fill, which is_synced() keys on),
        -- so writing a human note there would make a synced trade look
        -- manual and hand-editable.
        CREATE TABLE IF NOT EXISTS trade_notes (
            trade_id   INTEGER PRIMARY KEY REFERENCES trades(id),
            note       TEXT NOT NULL DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now'))
        );

        -- One end-of-day writeup per session date.
        CREATE TABLE IF NOT EXISTS reflections (
            date       TEXT PRIMARY KEY,
            text       TEXT NOT NULL DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now'))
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
        """


# ── Meta / account ops ───────────────────────────────────────────────────────

def get_meta(key: str, default=None):
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_meta(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


def _last_account_path() -> Path:
    return _db_dir() / "last_account"


def set_last_account(number: str) -> None:
    """Remember which account the next bare command should reopen.

    Deliberately a file beside the registry, not a meta row: meta lives inside
    one account's database, and this is a fact about the journal as a whole.
    Writing it with set_meta() after activate() put it in the account that was
    just opened, where the next process — reading from the default database —
    never looked, so `j -A longterm` silently failed to stick.
    """
    _last_account_path().write_text(str(number).strip())


def get_last_account() -> Optional[str]:
    """The remembered account, or None if unset or no longer registered."""
    path = _last_account_path()
    try:
        number = path.read_text().strip()
    except OSError:
        return None
    return number if number in load_registry() else None


def get_active_account() -> Optional[str]:
    return get_meta("active_account", None)


def set_active_account(account_number: str) -> None:
    set_meta("active_account", account_number)


def get_graded_account() -> Optional[str]:
    return get_meta("graded_account", None)


def set_graded_account(account_number: str) -> None:
    set_meta("graded_account", account_number)


def get_account_nicknames() -> dict:
    raw = get_meta("account_nicknames", "{}")
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return {}


def set_account_nickname(account_number: str, nickname: str) -> None:
    nicks = get_account_nicknames()
    nicks[account_number] = nickname
    set_meta("account_nicknames", json.dumps(nicks))


def wipe_all_trade_data() -> None:
    """
    Delete ALL trade data (sessions, trades, violations, patterns) — used when
    switching the active account. Does NOT touch the `meta` table, so nicknames
    and account settings survive the switch.
    """
    with get_conn() as conn:
        conn.execute("DELETE FROM violations")
        conn.execute("DELETE FROM trades")
        conn.execute("DELETE FROM patterns")
        conn.execute("DELETE FROM sessions")


# ── Session ops ──────────────────────────────────────────────────────────────

def upsert_session(
    day: str,
    total_pnl: float,
    trade_count: int,
    target_hit: bool = False,
    stopped_correctly: bool = False,
    hard_stop_triggered: bool = False,
    hard_stop_honored: bool = False,
    notes: str = "",
) -> int:
    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM sessions WHERE date=?", (day,)).fetchone()
        if existing:
            conn.execute("""
                UPDATE sessions SET
                    total_pnl=?, trade_count=?, target_hit=?,
                    stopped_correctly=?, hard_stop_triggered=?,
                    hard_stop_honored=?, notes=?,
                    updated_at=datetime('now')
                WHERE date=?
            """, (total_pnl, trade_count, int(target_hit),
                  int(stopped_correctly), int(hard_stop_triggered),
                  int(hard_stop_honored), notes, day))
            return existing["id"]
        else:
            cur = conn.execute("""
                INSERT INTO sessions
                    (date, total_pnl, trade_count, target_hit,
                     stopped_correctly, hard_stop_triggered, hard_stop_honored, notes)
                VALUES (?,?,?,?,?,?,?,?)
            """, (day, total_pnl, trade_count, int(target_hit),
                  int(stopped_correctly), int(hard_stop_triggered),
                  int(hard_stop_honored), notes))
            return cur.lastrowid


def get_session(day: str) -> Optional[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM sessions WHERE date=?", (day,)).fetchone()


def get_sessions(limit: int = 30, account=None, traded_only: bool = False) -> list:
    """Recent sessions, newest first.

    traded_only drops rows with no trades. A sync can leave an empty session
    behind, and to anything that scores behaviour — history, patterns, the
    review's recent-days list — a day you did not trade is not a data point.
    Callers that genuinely count rows (reconcile) leave it False.
    """
    where = "WHERE trade_count > 0 " if traded_only else ""
    with connect(account) as conn:
        return conn.execute(
            f"SELECT * FROM sessions {where}ORDER BY date DESC LIMIT ?", (limit,)
        ).fetchall()


def get_sessions_by_weekday(weekday: int, limit: int = 12) -> list:
    """weekday: 0=Mon … 6=Sun"""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM sessions WHERE strftime('%w', date) = ? ORDER BY date DESC LIMIT ?",
            (str((weekday + 1) % 7),  # SQLite %w: 0=Sun
             limit)
        ).fetchall()


def get_recent_sessions(days: int = 14) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM sessions WHERE date >= date('now', ?) ORDER BY date ASC",
            (f"-{days} days",)
        ).fetchall()


# ── Trade ops ────────────────────────────────────────────────────────────────

def delete_synced_trades(session_id: int) -> None:
    """Delete all trades for a session before re-syncing (full wipe to prevent stale data)."""
    with get_conn() as conn:
        conn.execute("DELETE FROM trades WHERE session_id=?", (session_id,))


def add_trade(
    session_id: int,
    symbol: str,
    side: str,
    pnl: float,
    entry_time: str = "",
    exit_time: str = "",
    trade_num: int = 0,
    notes: str = "",
) -> int:
    with get_conn() as conn:
        cur = conn.execute("""
            INSERT INTO trades (session_id, symbol, side, pnl, entry_time, exit_time, trade_num, notes)
            VALUES (?,?,?,?,?,?,?,?)
        """, (session_id, symbol, side, pnl, entry_time, exit_time, trade_num, notes))
        return cur.lastrowid


def get_trades(session_id: int, account=None) -> list:
    with connect(account) as conn:
        return conn.execute(
            "SELECT * FROM trades WHERE session_id=? ORDER BY trade_num, created_at",
            (session_id,)
        ).fetchall()


def get_trades_by_date(day: str) -> list:
    with get_conn() as conn:
        return conn.execute("""
            SELECT t.* FROM trades t
            JOIN sessions s ON t.session_id = s.id
            WHERE s.date = ?
            ORDER BY t.trade_num, t.created_at
        """, (day,)).fetchall()


# ── Violation ops ────────────────────────────────────────────────────────────

def add_violation(session_id: int, day: str, rule: str, description: str, severity: str = "high") -> None:
    with get_conn() as conn:
        # avoid duplicate violations for same session+rule
        existing = conn.execute(
            "SELECT id FROM violations WHERE session_id=? AND rule=?", (session_id, rule)
        ).fetchone()
        if not existing:
            conn.execute("""
                INSERT INTO violations (session_id, date, rule, description, severity)
                VALUES (?,?,?,?,?)
            """, (session_id, day, rule, description, severity))


def get_violations(session_id: int = None, limit: int = 20) -> list:
    with get_conn() as conn:
        if session_id:
            return conn.execute(
                "SELECT * FROM violations WHERE session_id=? ORDER BY created_at", (session_id,)
            ).fetchall()
        return conn.execute(
            "SELECT * FROM violations ORDER BY date DESC LIMIT ?", (limit,)
        ).fetchall()


# ── Pattern ops ──────────────────────────────────────────────────────────────

def upsert_pattern(key: str, description: str, day: str,
                    active: bool = True, account=None) -> None:
    with connect(account) as conn:
        existing = conn.execute("SELECT * FROM patterns WHERE pattern_key=?", (key,)).fetchone()
        if existing:
            dates = json.loads(existing["session_dates"])
            if day not in dates:
                dates.append(day)
            conn.execute("""
                UPDATE patterns SET
                    description=?, occurrences=?, session_dates=?,
                    last_seen=?, active=?, updated_at=datetime('now')
                WHERE pattern_key=?
            """, (description, len(dates), json.dumps(dates), day, int(active), key))
        else:
            conn.execute("""
                INSERT INTO patterns (pattern_key, description, occurrences, session_dates, last_seen, active)
                VALUES (?,?,1,?,?,?)
            """, (key, description, json.dumps([day]), day, int(active)))


def get_active_patterns(account=None) -> list:
    with connect(account) as conn:
        return conn.execute(
            "SELECT * FROM patterns WHERE active=1 ORDER BY occurrences DESC"
        ).fetchall()


def get_all_patterns() -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM patterns ORDER BY occurrences DESC"
        ).fetchall()


# ── Aggregates ───────────────────────────────────────────────────────────────

def get_weekly_pnl(week_start: str) -> float:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COALESCE(SUM(total_pnl), 0) as total
            FROM sessions
            WHERE date >= ? AND date < date(?, '+7 days')
        """, (week_start, week_start)).fetchone()
        return row["total"] if row else 0.0


def get_monthly_pnl(year_month: str) -> float:
    """year_month: 'YYYY-MM'"""
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COALESCE(SUM(total_pnl), 0) as total
            FROM sessions
            WHERE strftime('%Y-%m', date) = ?
        """, (year_month,)).fetchone()
        return row["total"] if row else 0.0


def is_graded(account=None) -> bool:
    """Whether this account is compliance-scored.

    The 0DTE rules apply to one account. The long-term and Roth books are
    stored as pure P&L records — no violations are ever written for them.
    """
    number = account or current_account()
    return bool(load_registry().get(number, {}).get("graded"))


def clean_day_streak(account=None) -> Optional[int]:
    """Consecutive most-recent trading days that raised no violations.

    None on an account that is not compliance-scored: no violation is ever
    written there, so a streak would count every day as clean and report a
    perfect record that was never actually graded.

    Days with no trades are skipped rather than counted or treated as a break:
    a weekend does not earn a clean day, and it does not end a run either.
    """
    if not is_graded(account):
        return None
    with connect(account) as conn:
        rows = conn.execute("""
            SELECT id FROM sessions
            WHERE trade_count > 0
            ORDER BY date DESC
        """).fetchall()
        streak = 0
        for row in rows:
            if conn.execute("SELECT 1 FROM violations WHERE session_id=?",
                            (row["id"],)).fetchone():
                break
            streak += 1
    return streak


def get_compliance_stats(days: int = 30) -> dict:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT
                COUNT(*) as total_sessions,
                SUM(CASE WHEN target_hit=1 THEN 1 ELSE 0 END) as targets_hit,
                SUM(CASE WHEN stopped_correctly=1 THEN 1 ELSE 0 END) as stopped_correctly,
                SUM(CASE WHEN hard_stop_triggered=1 THEN 1 ELSE 0 END) as hard_stops_triggered,
                SUM(CASE WHEN hard_stop_honored=1 THEN 1 ELSE 0 END) as hard_stops_honored,
                SUM(CASE WHEN NOT EXISTS (
                    SELECT 1 FROM violations v WHERE v.session_id = sessions.id
                ) THEN 1 ELSE 0 END) as clean_days,
                SUM(total_pnl) as total_pnl,
                AVG(total_pnl) as avg_pnl,
                MAX(total_pnl) as best_day,
                MIN(total_pnl) as worst_day,
                AVG(trade_count) as avg_trades
            FROM sessions
            -- A session row with no trades is a day you did not trade. Sync
            -- leaves them behind, and counting them deflates every ratio.
            WHERE trade_count > 0 AND date >= date('now', ?)
        """, (f"-{days} days",)).fetchone()
        return dict(rows) if rows else {}


init_db()
