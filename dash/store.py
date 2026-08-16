"""Database side of the live session: read, write, validate, record overrides.

session.py holds the rules; this module holds the rows. Keeping them apart is
what lets the rules be tested without a database.
"""
import math
import re
from datetime import date, datetime, timezone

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
    sym = (symbol or "").upper()
    if not SYMBOL_RE.match(sym):
        raise ValueError("symbol must be 1-8 letters, A-Z or '.'")
    sd = (side or "").lower()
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
        conn.execute(
            "INSERT OR IGNORE INTO sessions (date, total_pnl, trade_count) "
            "VALUES (?, 0, 0)", (day,)
        )
        return conn.execute(
            "SELECT id FROM sessions WHERE date=?", (day,)
        ).fetchone()["id"]


def day_trades(day, account=None):
    with db.connect(account) as conn:
        rows = conn.execute("""
            SELECT t.id, t.symbol, t.side, t.pnl, t.notes, n.note
            FROM trades t
            JOIN sessions s ON t.session_id = s.id
            LEFT JOIN trade_notes n ON n.trade_id = t.id
            WHERE s.date = ?
            ORDER BY t.trade_num, t.id
        """, (day,)).fetchall()
    return [{"id": r["id"], "symbol": r["symbol"], "side": r["side"],
             "pnl": r["pnl"], "notes": r["notes"] or "", "note": r["note"] or "",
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
            SELECT COUNT(*) AS c, COALESCE(AVG(pnl), 0) AS avg_pnl
            FROM (
                SELECT l.date AS d, COALESCE(s.total_pnl, 0) AS pnl
                FROM lockouts l
                LEFT JOIN sessions s ON s.date = l.date
                WHERE l.overridden = 1 AND l.date >= date('now', ?)
                GROUP BY l.date
            )
        """, (f"-{int(days)} days",)).fetchone()
    return {"count": row["c"], "avg_session_pnl": round(row["avg_pnl"], 2)}


# ── notes and reflections ────────────────────────────────────────────────
# Free text, so the only rules are: it belongs to something that exists, and
# it cannot be unbounded. Blank clears rather than storing an empty row.

NOTE_LIMIT = 2000
REFLECTION_LIMIT = 8000


def _clean_text(value, limit, what):
    text = (value or "").strip()
    if len(text) > limit:
        raise ValueError(f"{what} is too long (limit {limit} characters)")
    return text


def set_trade_note(trade_id, note, account=None):
    """Your own note on a trade. Allowed on synced trades — the note lives in
    trade_notes, so trades.notes keeps carrying broker provenance untouched."""
    text = _clean_text(note, NOTE_LIMIT, "a note")
    with db.connect(account) as conn:
        if not conn.execute("SELECT 1 FROM trades WHERE id=?", (trade_id,)).fetchone():
            raise ValueError("no such trade")
        if not text:
            conn.execute("DELETE FROM trade_notes WHERE trade_id=?", (trade_id,))
            return ""
        conn.execute(
            "INSERT INTO trade_notes (trade_id, note, updated_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(trade_id) DO UPDATE SET note=excluded.note, "
            "updated_at=excluded.updated_at", (trade_id, text))
    return text


def reflection(day, account=None):
    with db.connect(account) as conn:
        row = conn.execute(
            "SELECT text FROM reflections WHERE date=?", (day,)).fetchone()
    return row["text"] if row else ""


def set_reflection(day, text, account=None):
    """One writeup per day. The day must be a real date — a typo'd key would
    silently create a reflection you can never find again."""
    try:
        date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ValueError("day must be YYYY-MM-DD")
    body = _clean_text(text, REFLECTION_LIMIT, "a reflection")
    with db.connect(account) as conn:
        if not body:
            conn.execute("DELETE FROM reflections WHERE date=?", (day,))
            return ""
        conn.execute(
            "INSERT INTO reflections (date, text, updated_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(date) DO UPDATE SET text=excluded.text, "
            "updated_at=excluded.updated_at", (day, body))
    return body


# ── per-account dashboard preferences ────────────────────────────────────
# db.get_meta/set_meta run against the process-global database. The dashboard
# serves several accounts from one process, so these take the account
# explicitly and never touch the global handle.

def _pref(key, account=None, default=None):
    with db.connect(account) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def _set_pref(key, value, account=None):
    with db.connect(account) as conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)))
    return value


def auto_sync(account=None) -> bool:
    return _pref("dash_auto_sync", account, "0") == "1"


def set_auto_sync(enabled, account=None) -> bool:
    _set_pref("dash_auto_sync", "1" if enabled else "0", account)
    return bool(enabled)


def last_sync(account=None):
    return _pref("dash_last_sync", account, None)


def mark_synced(account=None) -> str:
    """Stamp when this account last pulled from the broker, so an auto-sync
    on page load can decline to hit Robinhood again seconds later."""
    return _set_pref("dash_last_sync", datetime.now(timezone.utc)
                     .replace(microsecond=0).isoformat(), account)
