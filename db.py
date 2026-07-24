"""Database layer — SQLite, no ORM, just clean SQL."""

import sqlite3
import json
from contextlib import contextmanager
from pathlib import Path
from datetime import date, datetime
from typing import Optional

DB_PATH = Path(__file__).parent / "journal.db"


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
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


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript("""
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

        -- Key-value store. Holds which Robinhood account the journal currently
        -- represents (active_account), per-account nicknames, and which account
        -- gets 0DTE compliance grading (graded_account). The journal holds ONE
        -- account's data at a time; switching accounts wipes and rebuilds.
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        );
        """)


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


def get_sessions(limit: int = 30) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM sessions ORDER BY date DESC LIMIT ?", (limit,)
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


def get_trades(session_id: int) -> list:
    with get_conn() as conn:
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

def upsert_pattern(key: str, description: str, day: str, active: bool = True) -> None:
    with get_conn() as conn:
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


def get_active_patterns() -> list:
    with get_conn() as conn:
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


def get_compliance_stats(days: int = 30) -> dict:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT
                COUNT(*) as total_sessions,
                SUM(CASE WHEN target_hit=1 THEN 1 ELSE 0 END) as targets_hit,
                SUM(CASE WHEN stopped_correctly=1 THEN 1 ELSE 0 END) as stopped_correctly,
                SUM(CASE WHEN hard_stop_triggered=1 THEN 1 ELSE 0 END) as hard_stops_triggered,
                SUM(CASE WHEN hard_stop_honored=1 THEN 1 ELSE 0 END) as hard_stops_honored,
                SUM(total_pnl) as total_pnl,
                AVG(total_pnl) as avg_pnl,
                MAX(total_pnl) as best_day,
                MIN(total_pnl) as worst_day,
                AVG(trade_count) as avg_trades
            FROM sessions
            WHERE date >= date('now', ?)
        """, (f"-{days} days",)).fetchone()
        return dict(rows) if rows else {}


init_db()
