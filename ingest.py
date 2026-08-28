"""
Trade ingestion — Robinhood API sync + manual entry helpers.

Robinhood: uses robin_stocks (unofficial).
  pip install robin_stocks
  Needs RH_USERNAME + RH_PASSWORD env vars (or ~/.rh_creds).
  Multiple Robinhood logins are supported via profiles: credentials live in
  ~/.rh_creds-<profile> and sessions in ~/.tokens/robinhood-<profile>.pickle.

Falls back gracefully if robin_stocks isn't installed.
"""

import os
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List, Dict, NamedTuple, Optional, Tuple

from . import db
from . import rh_auth
from .rules import check_session, DAILY_TARGET, DAILY_STOP_HARD


CREDS_FILE = Path.home() / ".rh_creds"


def creds_file(profile: str = None) -> Path:
    """
    Credentials for one Robinhood login. Dante's accounts are split across two
    logins, so a single ~/.rh_creds can only ever reach half of them.
    The primary login keeps the original path; profiles get a suffix.
    """
    suffix = rh_auth.pickle_suffix(profile)
    return Path.home() / f".rh_creds{suffix}"


def _get_rh_creds(profile: str = None) -> Tuple[Optional[str], Optional[str]]:
    # Env vars only apply to the primary login — otherwise every profile would
    # silently authenticate as whoever RH_USERNAME happens to be.
    if not profile:
        username = os.environ.get("RH_USERNAME")
        password = os.environ.get("RH_PASSWORD")
        if username and password:
            return username, password
    path = creds_file(profile)
    if path.exists():
        try:
            data = json.loads(path.read_text())
            return data.get("username"), data.get("password")
        except Exception:
            pass
    return None, None


def save_rh_creds(username: str, password: str, profile: str = None) -> None:
    """Save RH credentials for one login (chmod 600, created private)."""
    path = creds_file(profile)
    blob = json.dumps({"username": username, "password": password})
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(blob)
    path.chmod(0o600)


_MFA_HINT = (
    "Robinhood session missing or expired. Run `j login` once to authenticate "
    "interactively (it handles the MFA code), then re-run this command."
)


def _safe_logout(rh) -> None:
    """logout() throws if we were never actually logged in — never let it mask a real error."""
    try:
        rh.logout()
    except Exception:
        pass


def _rh_login(profile: str = None):
    """
    Return (rh module, error_dict_or_None) for one Robinhood login.

    Reuses the stored session pickle written by `j login` — it does NOT delete it,
    so a valid session is reused without re-triggering MFA. If the session is
    missing/expired, robin_stocks fails a fresh non-interactive login (it can't
    prompt for MFA here), so we verify with a lightweight authenticated call and
    return a clear "run j login" error instead of crashing downstream.
    """
    try:
        import robin_stocks.robinhood as rh
    except ImportError:
        return None, {"error": "robin_stocks not installed. Run: pip install robin_stocks"}

    username, password = _get_rh_creds(profile)
    if not username or not password:
        hint = f"j login --profile {profile}" if profile else "j login"
        return None, {
            "error": (
                f"No Robinhood credentials for login {profile or 'primary'!r}. "
                f"Run: {hint}"
            )
        }

    # Reuse the stored session (do NOT delete the pickle — that forced re-MFA every call).
    try:
        rh.login(username, password, expiresIn=86400, store_session=True,
                 pickle_name=rh_auth.pickle_suffix(profile))
    except Exception as e:
        err = str(e).lower()
        if "access_token" in err or "mfa" in err or "challenge" in err:
            return None, {"error": _MFA_HINT}
        return None, {"error": f"Robinhood login failed: {e}"}

    # robin_stocks prints login errors instead of raising, so verify we're really
    # authenticated before handing back the module.
    try:
        basic = rh.load_basic_profile()
    except Exception:
        basic = None
    if not basic:
        _safe_logout(rh)
        return None, {"error": _MFA_HINT}

    return rh, None


@dataclass
class SyncReport:
    """
    Accounting for everything the matcher saw, so nothing can go missing quietly.

    The old matcher dropped closes it couldn't pair and booked every leftover buy
    as a total loss. Both are guesses, and they only ever biased P&L downward.
    Now anything we can't prove lands in one of the *unresolved* buckets, gets
    excluded from P&L, and flags its date as incomplete.
    """
    orders_seen: int = 0
    legs_seen: int = 0
    legs_skipped: Counter = field(default_factory=Counter)

    matched_trades: int = 0
    matched_pnl: float = 0.0
    expired_trades: int = 0
    expired_pnl: float = 0.0
    event_trades: int = 0
    event_pnl: float = 0.0

    unmatched_closes: int = 0
    unmatched_close_proceeds: float = 0.0
    unresolved_opens: int = 0
    unresolved_open_cost: float = 0.0
    still_open: int = 0

    incomplete_dates: set = field(default_factory=set)

    @property
    def total_pnl(self) -> float:
        return round(self.matched_pnl + self.expired_pnl + self.event_pnl, 2)

    @property
    def unresolved_count(self) -> int:
        return self.unmatched_closes + self.unresolved_opens

    @property
    def clean(self) -> bool:
        """True when every leg was accounted for — P&L can be trusted as complete."""
        return self.unresolved_count == 0 and not self.legs_skipped

    def summary_lines(self) -> List[str]:
        out = [
            f"orders {self.orders_seen}, legs {self.legs_seen}",
            f"matched {self.matched_trades} trades  ${self.matched_pnl:+,.2f}",
        ]
        if self.expired_trades:
            out.append(f"expired {self.expired_trades}  ${self.expired_pnl:+,.2f}")
        if self.event_trades:
            out.append(f"events  {self.event_trades}  ${self.event_pnl:+,.2f}")
        if self.unmatched_closes:
            out.append(
                f"UNRESOLVED closes {self.unmatched_closes} "
                f"(${self.unmatched_close_proceeds:,.2f} proceeds, no cost basis)"
            )
        if self.unresolved_opens:
            out.append(
                f"UNRESOLVED opens {self.unresolved_opens} "
                f"(${self.unresolved_open_cost:,.2f} cost, outcome unknown)"
            )
        if self.still_open:
            out.append(f"still open {self.still_open} (not yet realized)")
        for reason, n in sorted(self.legs_skipped.items()):
            out.append(f"SKIPPED {n} leg(s): {reason}")
        out.append(f"TOTAL REALIZED ${self.total_pnl:+,.2f}")
        if not self.clean:
            out.append("⚠ incomplete — do not trust this total until resolved")
        return out


class TradeMapResult(NamedTuple):
    trade_map: Dict[str, list]
    report: SyncReport


def _leg_price_qty(leg) -> Optional[Tuple[float, float]]:
    """Weighted-average fill price and total quantity for one leg, or None."""
    executions = leg.get("executions") or []
    if not executions:
        return None
    total_qty = 0.0
    total_value = 0.0
    for e in executions:
        q = float(e.get("quantity", 0) or 0)
        total_qty += q
        total_value += float(e.get("price", 0) or 0) * q
    if total_qty <= 0:
        return None
    return total_value / total_qty, total_qty


def _index_events(events) -> Dict[str, list]:
    """
    Group Robinhood option events (expiration / exercise / assignment) by
    instrument URL. These are the authoritative record of what happened to a
    position that never got a closing order — the thing the old code guessed at.
    """
    by_instrument: Dict[str, list] = defaultdict(list)
    for ev in events or []:
        if (ev.get("state") or "").lower() in ("voided", "cancelled", "canceled"):
            continue
        url = ev.get("option") or ""
        if not url:
            continue
        try:
            qty = float(ev.get("quantity", 0) or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        try:
            cash = float(ev.get("total_cash_amount", 0) or 0)
        except (TypeError, ValueError):
            cash = 0.0
        if (ev.get("direction") or "").lower() == "debit":
            cash = -cash
        by_instrument[url].append({
            "type": (ev.get("type") or "").lower(),
            "qty": qty,
            "cash": cash,
            "date": (ev.get("event_date") or ev.get("created_at") or "")[:10],
        })
    for url in by_instrument:
        by_instrument[url].sort(key=lambda e: e["date"])
    return dict(by_instrument)


def _build_trade_map(orders, cutoff_date: str = None, events=None) -> TradeMapResult:
    """
    Match option opens to closes across date boundaries and return realized P&L
    keyed by the date the position was CLOSED.

    Accounting rules — every leg lands in exactly one bucket:
      * open→close pair          → realized P&L on the close date
      * closed by a broker event → P&L from the event's actual cash amount
      * expired, proven by date  → long loses premium, short keeps it
      * anything else            → UNRESOLVED: recorded with pnl=0, date flagged

    The last rule is the point. A close we can't pair has real proceeds but no
    cost basis, and an open we can't resolve may have been closed outside the
    fetch window — inventing a number for either is how the ledger drifted.
    """
    report = SyncReport()
    events_by_instrument = _index_events(events)
    today = cutoff_date or date.today().isoformat()

    filled = [o for o in orders if o.get("state") == "filled"]
    filled.sort(key=lambda o: o.get("updated_at", ""))
    report.orders_seen = len(filled)

    buy_open: Dict[str, list] = defaultdict(list)
    sell_open: Dict[str, list] = defaultdict(list)
    trade_map: Dict[str, list] = defaultdict(list)

    def record(day, symbol, option_type, qty, pnl, exit_time, note, unresolved=False):
        trade_map[day].append({
            "symbol": symbol,
            "side": option_type,
            "qty": qty,
            "pnl": round(pnl, 2),
            "entry_time": "",
            "exit_time": exit_time,
            "notes": note,
            "unresolved": unresolved,
        })
        if unresolved:
            report.incomplete_dates.add(day)

    for order in filled:
        updated_at = order.get("updated_at", "")
        order_date = updated_at[:10]
        try:
            datetime.strptime(order_date, "%Y-%m-%d")
        except ValueError:
            report.legs_skipped["unparseable order date"] += len(order.get("legs") or [])
            continue

        exit_time = updated_at[11:16] if len(updated_at) >= 16 else ""
        symbol = order.get("chain_symbol", "UNK")
        order_id = (order.get("id") or "")[:8]

        for leg in order.get("legs") or []:
            report.legs_seen += 1

            pq = _leg_price_qty(leg)
            if pq is None:
                report.legs_skipped["no executions / zero quantity"] += 1
                continue
            price, qty = pq

            instrument_url = leg.get("option") or ""
            if not instrument_url:
                report.legs_skipped["leg missing instrument url"] += 1
                continue

            option_type = (leg.get("option_type") or "").lower()
            side = (leg.get("side") or "").lower()
            if side not in ("buy", "sell"):
                report.legs_skipped[f"unknown side {side!r}"] += 1
                continue

            effect = (leg.get("position_effect") or "").lower()
            if effect not in ("open", "close"):
                # Robinhood omits position_effect on some legs. Infer it from
                # inventory rather than dropping the leg on the floor.
                opposite = sell_open if side == "buy" else buy_open
                effect = "close" if opposite.get(instrument_url) else "open"
                report.legs_skipped["position_effect inferred"] += 1

            entry = {
                "price": price, "qty": qty, "symbol": symbol,
                "option_type": option_type, "order_id": order_id,
                "open_date": order_date,
                "expiration": leg.get("expiration_date") or "",
            }

            if effect == "open":
                (buy_open if side == "buy" else sell_open)[instrument_url].append(entry)
                continue

            # ── close ────────────────────────────────────────────────────────
            long_close = side == "sell"
            book = buy_open if long_close else sell_open
            remaining = qty

            while remaining > 0 and book.get(instrument_url):
                open_leg = book[instrument_url][0]
                matched = min(remaining, open_leg["qty"])
                if long_close:
                    pnl = (price - open_leg["price"]) * matched * 100
                else:
                    pnl = (open_leg["price"] - price) * matched * 100
                record(order_date, symbol, option_type, matched, pnl, exit_time,
                       f"order:{order_id}")
                report.matched_trades += 1
                report.matched_pnl = round(report.matched_pnl + pnl, 2)
                open_leg["qty"] -= matched
                remaining -= matched
                if open_leg["qty"] <= 1e-9:
                    book[instrument_url].pop(0)

            if remaining > 1e-9:
                # A real close with no open on file. We know the proceeds but not
                # the cost basis, so P&L is genuinely unknown — say so.
                proceeds = price * remaining * 100
                record(order_date, symbol, option_type, remaining, 0.0, exit_time,
                       f"order:{order_id} unmatched-close (no cost basis)",
                       unresolved=True)
                report.unmatched_closes += 1
                report.unmatched_close_proceeds = round(
                    report.unmatched_close_proceeds + proceeds, 2)

    # ── leftovers: positions with no closing order ───────────────────────────
    for book, is_long in ((buy_open, True), (sell_open, False)):
        for instrument_url, open_legs in book.items():
            pending = list(events_by_instrument.get(instrument_url, []))
            for leg in open_legs:
                if leg["qty"] <= 1e-9:
                    continue
                cost = leg["price"] * leg["qty"] * 100
                ev = pending.pop(0) if pending else None

                if ev is not None:
                    # Broker told us exactly what happened and for how much cash.
                    pnl = ev["cash"] - cost if is_long else ev["cash"] + cost
                    note = f"order:{leg['order_id']} {ev['type']}"
                    unresolved = ev["type"] in ("exercise", "assignment")
                    if unresolved:
                        # An equity leg settles separately; option-side cash alone
                        # is not the full P&L.
                        note += " (equity leg not counted)"
                    day = ev["date"] or leg["open_date"]
                    record(day, leg["symbol"], leg["option_type"], leg["qty"],
                           pnl, "", note, unresolved=unresolved)
                    report.event_trades += 1
                    report.event_pnl = round(report.event_pnl + pnl, 2)
                    continue

                expiration = leg["expiration"]
                if expiration and expiration < today:
                    # Provably past expiry with no close and no event: it expired.
                    pnl = -cost if is_long else cost
                    record(expiration, leg["symbol"], leg["option_type"], leg["qty"],
                           pnl, "", f"order:{leg['order_id']} expired worthless")
                    report.expired_trades += 1
                    report.expired_pnl = round(report.expired_pnl + pnl, 2)
                elif expiration:
                    report.still_open += 1  # not expired yet — nothing realized
                else:
                    # No expiration date, no event, no close. Outcome unknowable
                    # from this data. The old code called this a total loss.
                    record(leg["open_date"], leg["symbol"], leg["option_type"],
                           leg["qty"], 0.0, "",
                           f"order:{leg['order_id']} unresolved (outcome unknown)",
                           unresolved=True)
                    report.unresolved_opens += 1
                    report.unresolved_open_cost = round(
                        report.unresolved_open_cost + cost, 2)

    return TradeMapResult(dict(trade_map), report)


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


def list_accounts(profile: str = None) -> Dict:
    """
    List every Robinhood account under the login, with its option-order count so
    the user can tell them apart. Returns {"accounts": [...]} or an error dict.

    Each account: {account_number, masked, acct_type, option_order_count,
                   nickname, is_active, is_graded}.
    """
    rh, err = _rh_login(profile)
    if err:
        return err

    try:
        profiles = rh.load_account_profile(dataType="results")
    except Exception as e:
        _safe_logout(rh)
        return {"error": f"Failed to load accounts: {e}"}

    if not isinstance(profiles, list):
        profiles = [profiles] if profiles else []
    if not profiles:
        _safe_logout(rh)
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

    _safe_logout(rh)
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


def sync_account_history(account_number: str, profile: str = None) -> Dict:
    """
    READ-ONLY: fetch one account's full option history and build its trade map.
    No DB writes — this backs the dry-run preview.

    Returns {account_number, trade_map, dates, flat, total_pnl, trade_count,
             day_count, report, complete, incomplete_dates} or an error dict.
    """
    rh, err = _rh_login(profile)
    if err:
        return err

    try:
        orders = rh.get_all_option_orders(account_number=account_number)
    except Exception as e:
        _safe_logout(rh)
        return {"error": f"Failed to fetch orders: {e}"}

    # Expirations/exercises/assignments never appear as orders — without them
    # every position that ran to expiry looks like an unexplained leftover.
    try:
        events = rh.get_events(info=None)
    except Exception:
        events = []

    trade_map, report = _build_trade_map(
        orders, cutoff_date=date.today().isoformat(), events=events)
    _safe_logout(rh)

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
        "report": report,
        "complete": report.clean,
        "incomplete_dates": sorted(report.incomplete_dates),
        "trade_count": len(flat),
        "day_count": len(dates),
    }


def write_trade_map(trade_map: Dict, graded: bool = False) -> Dict:
    """
    Write a pre-fetched trade_map into the journal DB, one session per date.
    Assumes any prior data has already been wiped by the caller (account switch).
    Days containing unresolved legs are marked in their notes so downstream stats
    and patterns can't present a partial P&L as if it were the whole day.
    Returns {sessions, trades, errors, incomplete}.
    """
    session_count = 0
    trade_count = 0
    incomplete = []
    errors = []

    for day in sorted(trade_map.keys()):
        trades = trade_map[day]
        if not trades:
            continue

        # replace any existing trades for this date (idempotent re-sync)
        existing = db.get_session(day)
        if existing:
            db.delete_synced_trades(existing["id"])

        unresolved = sum(1 for t in trades if t.get("unresolved"))
        notes = "synced from robinhood"
        if unresolved:
            notes += f" | INCOMPLETE: {unresolved} unresolved leg(s), P&L understated"
            incomplete.append(day)

        try:
            res = ingest_manual_session(
                day=day,
                trades=trades,
                notes=notes,
                grade=graded,
            )
            if "error" not in res:
                session_count += 1
                trade_count += len(trades)
        except Exception as e:
            errors.append(f"{day}: {e}")

    return {
        "sessions": session_count,
        "trades": trade_count,
        "incomplete": incomplete,
        "errors": errors,
    }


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
            trades=trades,   # lets the cap see scale-outs as one position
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


def ingest_robinhood_session(target_date: str = None, account_number: str = None,
                             profile: str = None) -> Dict:
    """
    Single-day sync of the given account (defaults to the active account):
    pull from RH, run compliance if graded, save to DB.
    """
    target_date = target_date or date.today().isoformat()

    account_number = account_number or db.get_active_account()
    if not account_number:
        return {"error": "No active account. Run `j sync` first to choose one."}

    data = sync_account_history(account_number, profile=profile)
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


def ingest_robinhood_range(start: str, end: str, account_number: str = None,
                           profile: str = None) -> Dict:
    """Sync every trading day between start and end (inclusive), in ONE fetch.

    sync_account_history already returns the account's whole history keyed by
    date, so filling a month costs the same single login as filling one day.
    Doing this per-day would re-fetch the entire order book once per square on
    the calendar — and re-trigger MFA on a stale session every time.

    Days in the window that the broker has no trades for are left alone rather
    than blanked: "no trades that day" and "not synced yet" look identical in
    the database, and wiping would turn a fetch hiccup into lost history.
    """
    if start > end:
        raise ValueError("start must be on or before end")

    account_number = account_number or db.get_active_account()
    if not account_number:
        return {"error": "No active account. Run `j sync` first to choose one."}

    data = sync_account_history(account_number, profile=profile)
    if "error" in data:
        return data

    graded = account_number == db.get_graded_account()
    days = sorted(d for d in data["trade_map"] if start <= d <= end)
    written, trades = [], 0
    for day in days:
        day_trades = data["trade_map"][day]
        if not day_trades:
            continue
        existing = db.get_session(day)
        if existing:
            db.delete_synced_trades(existing["id"])
        result = ingest_manual_session(day=day, trades=day_trades,
                                       notes="synced from robinhood", grade=graded)
        if "error" in result:
            return {"error": f"{day}: {result['error']}"}
        written.append(day)
        trades += len(day_trades)

    return {
        "account_number": account_number,
        "start": start,
        "end": end,
        "dates": written,
        "days": len(written),
        "trade_count": trades,
        "incomplete_dates": [d for d in data.get("incomplete_dates", [])
                             if start <= d <= end],
    }
