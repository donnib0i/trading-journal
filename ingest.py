"""
Trade ingestion — Robinhood API sync + manual entry helpers.

Robinhood: uses robin_stocks (unofficial).
  pip install robin_stocks
  Needs RH_USERNAME + RH_PASSWORD env vars (or ~/.rh_creds).

Falls back gracefully if robin_stocks isn't installed.
"""

import os
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional, Tuple

from . import db
from .rules import check_session, DAILY_TARGET, DAILY_STOP_HARD


CREDS_FILE = Path.home() / ".rh_creds"


def _get_rh_creds() -> Tuple[Optional[str], Optional[str]]:
    username = os.environ.get("RH_USERNAME")
    password = os.environ.get("RH_PASSWORD")
    if username and password:
        return username, password
    if CREDS_FILE.exists():
        try:
            data = json.loads(CREDS_FILE.read_text())
            return data.get("username"), data.get("password")
        except Exception:
            pass
    return None, None


def save_rh_creds(username: str, password: str) -> None:
    """Save RH credentials to ~/.rh_creds (chmod 600)."""
    CREDS_FILE.write_text(json.dumps({"username": username, "password": password}))
    CREDS_FILE.chmod(0o600)


def _rh_login():
    """Login to Robinhood. Returns (rh module, error_dict_or_None)."""
    try:
        import robin_stocks.robinhood as rh
    except ImportError:
        return None, {"error": "robin_stocks not installed. Run: pip install robin_stocks"}

    username, password = _get_rh_creds()
    if not username or not password:
        return None, {
            "error": (
                "Robinhood credentials not found. "
                "Set RH_USERNAME + RH_PASSWORD env vars, or run: journal login"
            )
        }

    pickle_path = Path.home() / ".tokens" / "robinhood.pickle"
    if pickle_path.exists():
        try:
            pickle_path.unlink()
        except Exception:
            pass

    try:
        rh.login(username, password, expiresIn=86400, store_session=True)
    except Exception as e:
        err = str(e)
        if "access_token" in err or "mfa" in err.lower():
            return None, {
                "error": (
                    "Robinhood requires MFA verification. "
                    "Run 'journal login' interactively to authenticate and store a session."
                )
            }
        return None, {"error": f"Robinhood login failed: {e}"}

    return rh, None


def _build_trade_map(orders, cutoff_date: str = None) -> Dict:
    """
    Process ALL filled option orders globally — matching opens to closes across
    date boundaries so cross-day positions get correct P&L.

    Returns {close_date: [trade_dict, ...]}
    Each trade_dict is attributed to the DATE the position was CLOSED (realized).
    Unmatched buys (expired worthless) are attributed to the open date.
    """
    from collections import defaultdict

    filled = [o for o in orders if o.get("state") == "filled"]
    filled.sort(key=lambda o: o.get("updated_at", ""))  # chronological

    buy_open = defaultdict(list)   # instrument_url → [{price, qty, symbol, ...}]
    sell_open = defaultdict(list)
    trade_map = defaultdict(list)  # close_date → [trade_dict]

    for order in filled:
        updated_at = order.get("updated_at", "")
        try:
            order_date = updated_at[:10]
            datetime.strptime(order_date, "%Y-%m-%d")
        except ValueError:
            continue

        exit_time = updated_at[11:16] if len(updated_at) >= 16 else ""

        for leg in order.get("legs", []):
            try:
                executions = leg.get("executions", [])
                if not executions:
                    continue
                total_qty = sum(float(e.get("quantity", 0)) for e in executions)
                if total_qty == 0:
                    continue
                total_value = sum(
                    float(e.get("price", 0)) * float(e.get("quantity", 0))
                    for e in executions
                )
                price = total_value / total_qty  # weighted avg
                qty = total_qty
                side = leg.get("side", "")
                position_effect = leg.get("position_effect", "")
                instrument_url = leg.get("option", "")
                symbol = order.get("chain_symbol", "UNK")
                option_type = leg.get("option_type", "").lower()
                order_id = order.get("id", "")[:8]

                entry = {
                    "price": price, "qty": qty, "symbol": symbol,
                    "option_type": option_type, "order_id": order_id,
                    "exit_time": exit_time, "open_date": order_date,
                }

                if position_effect == "open":
                    if side == "buy":
                        buy_open[instrument_url].append(entry)
                    else:
                        sell_open[instrument_url].append(entry)

                elif position_effect == "close":
                    if side == "sell":
                        # buy-to-open → sell-to-close: P&L on close date
                        remaining = qty
                        while remaining > 0 and buy_open[instrument_url]:
                            open_leg = buy_open[instrument_url][0]
                            matched = min(remaining, open_leg["qty"])
                            pnl = round((price - open_leg["price"]) * matched * 100, 2)
                            trade_map[order_date].append({
                                "symbol": symbol,
                                "side": option_type,
                                "pnl": pnl,
                                "entry_time": "",
                                "exit_time": exit_time,
                                "notes": f"order:{order_id}",
                            })
                            open_leg["qty"] -= matched
                            remaining -= matched
                            if open_leg["qty"] <= 0:
                                buy_open[instrument_url].pop(0)
                    else:
                        # sell-to-open → buy-to-close
                        remaining = qty
                        while remaining > 0 and sell_open[instrument_url]:
                            open_leg = sell_open[instrument_url][0]
                            matched = min(remaining, open_leg["qty"])
                            pnl = round((open_leg["price"] - price) * matched * 100, 2)
                            trade_map[order_date].append({
                                "symbol": symbol,
                                "side": option_type,
                                "pnl": pnl,
                                "entry_time": "",
                                "exit_time": exit_time,
                                "notes": f"order:{order_id}",
                            })
                            open_leg["qty"] -= matched
                            remaining -= matched
                            if open_leg["qty"] <= 0:
                                sell_open[instrument_url].pop(0)

            except (IndexError, ValueError, KeyError):
                continue

    # Unmatched buys = expired worthless; attribute to open date.
    # Skip same-day opens when cutoff_date is set — those are still live positions.
    for instrument_url, open_legs in buy_open.items():
        for leg in open_legs:
            if cutoff_date and leg["open_date"] >= cutoff_date:
                continue  # still open, not yet realized
            pnl = round(-leg["price"] * leg["qty"] * 100, 2)
            trade_map[leg["open_date"]].append({
                "symbol": leg["symbol"],
                "side": leg["option_type"],
                "pnl": pnl,
                "entry_time": "",
                "exit_time": "",
                "notes": f"order:{leg['order_id']} expired",
            })

    return dict(trade_map)


def sync_from_robinhood(target_date: str = None) -> Dict:
    """
    Pull options trades from Robinhood for a specific date.
    Fetches ALL order history and matches opens→closes globally so
    cross-day positions are P&L-correct.
    """
    target_date = target_date or date.today().isoformat()

    rh, err = _rh_login()
    if err:
        return err

    try:
        orders = rh.get_all_option_orders()
    except Exception as e:
        return {"error": f"Failed to fetch orders: {e}"}

    trade_map = _build_trade_map(orders, cutoff_date=target_date)
    rh.logout()

    trades = trade_map.get(target_date, [])
    session_pnl = round(sum(t["pnl"] for t in trades), 2)

    return {
        "date": target_date,
        "trades": trades,
        "total_pnl": session_pnl,
        "trade_count": len(trades),
        "source": "robinhood",
    }


def sync_all_history() -> Dict:
    """
    Fetch ALL options order history from Robinhood and return the full
    trade map: {date: [trade_dicts]}.
    """
    rh, err = _rh_login()
    if err:
        return err

    try:
        orders = rh.get_all_option_orders()
    except Exception as e:
        return {"error": f"Failed to fetch orders: {e}"}

    trade_map = _build_trade_map(orders, cutoff_date=date.today().isoformat())
    rh.logout()

    return {"trade_map": trade_map, "dates": sorted(trade_map.keys())}


def ingest_all_history() -> Dict:
    """
    Pull ALL Robinhood history and sync every date into the journal DB.
    Returns summary: {sessions, trades, errors}.
    """
    result = sync_all_history()
    if "error" in result:
        return result

    trade_map = result["trade_map"]
    session_count = 0
    trade_count = 0
    errors = []

    for day in sorted(trade_map.keys()):
        trades = trade_map[day]
        if not trades:
            continue

        # wipe any previously synced trades for this date
        existing = db.get_session(day)
        if existing:
            db.delete_synced_trades(existing["id"])

        try:
            res = ingest_manual_session(
                day=day,
                trades=trades,
                notes="synced from robinhood",
            )
            if "error" not in res:
                session_count += 1
                trade_count += len(trades)
        except Exception as e:
            errors.append(f"{day}: {e}")

    return {
        "sessions": session_count,
        "trades": trade_count,
        "errors": errors,
    }


def ingest_manual_session(
    day: str,
    trades: List[Dict],
    notes: str = "",
    weekly_pnl_before: float = 0.0,
) -> Dict:
    """
    Ingest a manually entered session.

    trades: list of {"symbol": "SPX", "side": "call", "pnl": 35.0,
                     "entry_time": "09:45", "exit_time": "10:12"}
    """
    if not trades:
        return {"error": "No trades provided."}

    # build running P&L sequence
    running = []
    cumulative = 0.0
    for t in trades:
        cumulative += t["pnl"]
        running.append(round(cumulative, 2))

    total_pnl = round(cumulative, 2)
    trade_count = len(trades)

    # compliance check
    from datetime import datetime as _dt
    dt = _dt.strptime(day, "%Y-%m-%d")
    week_start = (dt - __import__("datetime").timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
    monthly = db.get_monthly_pnl(dt.strftime("%Y-%m"))

    result = check_session(
        total_pnl=total_pnl,
        trade_count=trade_count,
        running_pnl_sequence=running,
        weekly_pnl_before=weekly_pnl_before,
        monthly_pnl_before=monthly,
    )

    # save session
    session_id = db.upsert_session(
        day=day,
        total_pnl=total_pnl,
        trade_count=trade_count,
        target_hit=result.target_hit,
        stopped_correctly=result.stopped_correctly,
        hard_stop_triggered=result.hard_stop_triggered,
        hard_stop_honored=result.hard_stop_honored,
        notes=notes,
    )

    # save trades
    for i, t in enumerate(trades, 1):
        db.add_trade(
            session_id=session_id,
            symbol=t.get("symbol", "UNK").upper(),
            side=t.get("side", "").lower(),
            pnl=t["pnl"],
            entry_time=t.get("entry_time", ""),
            exit_time=t.get("exit_time", ""),
            trade_num=i,
            notes=t.get("notes", ""),
        )

    # save violations
    for v in result.violations:
        db.add_violation(
            session_id=session_id,
            day=day,
            rule=v.rule,
            description=v.description,
            severity=v.severity,
        )

    return {
        "session_id": session_id,
        "date": day,
        "total_pnl": total_pnl,
        "trade_count": trade_count,
        "compliance": result,
        "violations": result.violations,
    }


def ingest_robinhood_session(target_date: str = None) -> Dict:
    """Full sync: pull from RH, run compliance, save to DB."""
    target_date = target_date or date.today().isoformat()

    data = sync_from_robinhood(target_date)
    if "error" in data:
        return data

    if not data["trades"]:
        return {"message": f"No filled options trades found for {target_date}."}

    # Clear any previously synced trades for this date to avoid duplicates
    existing = db.get_session(target_date)
    if existing:
        db.delete_synced_trades(existing["id"])

    return ingest_manual_session(
        day=target_date,
        trades=data["trades"],
        notes="synced from robinhood",
    )
