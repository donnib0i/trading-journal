"""View models. The only module that knows what a screen needs.

Returns plain dicts, never HTML. When this becomes a hosted app these shapes
are the API responses unchanged; only the templates get thrown away.
"""
import calendar as _calendar
from datetime import date, timedelta

from .. import db, patterns as patterns_mod, quant, rules
from . import settings, store


def _today(day=None):
    return day or date.today().isoformat()


def _week_start(day):
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


PANELS = {
    "preflight": ["streak", "risk_budget", "week", "month", "patterns",
                  "overrides"],
    "live":      ["pnl", "counter", "streak", "entry", "trades"],
    "calendar":  ["cal_summary", "cal_month", "cal_history", "cal_alltime"],
    "review":    ["verdict", "calendar", "tilt", "stop_sim",
                  "by_decision", "by_symbol", "session_strip", "reflection"],
}


def layout(view, account=None):
    """Panel order and visibility for a view.

    Defaults: every panel in PANELS[view], visible, in PANELS order. A
    stored `dash_layout` row overrides visibility and/or order for its
    panel. A stored row whose panel is not in PANELS[view] is dropped —
    the layout table must never be able to resurrect a panel the code no
    longer has, e.g. after a panel is renamed or removed.
    """
    known = PANELS[view]                      # KeyError on an unknown view
    with db.connect(account) as conn:
        rows = conn.execute(
            "SELECT panel, visible, sort_order FROM dash_layout WHERE view=?",
            (view,),
        ).fetchall()
    stored = {r["panel"]: r for r in rows if r["panel"] in known}

    def sort_key(panel):
        if panel in stored:
            return stored[panel]["sort_order"]
        # Unstored panels keep their PANELS order, placed after every
        # stored panel (offset by len(known) so they never collide with
        # a stored sort_order in the 0..len(known)-1 range).
        return len(known) + known.index(panel)

    ordered = sorted(known, key=sort_key)
    return [{"panel": p, "visible": bool(stored[p]["visible"]) if p in stored else True}
            for p in ordered]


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

    _, warnings = patterns_mod.get_preflight_warnings(day, account=account)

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
                 "days_left": max(0, 4 - date.fromisoformat(day).weekday())},
        "month": {"pnl": round(month_pnl, 2), "target": vals["MONTHLY_TARGET"]},
        "patterns": warnings,
        "clean_streak": db.clean_day_streak(account),
        "overrides": store.override_history(30, account),
        "reconciled_through": h["reconciled_through"],
        "layout": layout("preflight", account),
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
        "layout": layout("live", account),
    }


def _shift_month(month, delta):
    y, m = int(month[:4]), int(month[5:7])
    m += delta
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return f"{y:04d}-{m:02d}"


def calendar(account=None, month=None):
    """A month of trading days as a Mon–Sun grid.

    A day with no session carries pnl=None, not 0 — "did not trade" and
    "traded to flat" are different facts and must not render alike.
    """
    month = month or date.today().strftime("%Y-%m")
    try:
        year, mon = int(month[:4]), int(month[5:7])
        date(year, mon, 1)
        if len(month) != 7 or month[4] != "-":
            raise ValueError
    except (ValueError, IndexError):
        raise ValueError("month must be YYYY-MM")

    with db.connect(account) as conn:
        rows = conn.execute(
            "SELECT date, total_pnl, trade_count FROM sessions "
            "WHERE strftime('%Y-%m', date) = ? AND trade_count > 0", (month,)
        ).fetchall()
    sessions = {r["date"]: r for r in rows}
    today = date.today().isoformat()

    weeks = []
    for week in _calendar.Calendar(firstweekday=0).monthdatescalendar(year, mon):
        row = []
        for d in week:
            iso = d.isoformat()
            s = sessions.get(iso)
            in_month = d.month == mon
            row.append({
                "date": iso,
                "day": d.day,
                "weekday": d.weekday(),
                "in_month": in_month,
                "is_today": iso == today,
                "pnl": round(s["total_pnl"], 2) if (s and in_month) else None,
                "trades": s["trade_count"] if (s and in_month) else 0,
            })
        weeks.append(row)

    # A session row with no trades is a day you didn't trade — the query
    # above already drops those, so `rows` is exactly the traded days.
    pnls = [r["total_pnl"] for r in rows]
    totals = {
        "pnl": round(sum(pnls), 2),
        "days": len(rows),
        "green": sum(1 for p in pnls if p > 0),
        "red": sum(1 for p in pnls if p < 0),
        "best": round(max(pnls), 2) if pnls else None,
        "worst": round(min(pnls), 2) if pnls else None,
    }
    history, alltime = _full_history(account, month)
    return {
        "account": header(account)["account"],
        "month": month,
        "label": f"{_calendar.month_name[mon]} {year}",
        "prev": _shift_month(month, -1),
        "next": _shift_month(month, 1),
        "weeks": weeks,
        "totals": totals,
        "history": history,
        "alltime": alltime,
        "auto_sync": store.auto_sync(account),
        "last_sync": store.last_sync(account),
        "is_current_month": month == date.today().strftime("%Y-%m"),
        "layout": layout("calendar", account),
    }


def _full_history(account, current_month):
    """Every month this account has traded, plus the all-time roll-up.

    Same rule as the grid: a session with no trades is not a trading day, so
    it neither appears in a month's total nor counts toward the day counts.
    """
    with db.connect(account) as conn:
        days = conn.execute(
            "SELECT date, total_pnl FROM sessions WHERE trade_count > 0 "
            "ORDER BY date"
        ).fetchall()

    history = []
    for row in days:
        key = row["date"][:7]
        if not history or history[-1]["month"] != key:
            y, m = int(key[:4]), int(key[5:7])
            history.append({"month": key,
                            "label": f"{_calendar.month_abbr[m]} {y}",
                            "pnl": 0.0, "days": 0,
                            "is_current": key == current_month})
        history[-1]["pnl"] = round(history[-1]["pnl"] + row["total_pnl"], 2)
        history[-1]["days"] += 1

    pnls = [r["total_pnl"] for r in days]
    best = max(days, key=lambda r: r["total_pnl"]) if days else None
    worst = min(days, key=lambda r: r["total_pnl"]) if days else None
    alltime = {
        "pnl": round(sum(pnls), 2),
        "days": len(days),
        "green": sum(1 for p in pnls if p > 0),
        "red": sum(1 for p in pnls if p < 0),
        "months": len(history),
        "best_day": {"date": best["date"], "pnl": round(best["total_pnl"], 2)} if best else None,
        "worst_day": {"date": worst["date"], "pnl": round(worst["total_pnl"], 2)} if worst else None,
        "best_month": max(history, key=lambda m: m["pnl"]) if history else None,
        "worst_month": min(history, key=lambda m: m["pnl"]) if history else None,
        "first": days[0]["date"] if days else None,
        "last": days[-1]["date"] if days else None,
    }
    return history, alltime


def review(account=None, day=None):
    day = _today(day)
    report = quant.full_report(account)
    return {
        "account": header(account)["account"],
        "day": day,
        "is_today": day == _today(),
        "report": report,
        "session_strip": store.day_trades(day, account),
        "reflection": store.reflection(day, account),
        "daily": report["daily"],
        "layout": layout("review", account),
    }
