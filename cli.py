#!/usr/bin/env python3
"""
journal — Dante's trading discipline engine
Usage: python -m journal.cli [command] [options]

Commands:
  log       Log a session or individual trades interactively
  add       Quick-add a single trade to today's session
  close     Close today's session and run compliance check
  review    Generate AI post-session review (D's voice)
  preflight Pre-session warning — patterns + weekly status
  patterns  Show detected behavioral patterns
  history   Session history with compliance stats
  sync      Sync option trades from a chosen Robinhood account (verified)
  accounts  List accounts, set nicknames / graded account
  login     Save Robinhood credentials
  stats     Overall stats and compliance rate
"""

import sys
import os
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import click

# ── Rich setup ────────────────────────────────────────────────────────────────
try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich import box
    HAS_RICH = True
except ImportError:
    HAS_RICH = False

from . import db
from .rules import (
    check_session, DAILY_TARGET, DAILY_STOP_HARD, DAILY_STOP_SOFT,
    WEEKLY_TARGET, MONTHLY_TARGET, summarize_violations
)
from .patterns import run_pattern_scan, get_preflight_warnings
from . import ingest

console = Console() if HAS_RICH else None


def p(msg: str, style: str = "") -> None:
    if console:
        console.print(msg, style=style if style else "")
    else:
        click.echo(msg)


def rule_badge(ok: bool) -> str:
    return "[green]✓[/green]" if ok else "[red]✗[/red]"


def pnl_color(pnl: float) -> str:
    if pnl >= 50:
        return f"[bold green]+${pnl:.2f}[/bold green]"
    elif pnl > 0:
        return f"[green]+${pnl:.2f}[/green]"
    elif pnl == 0:
        return f"[white]${pnl:.2f}[/white]"
    elif pnl >= -35:
        return f"[yellow]${pnl:.2f}[/yellow]"
    else:
        return f"[bold red]${pnl:.2f}[/bold red]"


def account_header() -> str:
    """One-line label for the account the journal currently represents."""
    active = db.get_active_account()
    if not active:
        return "[dim]Journal: no account synced yet — run `j sync`[/dim]"
    nick = db.get_account_nicknames().get(active)
    graded = " [green]· graded[/green]" if active == db.get_graded_account() else ""
    label = nick or "account"
    return f"[bold]Journal:[/bold] {label} (#…{active[-4:]}){graded}"


def _print_preview_table(data: dict, acct_label: str, graded: bool) -> None:
    """Render the dry-run trade preview the user verifies against Robinhood."""
    flat = data["flat"]
    grade_tag = "[green]yes[/green]" if graded else "[dim]no[/dim]"
    p(f"\n[bold]ACCOUNT:[/bold] {acct_label}   [dim]graded:[/dim] {grade_tag}")

    if not flat:
        p("[yellow]No filled option trades found for this account.[/yellow]")
        return

    if HAS_RICH:
        table = Table(box=box.SIMPLE_HEAVY)
        table.add_column("Date")
        table.add_column("Sym")
        table.add_column("Type")
        table.add_column("Qty", justify="right")
        table.add_column("P&L", justify="right")
        table.add_column("Running", justify="right")
        table.add_column("Order")
        running = 0.0
        for t in flat:
            running += t["pnl"]
            order_id = t.get("notes", "").replace("order:", "").split()[0] if t.get("notes") else ""
            table.add_row(
                t["date"], t.get("symbol", ""), t.get("side", ""),
                f"{t.get('qty', 0):g}",
                pnl_color(t["pnl"]), pnl_color(round(running, 2)), order_id,
            )
        console.print(table)
    else:
        running = 0.0
        for t in flat:
            running += t["pnl"]
            click.echo(f"{t['date']}  {t.get('symbol',''):5} {t.get('side',''):4} "
                       f"x{t.get('qty',0):g}  ${t['pnl']:+.2f}  (run ${running:+.2f})")

    p(f"\n[bold]TOTAL: {pnl_color(data['total_pnl'])}[/bold]   "
      f"({data['trade_count']} trades, {data['day_count']} days)")


def _pick_account():
    """Interactive account picker. Returns account_number or None."""
    p("[dim]Loading Robinhood accounts…[/dim]")
    res = ingest.list_accounts()
    if "error" in res:
        p(f"[red]{res['error']}[/red]")
        return None
    accounts = res["accounts"]
    if not accounts:
        p("[red]No accounts found.[/red]")
        return None

    p("\n[bold]YOUR ROBINHOOD ACCOUNTS[/bold]")
    for i, a in enumerate(accounts, 1):
        nick = f" [cyan]{a['nickname']}[/cyan]" if a["nickname"] else ""
        oc = a["option_order_count"]
        oc_txt = f"{oc} option orders" if oc >= 0 else "option count n/a"
        marks = []
        if a["is_active"]:
            marks.append("[green]active[/green]")
        if a["is_graded"]:
            marks.append("[yellow]graded[/yellow]")
        mark_txt = f"  ({', '.join(marks)})" if marks else ""
        p(f"  [{i}] #…{a['masked']}  {a['acct_type']}{nick}  [dim]{oc_txt}[/dim]{mark_txt}")

    choice = click.prompt("\nPick account #", type=int, default=1)
    if choice < 1 or choice > len(accounts):
        p("[red]Invalid choice.[/red]")
        return None
    chosen = accounts[choice - 1]
    number = chosen["account_number"]

    # First time seeing this account → name it + decide grading
    if not chosen["nickname"]:
        nickname = click.prompt("Name this account (e.g. options / longterm / roth)").strip().lower()
        if nickname:
            db.set_account_nickname(number, nickname)
        if click.confirm("Apply your 0DTE compliance rules ($100/-$75) to this account?", default=False):
            db.set_graded_account(number)
    return number


# ── CLI ───────────────────────────────────────────────────────────────────────

@click.group()
def cli():
    """D's trading journal and discipline engine."""
    pass


@cli.command()
@click.option("--date", "-d", "day", default=None, help="Date (YYYY-MM-DD), defaults to today")
def log(day):
    """Interactive session logger — enter trades one by one."""
    day = day or date.today().isoformat()

    p(f"\n[bold]SESSION LOG — {day}[/bold]", "bold")
    p("Enter trades. Type 'done' when finished.\n")

    trades = []
    trade_num = 1
    running_pnl = 0.0

    while True:
        p(f"[dim]Running P&L: {pnl_color(running_pnl)} | Trade #{trade_num}[/dim]")
        symbol = click.prompt("  Symbol (SPX/QQQ/done)", default="SPX").strip().upper()
        if symbol == "DONE":
            break

        side = click.prompt("  Side (call/put)", default="call").strip().lower()
        pnl_str = click.prompt("  P&L ($)", default="0")
        try:
            pnl = float(pnl_str.replace("$", "").replace("+", ""))
        except ValueError:
            p("[red]Invalid P&L. Try again.[/red]")
            continue

        entry_time = click.prompt("  Entry time (HH:MM or blank)", default="").strip()
        exit_time = click.prompt("  Exit time (HH:MM or blank)", default="").strip()
        trade_notes = click.prompt("  Notes (or blank)", default="").strip()

        trades.append({
            "symbol": symbol,
            "side": side,
            "pnl": pnl,
            "entry_time": entry_time,
            "exit_time": exit_time,
            "notes": trade_notes,
        })
        running_pnl += pnl
        trade_num += 1

        p(f"  [dim]→ trade added. Running: {pnl_color(running_pnl)}[/dim]")

        # real-time rule alerts
        if running_pnl >= DAILY_TARGET and not any(
            t["pnl"] != 0 for t in trades[:-1]
            if sum(x["pnl"] for x in trades[:trades.index(t)+1]) >= DAILY_TARGET
        ):
            p(f"\n  [bold green]⚡ TARGET HIT — ${running_pnl:.2f}. STOP NOW.[/bold green]")
            p(f"  [dim]System says: close the app. Done for the day.[/dim]\n")
        elif running_pnl <= DAILY_STOP_HARD:
            p(f"\n  [bold red]🚨 HARD STOP HIT — ${running_pnl:.2f}. STOP NOW.[/bold red]")
            p(f"  [dim]System says: walk away. No more trades today.[/dim]\n")
        elif running_pnl <= DAILY_STOP_SOFT:
            p(f"\n  [yellow]⚠ Soft stop zone — ${running_pnl:.2f}. Consider stopping.[/yellow]\n")

    if not trades:
        p("[dim]No trades logged.[/dim]")
        return

    session_notes = click.prompt("\nSession notes (or blank)", default="").strip()

    # ingest
    from datetime import datetime as _dt
    dt = _dt.strptime(day, "%Y-%m-%d")
    week_start = (dt - __import__("datetime").timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
    weekly_before = db.get_weekly_pnl(week_start)

    result_data = ingest.ingest_manual_session(
        day=day,
        trades=trades,
        notes=session_notes,
        weekly_pnl_before=weekly_before,
    )

    _print_session_result(result_data)


@cli.command()
@click.option("--pnl", "-p", type=float, required=True, help="Trade P&L (e.g. 35 or -20)")
@click.option("--symbol", "-s", default="SPX")
@click.option("--side", default="call")
@click.option("--entry", default="", help="Entry time HH:MM")
@click.option("--exit", "exit_t", default="", help="Exit time HH:MM")
@click.option("--date", "-d", "day", default=None)
@click.option("--notes", "-n", default="")
def add(pnl, symbol, side, entry, exit_t, day, notes):
    """Quick-add a single trade to a session."""
    day = day or date.today().isoformat()

    # get or create session
    session = db.get_session(day)
    if not session:
        session_id = db.upsert_session(day=day, total_pnl=0, trade_count=0)
    else:
        session_id = session["id"]

    existing_trades = db.get_trades(session_id)
    trade_num = len(existing_trades) + 1
    current_pnl = sum(t["pnl"] for t in existing_trades)
    new_pnl = current_pnl + pnl

    db.add_trade(
        session_id=session_id,
        symbol=symbol.upper(),
        side=side.lower(),
        pnl=pnl,
        entry_time=entry,
        exit_time=exit_t,
        trade_num=trade_num,
        notes=notes,
    )

    # update session total
    db.upsert_session(
        day=day,
        total_pnl=new_pnl,
        trade_count=trade_num,
        target_hit=new_pnl >= DAILY_TARGET,
        notes=db.get_session(day)["notes"] if db.get_session(day) else "",
    )

    color_pnl = pnl_color(pnl)
    running_color = pnl_color(new_pnl)
    p(f"[dim]Trade #{trade_num}[/dim]  {symbol.upper()} {side}  {color_pnl}  →  Running: {running_color}")

    if new_pnl >= DAILY_TARGET:
        p(f"[bold green]⚡ TARGET HIT — +${new_pnl:.2f}. STOP NOW.[/bold green]")
    elif new_pnl <= DAILY_STOP_HARD:
        p(f"[bold red]🚨 HARD STOP — ${new_pnl:.2f}. WALK AWAY.[/bold red]")
    elif new_pnl <= DAILY_STOP_SOFT:
        p(f"[yellow]⚠ Soft stop zone. Consider stopping.[/yellow]")


@cli.command()
@click.option("--date", "-d", "day", default=None)
def close(day):
    """Close today's session — run compliance check and run pattern scan."""
    day = day or date.today().isoformat()
    session = db.get_session(day)

    if not session:
        p(f"[yellow]No session found for {day}. Use 'journal log' to log trades first.[/yellow]")
        return

    trades = db.get_trades(session["id"])
    if not trades:
        p("[yellow]No trades in this session.[/yellow]")
        return

    # rebuild compliance
    running = []
    cumulative = 0.0
    for t in trades:
        cumulative += t["pnl"]
        running.append(round(cumulative, 2))

    from datetime import datetime as _dt
    dt = _dt.strptime(day, "%Y-%m-%d")
    week_start = (dt - __import__("datetime").timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
    weekly_before = db.get_weekly_pnl(week_start) - session["total_pnl"]

    result = check_session(
        total_pnl=session["total_pnl"],
        trade_count=session["trade_count"],
        running_pnl_sequence=running,
        weekly_pnl_before=weekly_before,
    )

    # update session with compliance data
    db.upsert_session(
        day=day,
        total_pnl=session["total_pnl"],
        trade_count=session["trade_count"],
        target_hit=result.target_hit,
        stopped_correctly=result.stopped_correctly,
        hard_stop_triggered=result.hard_stop_triggered,
        hard_stop_honored=result.hard_stop_honored,
        notes=session["notes"],
    )

    # save violations
    session_id = db.get_session(day)["id"]
    for v in result.violations:
        db.add_violation(session_id, day, v.rule, v.description, v.severity)

    # run pattern scan
    run_pattern_scan(day)

    weekly_pnl = db.get_weekly_pnl(week_start)
    monthly_pnl = db.get_monthly_pnl(dt.strftime("%Y-%m"))

    _print_close(day, session["total_pnl"], trades, running, result, weekly_pnl, monthly_pnl)


@cli.command()
@click.option("--date", "-d", "day", default=None)
def review(day):
    """Generate AI post-session review (D's voice via Claude)."""
    day = day or date.today().isoformat()
    session = db.get_session(day)

    if not session:
        p(f"[yellow]No session for {day}. Log trades first.[/yellow]")
        return

    from .review import generate_review
    p(f"\n[bold]SESSION REVIEW — {day}[/bold]\n")
    result = generate_review(day=day, stream=True)
    if result and result.startswith("[ERROR]"):
        p(f"[red]{result}[/red]")


@cli.command()
@click.option("--date", "-d", "day", default=None)
def preflight(day):
    """Pre-session briefing — patterns, weekly status, today's risk."""
    day = day or date.today().isoformat()

    # check weekly target
    from datetime import datetime as _dt
    dt = _dt.strptime(day, "%Y-%m-%d")
    week_start = (dt - __import__("datetime").timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
    weekly_pnl = db.get_weekly_pnl(week_start)
    monthly_pnl = db.get_monthly_pnl(dt.strftime("%Y-%m"))

    p(f"\n[bold]PREFLIGHT — {day}[/bold]")
    p(f"  Weekly:  {pnl_color(weekly_pnl)} / ${WEEKLY_TARGET:.0f}")
    p(f"  Monthly: {pnl_color(monthly_pnl)} / ${MONTHLY_TARGET:.0f}")

    if weekly_pnl >= WEEKLY_TARGET:
        p(f"\n[bold red]🛑 WEEKLY TARGET HIT. DO NOT TRADE TODAY.[/bold red]")
        p(f"   You've made +${weekly_pnl:.2f} this week. The system says you're done.")

    # patterns
    patterns = db.get_active_patterns()
    if patterns:
        p(f"\n[bold yellow]ACTIVE PATTERNS[/bold yellow]")
        for p_row in patterns[:5]:
            icon = "🚨" if p_row["occurrences"] >= 3 else "⚠️"
            p(f"  {icon} [{p_row['occurrences']}x] {p_row['description']}")

    # AI preflight
    p(f"\n[bold]D's ASSESSMENT[/bold]")
    from .review import generate_preflight
    assessment = generate_preflight(today=day)
    p(assessment)


@cli.command()
def patterns():
    """Show all detected behavioral patterns."""
    all_patterns = db.get_all_patterns()

    if not all_patterns:
        p("[dim]No patterns detected yet. Need more session data.[/dim]")
        return

    p("\n[bold]BEHAVIORAL PATTERNS[/bold]")

    if HAS_RICH:
        table = Table(box=box.SIMPLE_HEAVY, show_header=True)
        table.add_column("Pattern", style="bold")
        table.add_column("Occurrences", justify="center")
        table.add_column("Last Seen")
        table.add_column("Status")
        table.add_column("Description")

        for row in all_patterns:
            status = "[green]active[/green]" if row["active"] else "[dim]resolved[/dim]"
            occ = f"[red]{row['occurrences']}[/red]" if row["occurrences"] >= 3 else str(row["occurrences"])
            table.add_row(
                row["pattern_key"].replace("_", " "),
                occ,
                row["last_seen"] or "—",
                status,
                row["description"][:80] + ("…" if len(row["description"]) > 80 else ""),
            )
        console.print(table)
    else:
        for row in all_patterns:
            click.echo(f"\n[{row['occurrences']}x] {row['pattern_key']}")
            click.echo(f"  {row['description']}")
            click.echo(f"  Last seen: {row['last_seen']} | Active: {bool(row['active'])}")


@cli.command()
@click.option("--limit", "-n", default=20, help="Number of sessions to show")
def history(limit):
    """Show session history with compliance indicators."""
    sessions = db.get_sessions(limit=limit)

    if not sessions:
        p("[dim]No sessions logged yet.[/dim]")
        return

    p(account_header())
    p(f"\n[bold]SESSION HISTORY (last {min(limit, len(sessions))})[/bold]")

    if HAS_RICH:
        table = Table(box=box.SIMPLE_HEAVY)
        table.add_column("Date")
        table.add_column("P&L", justify="right")
        table.add_column("Trades", justify="center")
        table.add_column("Target", justify="center")
        table.add_column("Stopped", justify="center")
        table.add_column("Hard Stop", justify="center")
        table.add_column("Violations")

        for s in sessions:
            violations = db.get_violations(s["id"])
            v_count = len(violations)
            v_text = f"[red]{v_count}[/red]" if v_count > 0 else "[dim]—[/dim]"

            target_badge = "[green]✓[/green]" if s["target_hit"] else "[dim]—[/dim]"
            stop_badge = (
                "[green]✓[/green]" if s["stopped_correctly"]
                else ("[red]✗[/red]" if s["target_hit"] else "[dim]—[/dim]")
            )
            hs_badge = (
                "[red]✗ BROKE[/red]" if (s["hard_stop_triggered"] and not s["hard_stop_honored"])
                else ("[yellow]HIT[/yellow]" if s["hard_stop_triggered"] else "[dim]—[/dim]")
            )

            table.add_row(
                s["date"],
                pnl_color(s["total_pnl"]),
                str(s["trade_count"]),
                target_badge,
                stop_badge,
                hs_badge,
                v_text,
            )
        console.print(table)
    else:
        for s in sessions:
            icon = "✓" if s["stopped_correctly"] else ("✗" if s["target_hit"] else " ")
            click.echo(f"{s['date']}  {icon}  ${s['total_pnl']:+.2f}  ({s['trade_count']} trades)")

    # summary stats
    stats = db.get_compliance_stats(days=30)
    if stats.get("total_sessions"):
        total = stats["total_sessions"]
        hit = stats.get("targets_hit") or 0
        stopped = stats.get("stopped_correctly") or 0
        p(f"\n[bold]30-DAY STATS[/bold]")
        p(f"  Sessions:        {total}")
        p(f"  Target days:     {hit}/{total} ({100*hit//total}%)")
        p(f"  Stopped on time: {stopped}/{hit if hit else 1} ({100*stopped//max(hit,1)}% of target days)")
        p(f"  Total P&L:       {pnl_color(stats.get('total_pnl') or 0)}")
        p(f"  Avg per day:     {pnl_color(stats.get('avg_pnl') or 0)}")
        p(f"  Best day:        {pnl_color(stats.get('best_day') or 0)}")
        p(f"  Worst day:       {pnl_color(stats.get('worst_day') or 0)}")
        p(f"  Avg trades/day:  {stats.get('avg_trades', 0):.1f}")


@cli.command()
@click.option("--account", "-a", "account", default=None,
              help="Account nickname or number tail (skips the picker)")
@click.option("--date", "-d", "day", default=None,
              help="Single-day top-up of the ACTIVE account only")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip write confirmation")
def sync(account, day, yes):
    """Sync option trades from a chosen Robinhood account (verified, one account at a time)."""

    # ── Single-day top-up of the active account ──
    if day:
        active = db.get_active_account()
        if not active:
            p("[red]No active account. Run `j sync` (no --date) to choose one first.[/red]")
            return
        p(f"[dim]Syncing {day} for active account #…{active[-4:]}…[/dim]")
        result = ingest.ingest_robinhood_session(day, account_number=active)
        if "error" in result:
            p(f"[red]{result['error']}[/red]")
            return
        if "message" in result:
            p(f"[yellow]{result['message']}[/yellow]")
            return
        _print_session_result(result)
        return

    # ── Full account import (pick → preview → confirm → write) ──
    if account:
        number = ingest.resolve_account(account)
        if not number:
            p(f"[red]No account matches '{account}'. Run `j accounts` to see options.[/red]")
            return
    else:
        number = _pick_account()
        if not number:
            return

    nicknames = db.get_account_nicknames()
    acct_label = f"{nicknames.get(number, 'account')} (#…{number[-4:]})"

    p(f"[dim]Fetching option history for {acct_label}…[/dim]")
    data = ingest.sync_account_history(number)
    if "error" in data:
        p(f"[red]{data['error']}[/red]")
        return

    graded = number == db.get_graded_account()
    _print_preview_table(data, acct_label, graded)

    if data["trade_count"] == 0:
        return

    # Replace guard — clear data belonging to a different (or legacy merged) account
    active = db.get_active_account()
    existing_sessions = len(db.get_sessions(limit=100000))
    needs_replace = (active != number) and existing_sessions > 0
    if needs_replace:
        if active:
            cur = f"{nicknames.get(active, 'account')} #…{active[-4:]}"
        else:
            cur = "legacy mixed-account data"
        if not click.confirm(
            f"\n[!] This REPLACES the current journal ({cur}, {existing_sessions} "
            f"sessions) with {acct_label}. Continue?",
            default=False,
        ):
            p("[yellow]Aborted. Nothing changed.[/yellow]")
            return

    if not yes and not click.confirm("\nWrite these trades to the journal?", default=False):
        p("[yellow]Aborted. Nothing changed.[/yellow]")
        return

    if needs_replace:
        db.wipe_all_trade_data()
    db.set_active_account(number)

    res = ingest.write_trade_map(data["trade_map"], graded=graded)
    p(f"\n[green]Synced {res['sessions']} sessions, {res['trades']} trades "
      f"for {acct_label}.[/green]")
    if not graded:
        p("[dim]Stored as P&L record only (compliance rules not applied).[/dim]")
    if res.get("errors"):
        p(f"[yellow]{len(res['errors'])} date(s) had errors: {res['errors'][:3]}[/yellow]")


@cli.command()
@click.option("--import-history", is_flag=True, default=False, help="Import all trade history after login")
def login(import_history):
    """Authenticate with Robinhood and store session (handles MFA)."""
    username = click.prompt("Robinhood username/email")
    password = click.prompt("Robinhood password", hide_input=True)

    try:
        import robin_stocks.robinhood as rh
    except ImportError:
        p("[red]robin_stocks not installed. Run: pip install robin_stocks[/red]")
        return

    # Clear stale pickle before fresh login
    from pathlib import Path
    pickle_path = Path.home() / ".tokens" / "robinhood.pickle"
    if pickle_path.exists():
        try:
            pickle_path.unlink()
        except Exception:
            pass

    p("[dim]Logging in — enter MFA code if prompted...[/dim]")
    try:
        rh.login(username, password, expiresIn=86400, store_session=True)
        ingest.save_rh_creds(username, password)
        p("[green]Authenticated and session stored.[/green]")
    except Exception as e:
        p(f"[red]Login failed: {e}[/red]")
        return

    if import_history or click.confirm("\nImport option history from an account now?", default=True):
        # Route through the account-scoped, verified flow — no merged import.
        ctx = click.get_current_context()
        ctx.invoke(sync)


@cli.command()
@click.option("--rename", "rename", nargs=2, default=None,
              metavar="ACCT NAME", help="Set a nickname: --rename 7844 longterm")
@click.option("--set-graded", "set_graded", default=None,
              metavar="ACCT", help="Designate the 0DTE-graded account")
def accounts(rename, set_graded):
    """List Robinhood accounts, or rename / set the graded account."""
    if rename:
        selector, name = rename
        number = ingest.resolve_account(selector)
        if not number:
            p(f"[red]No account matches '{selector}'.[/red]")
            return
        db.set_account_nickname(number, name.strip().lower())
        p(f"[green]#…{number[-4:]} → '{name.strip().lower()}'[/green]")
        return

    if set_graded:
        number = ingest.resolve_account(set_graded)
        if not number:
            p(f"[red]No account matches '{set_graded}'.[/red]")
            return
        db.set_graded_account(number)
        p(f"[green]Graded account set to #…{number[-4:]}.[/green]")
        return

    res = ingest.list_accounts()
    if "error" in res:
        p(f"[red]{res['error']}[/red]")
        return
    p("\n[bold]ROBINHOOD ACCOUNTS[/bold]")
    for a in res["accounts"]:
        nick = f" [cyan]{a['nickname']}[/cyan]" if a["nickname"] else " [dim](unnamed)[/dim]"
        oc = a["option_order_count"]
        oc_txt = f"{oc} option orders" if oc >= 0 else "n/a"
        marks = []
        if a["is_active"]:
            marks.append("[green]● active[/green]")
        if a["is_graded"]:
            marks.append("[yellow]graded[/yellow]")
        mark_txt = f"  {' '.join(marks)}" if marks else ""
        p(f"  #…{a['masked']}  {a['acct_type']}{nick}  [dim]{oc_txt}[/dim]{mark_txt}")


@cli.command("sync-all")
def sync_all():
    """Alias for `sync` — full verified import of a chosen account."""
    ctx = click.get_current_context()
    ctx.invoke(sync)


@cli.command()
def stats():
    """Overall performance and compliance stats."""
    p(account_header())
    for period, days in [("30-day", 30), ("7-day", 7), ("All time", 365*5)]:
        s = db.get_compliance_stats(days=days)
        if not s.get("total_sessions"):
            continue
        total = s["total_sessions"]
        hit = s.get("targets_hit") or 0
        stopped = s.get("stopped_correctly") or 0
        p(f"\n[bold]{period}[/bold]")
        p(f"  P&L:    {pnl_color(s.get('total_pnl') or 0)}")
        p(f"  Target days:  {hit}/{total}  ({100*hit//total}%)")
        p(f"  Rule compliance: {stopped}/{hit if hit else 1} stopped on time")

    # monthly P&L
    from datetime import datetime as _dt
    p(f"\n[bold]MONTHLY[/bold]")
    monthly = db.get_monthly_pnl(_dt.today().strftime("%Y-%m"))
    weekly_start = (_dt.today() - __import__("datetime").timedelta(days=_dt.today().weekday())).strftime("%Y-%m-%d")
    weekly = db.get_weekly_pnl(weekly_start)
    p(f"  This week:  {pnl_color(weekly)} / ${WEEKLY_TARGET:.0f}")
    p(f"  This month: {pnl_color(monthly)} / ${MONTHLY_TARGET:.0f}")

    # patterns
    active = db.get_active_patterns()
    if active:
        p(f"\n[bold red]ACTIVE PATTERNS ({len(active)})[/bold red]")
        for pat in active[:3]:
            p(f"  [{pat['occurrences']}x] {pat['description'][:100]}")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _print_session_result(result_data: dict) -> None:
    if "error" in result_data:
        p(f"[red]{result_data['error']}[/red]")
        return

    day = result_data.get("date", "")
    total_pnl = result_data.get("total_pnl", 0)
    trade_count = result_data.get("trade_count", 0)
    compliance = result_data.get("compliance")

    if compliance:
        _print_compliance(day, total_pnl, trade_count, compliance)
    else:
        p(f"\n[bold]SESSION LOGGED — {day}[/bold]")
        p(f"  P&L:    {pnl_color(total_pnl)}")
        p(f"  Trades: {trade_count}")


def _progress_bar(current: float, target: float, width: int = 10) -> str:
    pct = min(current / target, 1.0) if target > 0 else 0
    filled = int(pct * width)
    bar = "█" * filled + "░" * (width - filled)
    return f"[{bar}] {int(pct * 100)}%"


def _print_close(day: str, total_pnl: float, trades: list, running: list, result, weekly_pnl: float, monthly_pnl: float) -> None:
    trade_count = len(trades)
    status = "[bold green]✓ CLEAN[/bold green]" if result.green else "[bold red]✗ VIOLATIONS[/bold red]"
    p(f"\n{status}  —  {day}")
    p(f"  P&L:    {pnl_color(total_pnl)}   |   Trades: {trade_count}")

    # peak / giveback
    peak = max(running) if running else 0
    giveback = round(peak - total_pnl, 2)
    if peak > 0 and giveback > 0.01:
        p(f"  Peak:   {pnl_color(peak)}   →   gave back [red]${giveback:.2f}[/red]")

    # trade breakdown
    p(f"\n[bold]TRADES[/bold]")
    target_hit_at = None
    for i, (t, cum) in enumerate(zip(trades, running), 1):
        entry_time = t["entry_time"] or ""
        exit_time = t["exit_time"] or ""
        timing = ""
        if entry_time and exit_time:
            timing = f"  {entry_time}→{exit_time}"
        elif exit_time:
            timing = f"  @{exit_time}"

        flag = ""
        if target_hit_at is None and cum >= DAILY_TARGET:
            target_hit_at = i
            flag = "  [bold green]← TARGET[/bold green]"
        elif target_hit_at is not None:
            flag = "  [red]← after target[/red]"
        elif cum <= DAILY_STOP_HARD:
            flag = "  [bold red]← HARD STOP[/bold red]"

        symbol = t["symbol"] or "UNK"
        side = t["side"] or ""
        p(f"  #{i}  {symbol} {side:<5}  {pnl_color(t['pnl']):>12}   running: {pnl_color(cum)}{timing}{flag}")

    # rules
    p(f"\n[bold]RULES[/bold]")
    p(f"  Target (+$50):     {rule_badge(result.target_hit)}")
    p(f"  Stopped correctly: {rule_badge(result.stopped_correctly)}")
    if result.hard_stop_triggered:
        p(f"  Hard stop honored: {rule_badge(result.hard_stop_honored)}")

    # violations
    if result.violations:
        p(f"\n[bold yellow]VIOLATIONS[/bold yellow]")
        for v in result.violations:
            icon = {"critical": "🚨", "high": "⚠️", "medium": "⚡", "low": "·"}.get(v.severity, "·")
            sev_color = {"critical": "red", "high": "red", "medium": "yellow", "low": "dim"}.get(v.severity, "white")
            p(f"  {icon} [{v.rule}] {v.description}", sev_color)

    # progress
    p(f"\n[bold]PROGRESS[/bold]")
    p(f"  Week:   {pnl_color(weekly_pnl)} / ${WEEKLY_TARGET:.0f}    {_progress_bar(weekly_pnl, WEEKLY_TARGET)}")
    p(f"  Month:  {pnl_color(monthly_pnl)} / ${MONTHLY_TARGET:.0f}   {_progress_bar(monthly_pnl, MONTHLY_TARGET)}")

    if weekly_pnl >= WEEKLY_TARGET:
        p(f"\n[bold red]WEEKLY TARGET HIT — do not trade the rest of the week.[/bold red]")

    # mini review
    p(f"\n[bold]MINI REVIEW[/bold]")
    review_lines = _mini_review(total_pnl, trade_count, peak, giveback, target_hit_at, result)
    for line in review_lines:
        p(f"  {line}")


def _mini_review(total_pnl: float, trade_count: int, peak: float, giveback: float, target_hit_at, result) -> list:
    """Generate 2–4 sharp actionable lines based on how the session actually went."""
    lines = []
    critical_viols = [v for v in result.violations if v.severity == "critical"]
    high_viols = [v for v in result.violations if v.severity == "high"]

    # ── Scenario: clean win, stopped on time ──────────────────────────────────
    if result.target_hit and result.stopped_correctly and not critical_viols and not high_viols:
        lines.append("[green]System followed. Hit the target, closed it out.[/green]")
        if giveback > 5:
            lines.append(f"Small giveback of ${giveback:.2f} before close — fine, but watch for that pattern.")
        lines.append("Replicate this: same entry quality, same exit discipline tomorrow.")
        return lines

    # ── Scenario: hit target, kept trading, gave back ─────────────────────────
    if result.target_hit and not result.stopped_correctly:
        pnl_at_target = None
        if target_hit_at and result.violations:
            for v in result.violations:
                if v.rule == "STOP_AT_TARGET":
                    pnl_at_target = peak  # peak is close enough
        trades_after = (trade_count - target_hit_at) if target_hit_at else "?"
        lines.append(f"[red]Hit the target then kept going — that's the core problem.[/red]")
        if giveback > 0.01:
            lines.append(f"Gave back ${giveback:.2f} from peak. That money was already yours.")
        lines.append(f"What to do: the second you hit +$50, close Robinhood. No review, no \"one more.\"")
        if total_pnl > 0:
            lines.append(f"Still green at ${total_pnl:.2f} — but you left a better result on the table.")
        return lines

    # ── Scenario: negative day, hard stop hit and honored ─────────────────────
    if result.hard_stop_triggered and result.hard_stop_honored:
        lines.append(f"[yellow]Took the loss, honored the hard stop. That's correct behavior.[/yellow]")
        lines.append(f"Ended ${total_pnl:.2f}. The system worked — you just had a bad read today.")
        lines.append("Tomorrow: smaller first trade, no revenge. Let the setup come to you.")
        return lines

    # ── Scenario: hard stop triggered but not honored ─────────────────────────
    if result.hard_stop_triggered and not result.hard_stop_honored:
        lines.append(f"[bold red]Blew past the hard stop and kept trading. This is the most damaging pattern.[/bold red]")
        lines.append(f"Ended ${total_pnl:.2f}. Should have closed at -$50, no exceptions.")
        lines.append("What to do: set a price alert at -$50 P&L so you can't ignore it.")
        return lines

    # ── Scenario: ended in soft stop zone, no hard stop ───────────────────────
    if total_pnl <= -35 and not result.hard_stop_triggered:
        lines.append(f"[yellow]Ended ${total_pnl:.2f} — inside the soft stop zone (-$35).[/yellow]")
        lines.append("Should have stopped a trade earlier. The preferred stop is -$20 to -$35.")
        lines.append("Check which trade pushed you past -$20 and ask if the setup was still valid at that point.")
        return lines

    # ── Scenario: profitable but overtraded ───────────────────────────────────
    overtrade_v = [v for v in result.violations if v.rule == "OVERTRADE"]
    if overtrade_v and total_pnl > 0:
        lines.append(f"[yellow]Green day but {trade_count} trades — above the 4-trade threshold.[/yellow]")
        lines.append("Extra trades add exposure without adding edge. More shots = more chances to give it back.")
        lines.append("Identify your best 1–2 setups today and ask if the rest were necessary.")
        return lines

    # ── Scenario: small loss, no major violations ─────────────────────────────
    if total_pnl < 0 and result.green:
        lines.append(f"Small loss day (${total_pnl:.2f}), no major rule breaks.")
        lines.append("These happen. The key is staying small and not chasing.")
        lines.append("Come back tomorrow with the same process — don't adjust size to recover.")
        return lines

    # ── Generic fallback ──────────────────────────────────────────────────────
    if result.violations:
        worst = critical_viols[0] if critical_viols else high_viols[0] if high_viols else result.violations[0]
        lines.append(f"Main issue today: [{worst.rule}].")
        lines.append("Fix that one thing and the rest of the day looks different.")
    else:
        lines.append("Session logged. Review the trade sequence for any patterns.")

    return lines


def _print_compliance(day: str, total_pnl: float, trade_count: int, result) -> None:
    p(f"\n[bold]{'✓ CLEAN' if result.green else '✗ VIOLATIONS'} — {day}[/bold]")
    p(f"  P&L:               {pnl_color(total_pnl)}")
    p(f"  Trades:            {trade_count}")
    p(f"  Target hit (+$50): {rule_badge(result.target_hit)}")
    p(f"  Stopped correctly: {rule_badge(result.stopped_correctly)}")

    if result.hard_stop_triggered:
        p(f"  Hard stop honored: {rule_badge(result.hard_stop_honored)}")

    if result.violations:
        p(f"\n[bold yellow]VIOLATIONS[/bold yellow]")
        for v in result.violations:
            sev_color = {"critical": "red", "high": "red", "medium": "yellow", "low": "dim"}.get(v.severity, "white")
            icon = {"critical": "🚨", "high": "⚠️", "medium": "⚡", "low": "·"}.get(v.severity, "·")
            p(f"  {icon} [{v.rule}] {v.description}", sev_color)
    else:
        p("  [green]No violations.[/green]")


if __name__ == "__main__":
    cli()
