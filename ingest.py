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
                                "qty": matched,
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
                                "qty": matched,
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
                "qty": leg["qty"],
                "pnl": pnl,
                "entry_time": "",
                "exit_time": "",
                "notes": f"order:{leg['order_id']} expired",
            })

    return dict(trade_map)


def _friendly_account_type(acct: Dict) -> str:
    """Best-effort human label from a Robinhood account profile dict."""
    bat = (acct.get("brokerage_account_type") or "").lower()
    typ = (acct.get("type") or "").lower()
    if "roth" in bat or "roth" in typ:
        return "Roth IRA"
    if "ira" in bat or "ira" in typ or "retirement" in bat:
        return "IRA"
    if "cash" in typ:
        return "Individual (cash)"
    if "margin" in typ:
        return "Individual (margin)"
    return typ or bat or "Individual"


def list_accounts() -> Dict:
    """
    List every Robinhood account under the login, with its option-order count so
    the user can tell them apart. Returns {"accounts": [...]} or an error dict.

    Each account: {account_number, masked, acct_type, option_order_count,
                   nickname, is_active, is_graded}.
    """
    rh, err = _rh_login()
    if err:
        return err

    try:
        profiles = rh.load_account_profile(dataType="results")
    except Exception as e:
        rh.logout()
        return {"error": f"Failed to load accounts: {e}"}

    if not isinstance(profiles, list):
        profiles = [profiles] if profiles else []
    if not profiles:
        rh.logout()
        return {"error": "No Robinhood accounts returned."}

    nicknames = db.get_account_nicknames()
    active = db.get_active_account()
    graded = db.get_graded_account()

    accounts = []
    for acct in profiles:
        number = acct.get("account_number") or ""
        if not number:
            continue
        try:
            orders = rh.get_all_option_orders(account_number=number)
            oc = len([o for o in orders if o.get("state") == "filled"])
        except Exception:
            oc = -1  # unknown
        accounts.append({
            "account_number": number,
            "masked": number[-4:] if len(number) >= 4 else number,
            "acct_type": _friendly_account_type(acct),
            "option_order_count": oc,
            "nickname": nicknames.get(number),
            "is_active": number == active,
            "is_graded": number == graded,
        })

    rh.logout()
    return {"accounts": accounts}


def resolve_account(selector: str) -> Optional[str]:
    """
    Resolve a user-supplied account selector to a full account_number.
    Matches (case-insensitive) against a stored nickname, or against the tail
    of an account number (e.g. '7844' or '...7844'). Returns None if no match.
    """
    if not selector:
        return None
    sel = selector.strip().lower()
    # drop any leading decoration like '#', '.', '…' so '#…7844' → '7844'
    while sel and not sel[0].isalnum():
        sel = sel[1:]
    nicknames = db.get_account_nicknames()
    # nickname match
    for number, nick in nicknames.items():
        if nick and nick.lower() == sel:
            return number
        if number.lower() == sel or number.endswith(sel):
            return number
    return None


def sync_account_history(account_number: str) -> Dict:
    """
    READ-ONLY: fetch one account's full option history and build its trade map.
    No DB writes — this backs the dry-run preview.

    Returns {account_number, trade_map, dates, flat, total_pnl, trade_count,
             day_count} or an error dict.
    """
    rh, err = _rh_login()
    if err:
        return err

    try:
        orders = rh.get_all_option_orders(account_number=account_number)
    except Exception as e:
        rh.logout()
        return {"error": f"Failed to fetch orders: {e}"}

    trade_map = _build_trade_map(orders, cutoff_date=date.today().isoformat())
    rh.logout()

    dates = sorted(trade_map.keys())
    flat = []
    for day in dates:
        for t in trade_map[day]:
            flat.append({**t, "date": day})
    total_pnl = round(sum(t["pnl"] for t in flat), 2)

    return {
        "account_number": account_number,
        "trade_map": trade_map,
        "dates": dates,
        "flat": flat,
        "total_pnl": total_pnl,
        "trade_count": len(flat),
        "day_count": len(dates),
    }


def write_trade_map(trade_map: Dict, graded: bool = False) -> Dict:
    """
    Write a pre-fetched trade_map into the journal DB, one session per date.
    Assumes any prior data has already been wiped by the caller (account switch).
    Returns {sessions, trades, errors}.
    """
    session_count = 0
    trade_count = 0
    errors = []

    for day in sorted(trade_map.keys()):
        trades = trade_map[day]
        if not trades:
            continue

        # replace any existing trades for this date (idempotent re-sync)
        existing = db.get_session(day)
        if existing:
            db.delete_synced_trades(existing["id"])

        try:
            res = ingest_manual_session(
                day=day,
                trades=trades,
                notes="synced from robinhood",
                grade=graded,
            )
            if "error" not in res:
                session_count += 1
                trade_count += len(trades)
        except Exception as e:
            errors.append(f"{day}: {e}")

    return {"sessions": session_count, "trades": trade_count, "errors": errors}


def ingest_manual_session(
    day: str,
    trades: List[Dict],
    notes: str = "",
    weekly_pnl_before: float = 0.0,
    grade: bool = True,
) -> Dict:
    """
    Ingest a manually entered session.

    trades: list of {"symbol": "SPX", "side": "call", "pnl": 35.0,
                     "entry_time": "09:45", "exit_time": "10:12"}

    grade: when False (non-options account — long-term / Roth), the session is
    stored as a pure P&L record: no compliance flags set, no violations, no
    pattern-relevant grading. The 0DTE rules only apply to the options account.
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

    if grade:
        # compliance check
        from datetime import datetime as _dt
        dt = _dt.strptime(day, "%Y-%m-%d")
        monthly = db.get_monthly_pnl(dt.strftime("%Y-%m"))

        result = check_session(
            total_pnl=total_pnl,
            trade_count=trade_count,
            running_pnl_sequence=running,
            weekly_pnl_before=weekly_pnl_before,
            monthly_pnl_before=monthly,
        )
        target_hit = result.target_hit
        stopped_correctly = result.stopped_correctly
        hard_stop_triggered = result.hard_stop_triggered
        hard_stop_honored = result.hard_stop_honored
        violations = result.violations
    else:
        result = None
        target_hit = stopped_correctly = hard_stop_triggered = hard_stop_honored = False
        violations = []

    # save session
    session_id = db.upsert_session(
        day=day,
        total_pnl=total_pnl,
        trade_count=trade_count,
        target_hit=target_hit,
        stopped_correctly=stopped_correctly,
        hard_stop_triggered=hard_stop_triggered,
        hard_stop_honored=hard_stop_honored,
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

    # save violations (graded accounts only)
    for v in violations:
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
        "violations": violations,
        "graded": grade,
    }


def ingest_robinhood_session(target_date: str = None, account_number: str = None) -> Dict:
    """
    Single-day sync of the given account (defaults to the active account):
    pull from RH, run compliance if graded, save to DB.
    """
    target_date = target_date or date.today().isoformat()

    account_number = account_number or db.get_active_account()
    if not account_number:
        return {"error": "No active account. Run `j sync` first to choose one."}

    data = sync_account_history(account_number)
    if "error" in data:
        return data

    trades = data["trade_map"].get(target_date, [])
    if not trades:
        return {"message": f"No filled options trades found for {target_date}."}

    # Clear any previously synced trades for this date to avoid duplicates
    existing = db.get_session(target_date)
    if existing:
        db.delete_synced_trades(existing["id"])

    graded = account_number == db.get_graded_account()
    return ingest_manual_session(
        day=target_date,
        trades=trades,
        notes="synced from robinhood",
        grade=graded,
    )
