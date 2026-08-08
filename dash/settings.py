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
    if key not in DEFAULTS:
        raise KeyError(key)
    if value is None:
        # None means "clear the override" — delete the row to restore default
        with db.connect(account) as conn:
            conn.execute("DELETE FROM settings WHERE key=?", (key,))
        return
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
