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
import threading
import webbrowser
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import click

from .dash import access as dash_access, server as dash_server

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
    PER_TRADE_CAP, WEEKLY_TARGET, MONTHLY_TARGET, summarize_violations
)
from .patterns import run_pattern_scan, get_preflight_warnings
from . import ingest
from . import rh_auth

console = Console() if HAS_RICH else None


def p(msg: str, style: str = "") -> None:
    if console:
        console.print(msg, style=style if style else "")
    else:
        click.echo(msg)


def rule_badge(ok: bool) -> str:
    return "[green]✓[/green]" if ok else "[red]✗[/red]"


def pnl_color(pnl: float) -> str:
    # The bright-green band used to be the old $50 daily target. With no daily
    # target, it marks a day at or past the weekly goal's daily pace instead.
    if pnl >= WEEKLY_TARGET / 5:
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

    _print_sync_report(data)


def _print_sync_report(data) -> None:
    """
    Show exactly what the matcher could and couldn't account for. A total that
    silently omits unpairable legs is how the journal drifted thousands of
    dollars from the brokerage — so never print one without this beside it.
    """
    report = data.get("report")
    if report is None:
        return

    p("\n[bold]RECONCILIATION[/bold]")
    for line in report.summary_lines():
        if line.startswith(("UNRESOLVED", "SKIPPED")):
            p(f"  [yellow]{line}[/yellow]")
        elif line.startswith("⚠"):
            p(f"  [red]{line}[/red]")
        else:
            p(f"  [dim]{line}[/dim]")

    if report.clean:
        p("  [green]✓ every leg accounted for — compare this total to your "
          "Robinhood app[/green]")
        return

    dates = data.get("incomplete_dates") or []
    if dates:
        shown = ", ".join(dates[:6]) + (f" +{len(dates) - 6} more" if len(dates) > 6 else "")
        p(f"  [yellow]incomplete dates: {shown}[/yellow]")
    p("  [dim]Unresolved legs are stored with $0 P&L rather than a guess. "
      "The true total is this figure plus whatever those legs actually did.[/dim]")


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
@click.option("--account", "-A", "account_sel", default=None, metavar="NAME",
              help="Which account to operate on (nickname or number tail). "
                   "Defaults to the last one you used.")
def cli(account_sel):
    """D's trading journal and discipline engine."""
    if account_sel:
        number = db.resolve_registered(account_sel)
        if not number:
            known = ", ".join(
                e.get("nickname") or n for n, e in db.load_registry().items()
            ) or "none registered"
            raise click.ClickException(
                f"Unknown account {account_sel!r}. Known: {known}"
            )
        db.activate(number)
        db.set_last_account(number)
        return

    # No flag: reopen whatever was used last, so `j stats` is stable between runs.
    last = db.get_last_account()
    if last:
        db.activate(last)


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

        # Real-time rule alerts. There is no daily target to announce —
        # DAILY_TARGET is None on purpose — so the alerts that fire are the
        # ones the data supports: the per-trade cap and the daily stops.
        if pnl <= PER_TRADE_CAP:
            p(f"\n  [bold red]⚠ THAT TRADE LOST ${abs(pnl):.2f} — past your "
              f"${abs(PER_TRADE_CAP):.0f} cap.[/bold red]")
        if running_pnl <= DAILY_STOP_HARD:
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
        target_hit=DAILY_TARGET is not None and new_pnl >= DAILY_TARGET,
        notes=db.get_session(day)["notes"] if db.get_session(day) else "",
    )

    color_pnl = pnl_color(pnl)
    running_color = pnl_color(new_pnl)
    p(f"[dim]Trade #{trade_num}[/dim]  {symbol.upper()} {side}  {color_pnl}  →  Running: {running_color}")

    if pnl <= PER_TRADE_CAP:
        p(f"[bold red]⚠ Past the ${abs(PER_TRADE_CAP):.0f} per-trade cap "
          f"(${pnl:.2f}).[/bold red]")
    if new_pnl <= DAILY_STOP_HARD:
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
        trades=trades,   # lets the cap see scale-outs as one position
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
    # The metric the system scores: consecutive trading days with no
    # violations. Dollars are the outcome; this is the behaviour.
    streak = db.clean_day_streak()
    if streak is None:
        p(f"  Clean streak: [dim]not scored — this account isn't compliance-graded.[/dim]")
    elif streak:
        p(f"  Clean streak: [green]{streak} day{'s' if streak != 1 else ''}[/green] "
          f"with no violations — keep it.")
    else:
        p(f"  Clean streak: [dim]0 — last trading day raised a violation.[/dim]")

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
    sessions = db.get_sessions(limit=limit, traded_only=True)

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
        table.add_column("Clean", justify="center")
        table.add_column("Stopped", justify="center")
        table.add_column("Hard Stop", justify="center")
        table.add_column("Violations")

        for s in sessions:
            violations = db.get_violations(s["id"])
            v_count = len(violations)
            v_text = f"[red]{v_count}[/red]" if v_count > 0 else "[dim]—[/dim]"

            clean_badge = ("[green]✓[/green]" if v_count == 0
                           else "[red]✗[/red]")
            stop_badge = (
                "[green]✓[/green]" if s["stopped_correctly"] else "[dim]—[/dim]"
            )
            hs_badge = (
                "[red]✗ BROKE[/red]" if (s["hard_stop_triggered"] and not s["hard_stop_honored"])
                else ("[yellow]HIT[/yellow]" if s["hard_stop_triggered"] else "[dim]—[/dim]")
            )

            table.add_row(
                s["date"],
                pnl_color(s["total_pnl"]),
                str(s["trade_count"]),
                clean_badge,
                stop_badge,
                hs_badge,
                v_text,
            )
        console.print(table)
    else:
        for s in sessions:
            icon = "✓" if not db.get_violations(s["id"]) else "✗"
            click.echo(f"{s['date']}  {icon}  ${s['total_pnl']:+.2f}  ({s['trade_count']} trades)")

    # summary stats
    stats = db.get_compliance_stats(days=30)
    if stats.get("total_sessions"):
        total = stats["total_sessions"]
        clean = stats.get("clean_days") or 0
        p(f"\n[bold]30-DAY STATS[/bold]")
        p(f"  Trading days:    {total}")
        p(f"  Clean days:      {clean}/{total} ({100*clean//total}%)")
        p(f"  Total P&L:       {pnl_color(stats.get('total_pnl') or 0)}")
        p(f"  Avg per day:     {pnl_color(stats.get('avg_pnl') or 0)}")
        p(f"  Best day:        {pnl_color(stats.get('best_day') or 0)}")
        p(f"  Worst day:       {pnl_color(stats.get('worst_day') or 0)}")
        p(f"  Avg trades/day:  {stats.get('avg_trades', 0):.1f}")


RECONCILE_TOLERANCE = 1.00  # dollars; anything larger is a real accounting gap


def _print_trust_banner() -> None:
    """
    Every stats surface says whether the underlying P&L was ever checked against
    the broker. Unverified numbers looked exactly as authoritative as real ones —
    that is how a $6k accounting gap went unnoticed for months.
    """
    verified_at = db.get_meta("broker_verified_at", "")
    if verified_at:
        window = db.get_meta("broker_verified_window", "")
        p(f"[green]✓ reconciled with broker {verified_at[:10]}"
          f"{' — ' + window if window else ''}[/green]")
        return
    incomplete = sum(
        1 for s in db.get_sessions(limit=100000) if "INCOMPLETE" in (s["notes"] or "")
    )
    warn = "[yellow]⚠ NOT reconciled against your broker"
    if incomplete:
        warn += f" — {incomplete} session(s) flagged INCOMPLETE"
    p(warn + ". Run `j reconcile <broker total>`.[/yellow]")


def _parse_money(raw) -> Optional[float]:
    """
    Read a dollar figure the way a brokerage prints it: '-$3,397.00', '($3,397)',
    '+2754.00'. Returns None if it isn't a number.
    """
    if raw is None:
        return None
    s = str(raw).strip()
    negative = s.startswith("(") and s.endswith(")")
    if negative:
        s = s[1:-1]
    for ch in "$, +":
        s = s.replace(ch, "")
    if not s:
        return None
    try:
        val = float(s)
    except ValueError:
        return None
    return -abs(val) if negative else val


def _reconcile(journal_total: float, broker_total: float) -> tuple:
    """Compare journal P&L to the brokerage figure. Returns (ok, delta)."""
    delta = round(journal_total - broker_total, 2)
    return abs(delta) <= RECONCILE_TOLERANCE, delta


@cli.command(context_settings={"ignore_unknown_options": True})
@click.argument("broker_total")
@click.option("--since", default=None, help="Only compare sessions on/after this date (YYYY-MM-DD)")
@click.option("--label", default="", help="What the broker figure covers, e.g. '3mo realized'")
def reconcile(broker_total, since, label):
    """
    Check the journal against the number your broker shows. Records the result.

    The journal is only worth trusting when it ties out to Robinhood exactly.
    Run this after every sync:  j reconcile -3397 --since 2026-01-01

    BROKER_TOTAL accepts a leading '-' without needing a '--' separator, and
    tolerates the way brokerages format money: -$3,397.00 or ($3,397.00).
    """
    broker_total = _parse_money(broker_total)
    if broker_total is None:
        p("[red]Could not read that as a dollar amount.[/red]")
        return
    sessions = db.get_sessions(limit=100000)
    if since:
        sessions = [s for s in sessions if s["date"] >= since]
    if not sessions:
        p("[yellow]No sessions in that window. Run `j sync` first.[/yellow]")
        return

    journal_total = round(sum(s["total_pnl"] for s in sessions), 2)
    flagged = [s for s in sessions if "INCOMPLETE" in (s["notes"] or "")]
    ok, delta = _reconcile(journal_total, broker_total)

    window = f"since {since}" if since else "all time"
    p(f"\n[bold]RECONCILIATION — {window}[/bold]")
    p(f"  Journal:  {pnl_color(journal_total)}   ({len(sessions)} sessions)")
    p(f"  Broker:   {pnl_color(broker_total)}")
    p(f"  Delta:    {pnl_color(delta)}")

    if ok:
        db.set_meta("broker_verified_pnl", str(broker_total))
        db.set_meta("broker_verified_at", datetime.now().isoformat(timespec="seconds"))
        db.set_meta("broker_verified_window", label or window)
        p("\n  [green]✓ MATCH — journal ties out to the broker. "
          "Behavioral stats are trustworthy.[/green]")
        return

    scale = max(abs(broker_total), 1.0)
    if abs(delta) / scale <= 0.02:
        db.set_meta("broker_verified_pnl", str(broker_total))
        db.set_meta("broker_verified_at", datetime.now().isoformat(timespec="seconds"))
        db.set_meta("broker_verified_window", (label or window) + f" (±${abs(delta):,.2f})")
        p(f"\n  [green]✓ NEAR MATCH — off by ${abs(delta):,.2f} "
          f"({100*abs(delta)/scale:.1f}%).[/green]")
        p("  [dim]Small enough to be fees or a rounding boundary, not a structural "
          "gap. Behavioral stats are usable; the total is ±this much.[/dim]")
        return

    db.set_meta("broker_verified_pnl", "")
    db.set_meta("broker_verified_at", "")
    p(f"\n  [red]✗ MISMATCH — the journal is off by ${abs(delta):,.2f} "
      f"({100*abs(delta)/scale:.1f}%).[/red]")
    if flagged:
        p(f"  [yellow]{len(flagged)} session(s) are flagged INCOMPLETE. "
          f"Those are the likely source:[/yellow]")
        for s in flagged[:8]:
            p(f"    [dim]{s['date']}  {s['notes']}[/dim]")
    else:
        p("  [dim]No sessions are flagged, so the gap is not from unresolved "
          "legs — the fetch window probably misses orders. Widen it and re-sync.[/dim]")
    p("  [dim]Do not draw conclusions from stats/patterns/quant until this "
      "reads MATCH.[/dim]")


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
        result = ingest.ingest_robinhood_session(
            day, account_number=active, profile=db.get_account_login(active))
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
        number = db.resolve_registered(account) or ingest.resolve_account(account)
        if not number:
            p(f"[red]No account matches '{account}'. Run `j accounts` to see options.[/red]")
            return
    else:
        number = _pick_account()
        if not number:
            return

    # Switch to this account's own DB before touching anything.
    entry = db.load_registry().get(number)
    if entry is None:
        # Adopt a nickname this database already knows before asking again —
        # a pre-registry journal shouldn't re-prompt for what it has on file.
        known = db.get_account_nicknames().get(number)
        if known:
            entry = db.register_account(
                number, known, graded=(number == db.get_graded_account()))
        else:
            nick = click.prompt(
                "Name this account (e.g. options / longterm / roth)").strip().lower()
            graded = click.confirm(
                "Apply your 0DTE compliance rules to this account?", default=False)
            entry = db.register_account(number, nick or number[-4:], graded=graded)
    db.activate(number)
    db.set_account_nickname(number, entry["nickname"])
    if entry.get("graded"):
        db.set_graded_account(number)

    login_profile = db.get_account_login(number)
    nicknames = db.get_account_nicknames()
    acct_label = f"{nicknames.get(number, 'account')} (#…{number[-4:]})"
    via = f" via login '{login_profile}'" if login_profile else ""
    p(f"[dim]Fetching option history for {acct_label}{via} → "
      f"{db.active_db_name()}…[/dim]")
    data = ingest.sync_account_history(number, profile=login_profile)
    if "error" in data:
        p(f"[red]{data['error']}[/red]")
        return

    graded = number == db.get_graded_account()
    _print_preview_table(data, acct_label, graded)

    if data["trade_count"] == 0:
        return

    # Each account owns its own database file, so syncing one can never touch
    # another. Only a re-sync of THIS account replaces anything.
    active = db.get_active_account()
    existing_sessions = len(db.get_sessions(limit=100000))
    # Replace when this file already holds THIS account, or holds unclaimed
    # pre-registry data that this account is now taking ownership of.
    resyncing = existing_sessions > 0 and (active == number or not active)
    stale = active and active != number and existing_sessions > 0

    if stale:
        # Pre-registry data: this file holds a different account than the one
        # being synced. Never silently overwrite it.
        cur = f"{nicknames.get(active, 'account')} #…{active[-4:]}"
        p(f"\n[red]This database ({db.active_db_name()}) holds {cur} — "
          f"{existing_sessions} sessions.[/red]")
        p("[yellow]Refusing to overwrite it. Register the new account first:"
          "\n  j accounts[/yellow]")
        return

    if resyncing:
        owner = "existing" if active == number else "unclaimed legacy"
        p(f"\n[dim]Replacing {existing_sessions} {owner} session(s) in "
          f"{db.active_db_name()}.[/dim]")

    if not yes and not click.confirm("\nWrite these trades to the journal?", default=False):
        p("[yellow]Aborted. Nothing changed.[/yellow]")
        return

    if resyncing:
        db.wipe_all_trade_data()
    db.set_active_account(number)
    db.set_meta("last_account", number)

    res = ingest.write_trade_map(data["trade_map"], graded=graded)
    p(f"\n[green]Synced {res['sessions']} sessions, {res['trades']} trades "
      f"for {acct_label}.[/green]")
    if not graded:
        p("[dim]Stored as P&L record only (compliance rules not applied).[/dim]")
    if res.get("incomplete"):
        n = len(res["incomplete"])
        p(f"[yellow]{n} session(s) flagged INCOMPLETE — their P&L is understated "
          f"and excluded from any total you should trust.[/yellow]")
    if res.get("errors"):
        p(f"[yellow]{len(res['errors'])} date(s) had errors: {res['errors'][:3]}[/yellow]")


@cli.command()
@click.option("--import-history", is_flag=True, default=False, help="Import all trade history after login")
@click.option("--profile", "-p", default=None, metavar="NAME",
              help="Store this as a SECOND Robinhood login (e.g. -p longterm). "
                   "Omit for your main login.")
def login(import_history, profile):
    """Authenticate with Robinhood and store session (handles MFA).

    Accounts split across two Robinhood logins each need their own profile:

      j login                      # main login
      j login -p longterm          # the other one
      j accounts -p longterm       # list what it can see
    """
    if profile:
        p(f"[bold]Adding a second Robinhood login: '{profile}'[/bold]")
        p(f"[dim]Credentials → {ingest.creds_file(profile)}"
          f"\nSession     → {rh_auth.pickle_path(profile)}"
          f"\nYour main login is untouched.[/dim]\n")
    # click.prompt does not strip. A pasted email carrying a trailing space is
    # accepted by Robinhood's format check but fails the credential lookup, so
    # it surfaces as "Unable to log in with provided credentials" — identical
    # to a wrong password.
    username = click.prompt("Robinhood username/email").strip()
    password = click.prompt("Robinhood password", hide_input=True)

    try:
        import robin_stocks.robinhood as rh
    except ImportError:
        p("[red]robin_stocks not installed. Run: pip install robin_stocks[/red]")
        return

    # Clear stale pickle for THIS profile before a fresh login. Scoped by
    # profile — clearing the shared path would log out the other account.
    from pathlib import Path
    pickle_path = Path(rh_auth.pickle_path(profile))
    if pickle_path.exists():
        try:
            pickle_path.unlink()
        except Exception:
            pass

    mfa = click.prompt("Authenticator code (blank if you don't use app 2FA)",
                       default="", show_default=False).strip()

    # Fingerprint what we're about to send. Reveals paste damage without ever
    # printing the password; compare against your password manager.
    import hashlib
    pw_hash = hashlib.sha256(password.encode()).hexdigest()[:12]
    p(f"[dim]Sending: {username!r} | password len={len(password)} "
      f"sha256={pw_hash} ws={password != password.strip()}[/dim]")
    if password != password.strip():
        p("[yellow]Password has leading/trailing whitespace — that alone will fail.[/yellow]")

    p("[dim]Logging in...[/dim]")
    try:
        # Deliberately not rh.login() — it reports every failure as
        # KeyError: 'access_token' and discards Robinhood's actual response.
        rh_auth.login(username, password, mfa_code=mfa or None,
                      profile=profile,
                      echo=lambda m: p(f"[dim]{m}[/dim]"))
        # Verify the session really works before persisting credentials, or a
        # bad email gets cached and every later sync fails misleadingly.
        if not rh.load_basic_profile():
            raise RuntimeError("session not established — check email/password")
        ingest.save_rh_creds(username, password, profile=profile)
        p("[green]Authenticated and session stored.[/green]")
    except rh_auth.RHLoginError as e:
        p(f"[red]Login failed: {e}[/red]")
        if e.body:
            p(f"[dim]Robinhood said: {e.body}[/dim]")
        return
    except Exception as e:
        p(f"[red]Login failed: {e}[/red]")
        return

    if import_history or click.confirm("\nImport option history from an account now?", default=True):
        # Route through the account-scoped, verified flow — no merged import.
        ctx = click.get_current_context()
        ctx.invoke(sync)


def _print_registered() -> None:
    """Registered accounts, straight from accounts.json — no login needed."""
    reg = db.load_registry()
    if not reg:
        p("[dim]No accounts registered yet.[/dim]")
        return
    p("\n[bold]REGISTERED ACCOUNTS[/bold]  [dim](local)[/dim]")
    for number, e in sorted(reg.items(), key=lambda kv: kv[1].get("nickname") or ""):
        graded = " [yellow]graded[/yellow]" if e.get("graded") else ""
        dbfile = e.get("db", "?")
        exists = (db._db_dir() / dbfile).exists()
        state = "[dim]synced[/dim]" if exists else "[dim]not synced yet[/dim]"
        p(f"  #…{number[-4:]}  [cyan]{e.get('nickname','?')}[/cyan]  "
          f"[dim]{dbfile}[/dim]  {state}{graded}")
    p(f"\n[dim]Use: j -A <nickname> <command>[/dim]")


@cli.command()
@click.option("--add", "add", nargs=2, default=None, metavar="ACCT NAME",
              help="Register an account by number: --add 999887844 longterm")
@click.option("--graded/--not-graded", "add_graded", default=False,
              help="With --add: apply 0DTE compliance rules to it (default: no)")
@click.option("--rename", "rename", nargs=2, default=None,
              metavar="ACCT NAME", help="Set a nickname: --rename 7844 longterm")
@click.option("--set-graded", "set_graded", default=None,
              metavar="ACCT", help="Designate the 0DTE-graded account")
@click.option("--local", "local", is_flag=True, default=False,
              help="Show registered accounts without contacting Robinhood")
@click.option("--profile", "-p", default=None, metavar="NAME",
              help="Which Robinhood login to query (see `j login -p`)")
def accounts(add, add_graded, rename, set_graded, local, profile):
    """List Robinhood accounts, or add / rename / set the graded account."""
    if add:
        number, name = add
        number = number.strip().lstrip("#.…")
        if not number.isdigit() or len(number) < 8:
            p(f"[red]'{number}' is not a full account number.[/red]")
            p("[yellow]This needs the COMPLETE number (9 digits), not the "
              "masked last-4 that the app and `j accounts` display. "
              "A tail here would be sent to Robinhood as-is and every "
              "fetch would come back empty.[/yellow]")
            p("[dim]Run `j accounts` after `j login` — the picker registers "
              "the full number for you.[/dim]")
            return
        name = name.strip().lower()
        entry = db.register_account(number, name, graded=add_graded)
        p(f"[green]Registered #…{number[-4:]} as '{name}' "
          f"→ {entry['db']}[/green]")
        if not add_graded:
            p("[dim]Not graded — 0DTE compliance rules won't be applied.[/dim]")
        p(f"[dim]Next: j -A {name} sync[/dim]")
        return

    if local:
        _print_registered()
        return

    if rename:
        selector, name = rename
        number = db.resolve_registered(selector) or ingest.resolve_account(selector)
        if not number:
            p(f"[red]No account matches '{selector}'. Add it: "
              f"j accounts --add <number> {name}[/red]")
            return
        name = name.strip().lower()
        db.register_account(number, name,
                            graded=db.load_registry().get(number, {}).get("graded", False))
        db.set_account_nickname(number, name)
        p(f"[green]#…{number[-4:]} → '{name}'[/green]")
        return

    if set_graded:
        number = db.resolve_registered(set_graded) or ingest.resolve_account(set_graded)
        if not number:
            p(f"[red]No account matches '{set_graded}'.[/red]")
            return
        entry = db.load_registry().get(number, {})
        db.register_account(number, entry.get("nickname") or number[-4:], graded=True)
        db.set_graded_account(number)
        p(f"[green]Graded account set to #…{number[-4:]}.[/green]")
        return

    res = ingest.list_accounts(profile=profile)
    if "error" in res:
        p(f"[yellow]{res['error']}[/yellow]")
        _print_registered()
        return
    # Remember which login each account came from, so sync authenticates as the
    # right identity instead of failing with an empty fetch.
    for a in res["accounts"]:
        num = a["account_number"]
        entry = db.load_registry().get(num, {})
        db.register_account(num, entry.get("nickname") or a["masked"],
                            graded=entry.get("graded", False))
        db.set_account_login(num, profile)
    label = f"  [dim](login: {profile})[/dim]" if profile else ""
    p(f"\n[bold]ROBINHOOD ACCOUNTS[/bold]{label}")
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


def _warn_if_unreachable(ip, port):
    """Say so when the port is bound but the firewall is eating connections.

    Without this the phone just spins, the terminal looks healthy, and there
    is nothing anywhere to suggest the firewall is the reason.
    """
    if dash_server.lan_reachable(ip, port):
        return
    p(f"\n[!] Bound to {ip}:{port}, but nothing can connect to it.", "red")
    p("    macOS is blocking incoming connections to this Python. Allow it:",
      "yellow")
    p(f"    {dash_server.firewall_hint()}", "bold")
    p("    Then restart `j dash --lan`. (System Settings > Network > "
      "Firewall > Options also works.)", "dim")


def _print_qr(url):
    """Draw the URL as a QR block, or say nothing if qrcode isn't installed.

    A missing optional dependency must never stop the dashboard starting —
    the passcode is printed either way and can always be typed by hand.
    """
    try:
        import qrcode
    except ImportError:
        p("(pip install qrcode for a scannable code)", "dim")
        return
    code = qrcode.QRCode(border=1)
    code.add_data(url)
    code.make(fit=True)
    # invert=True gives dark-on-light modules, which is what a phone camera
    # expects; on a dark terminal the light modules are the printed blocks.
    code.print_ascii(invert=True)


@cli.command()
@click.option("--port", "-P", default=8765, help="Port to serve on (default 8765)")
@click.option("--no-open", "no_open", is_flag=True, default=False,
              help="Don't open a browser")
@click.option("--lan", is_flag=True, default=False,
              help="Also serve to your phone on this wifi, behind a passcode")
def dash(port, no_open, lan):
    """Open the visual dashboard — preflight, live and review.

    Loopback only by default. --lan puts it on the home network so a phone
    can reach it, gated by a passcode that is generated fresh each run.
    """
    account = db.current_account()
    try:
        dash_server.enforce_token_permissions()
    except PermissionError as exc:
        raise click.ClickException(f"Refusing to start: cannot secure ~/.tokens: {exc}")

    host = "0.0.0.0" if lan else "127.0.0.1"
    chosen = dash_server.free_port(port, host)
    if chosen != port:
        p(f"Port {port} busy — using {chosen}", "yellow")

    gate = origins = None
    ip = None
    if lan:
        ip = dash_server.lan_address()
        if not ip:
            raise click.ClickException(
                "No network address found — are you on wifi? "
                "Run without --lan to use the dashboard on this machine only.")
        gate = dash_access.Gate()
        origins = (ip,)

    httpd = dash_server.make_server(account, chosen, host=host, gate=gate,
                                    origins=origins or ())
    url = f"http://127.0.0.1:{chosen}"

    if lan:
        phone_url = f"http://{ip}:{chosen}"
        # The QR carries the passcode so the phone is unlocked by scanning.
        # The server redirects it straight back out of the address bar.
        p(f"\nDashboard on {url}", "green")
        p(f"On your phone:  {phone_url}", "green")
        p(f"Passcode:       {dash_access.grouped(gate.passcode)}", "bold")
        p("Scan to unlock — the code is already in the link:", "dim")
        _print_qr(f"{phone_url}/unlock?c={gate.passcode}")
        p("New passcode every start. Stopping the dashboard signs every "
          "device out.", "dim")
        p("Anyone on this wifi can reach the port — the passcode is what "
          "keeps them out.", "yellow")
        # Bound is not the same as reachable. The probe has to run against a
        # server that is already accepting, so it goes on a thread and reports
        # after serve_forever() has taken over the main one.
        threading.Thread(target=_warn_if_unreachable, args=(ip, chosen),
                         daemon=True).start()
    else:
        p(f"Dashboard on {url}  (loopback only — not reachable from your network)",
          "green")
    p("Ctrl-C to stop.", "dim")
    try:
        if not no_open:
            try:
                webbrowser.open(url)
            except Exception:
                p("Could not open a browser — visit the URL above.", "dim")
        httpd.serve_forever()
    except KeyboardInterrupt:
        p("\nStopped.", "dim")
    finally:
        httpd.server_close()


def _order_id(trade):
    """The broker order this fill belongs to, or None for a manual entry.

    ingest stores it as "order:<id>" in the notes column. That is the whole
    reason this command can exist: it is the same id Robinhood shows in the
    app, so every number here is checkable against the source rather than
    taken on trust.
    """
    note = (trade["notes"] if "notes" in trade.keys() else "") or ""
    for part in note.split():
        if part.startswith("order:"):
            return part[len("order:"):] or None
    return None


@cli.command()
@click.option("-d", "--date", "day", default=None,
              help="Day to verify (YYYY-MM-DD). Defaults to the last day traded.")
def verify(day):
    """Show a day's fills grouped by broker order, so you can check it yourself.

    Robinhood reports one order that fills in parts as several separate legs.
    The journal stores those legs, so a single order can look like four small
    losses instead of one large one. This prints the order id beside the
    arithmetic: open the same order in the app and the totals must match.

    If they don't, that is a bug worth reporting — not a number to argue with.
    """
    account = db.current_account()
    if not day:
        sessions = db.get_sessions(limit=1, account=account, traded_only=True)
        if not sessions:
            raise click.ClickException("No sessions recorded yet — run `j sync`.")
        day = sessions[0]["date"]

    session = db.get_session(day)
    if not session:
        raise click.ClickException(f"No session on {day}.")
    trades = db.get_trades(session["id"], account=account)
    if not trades:
        raise click.ClickException(f"No trades recorded on {day}.")

    p(account_header())
    p(f"\n[bold]{day}[/bold] — {len(trades)} fills, "
      f"session total {pnl_color(session['total_pnl'])}\n")

    # Group by broker order. Manual entries have no order id, so they are
    # grouped under their own key and labelled as such rather than being
    # silently lumped together as one phantom order.
    groups, order = {}, []
    for i, t in enumerate(trades):
        oid = _order_id(t)
        key = oid or f"manual:{i}"
        if key not in groups:
            groups[key] = {"order": oid, "fills": []}
            order.append(key)
        groups[key]["fills"].append(t)

    cap = PER_TRADE_CAP
    breached = 0
    for key in order:
        g = groups[key]
        fills = g["fills"]
        total = sum(f["pnl"] for f in fills)
        label = g["order"] or "manual entry"
        sym = fills[0]["symbol"]
        side = fills[0]["side"]
        over = total < cap
        if over:
            breached += 1
        tag = "  [red]← past your cap[/red]" if over else ""
        p(f"[bold]{sym} {side}[/bold]  [dim]order {label}[/dim]{tag}")
        if len(fills) > 1:
            for f in fills:
                p(f"    [dim]fill[/dim]  {pnl_color(f['pnl'])}")
            p(f"    [bold]{len(fills)} fills = {pnl_color(round(total, 2))}[/bold]\n")
        else:
            p(f"    {pnl_color(round(total, 2))}\n")

    p(f"[dim]{len(order)} orders, {len(trades)} fills. "
      f"Per-trade cap ${abs(cap):.0f}.[/dim]")
    if breached:
        p(f"[red]{breached} order(s) finished past the cap.[/red]")
    p("[dim]Open these order ids in Robinhood — the totals must match. "
      "If one doesn't, that's a bug.[/dim]")


@cli.command()
@click.option("--quant", is_flag=True, default=False,
              help="Decision-level probability stats: edge, tilt, stop simulation")
@click.pass_context
def stats(ctx, quant):
    """Overall performance and compliance stats."""
    if quant:
        ctx.invoke(quant_stats)
        return
    p(account_header())
    _print_trust_banner()
    for period, days in [("30-day", 30), ("7-day", 7), ("All time", 365*5)]:
        s = db.get_compliance_stats(days=days)
        if not s.get("total_sessions"):
            continue
        total = s["total_sessions"]
        clean = s.get("clean_days") or 0
        p(f"\n[bold]{period}[/bold]")
        p(f"  P&L:    {pnl_color(s.get('total_pnl') or 0)}")
        # Clean days, not target days: there is no daily target, and a metric
        # derived from one could only ever read 0%.
        p(f"  Clean days:   {clean}/{total}  ({100*clean//total}%)")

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


@cli.command("quant")
def quant_stats():
    """Decision-level probability stats: edge, tilt, stop simulation."""
    from . import quant as Q

    r = Q.full_report()
    b, t, rk = r["baseline"], r["tilt"], r["risk"]

    p(account_header())
    p("\n[bold]EDGE[/bold]  [dim](decision level — one order = one decision)[/dim]")
    p(f"  Win rate        [bold]{b['win_rate']*100:.1f}%[/bold]  "
      f"[dim]95% CI {b['ci'][0]*100:.1f}–{b['ci'][1]*100:.1f}, n={b['n']}[/dim]")
    p(f"  Payoff ratio    {b['payoff']:.2f}   [dim]avg win {b['avg_win']:.2f} / "
      f"avg loss {b['avg_loss']:.2f}[/dim]")
    p(f"  Breakeven WR    {b['breakeven_wr']*100:.1f}%   "
      f"[dim](or payoff {b['req_payoff']:.2f} at your win rate)[/dim]")
    edge_col = "green" if b["edge_pp"] > 0 else "red"
    p(f"  EDGE            [{edge_col}]{b['edge_pp']:+.1f} pp[/{edge_col}]"
      f"   [dim]P(edge>0) = {b['p_edge_pos']*100:.1f}%[/dim]")

    p("\n[bold]TILT[/bold]  [dim](are outcomes independent?)[/dim]")
    aw, al = t["after_win"], t["after_loss"]
    p(f"  After a WIN     {aw[0]*100:.1f}%  [dim]n={aw[1]}[/dim]")
    p(f"  After a LOSS    {al[0]*100:.1f}%  [dim]n={al[1]}[/dim]")
    verdict = "CLUSTERED — not independent" if abs(t["z"]) > 1.96 else "independent"
    p(f"  Runs test       z={t['z']:+.2f}  p={t['p']:.4f}  [bold]{verdict}[/bold]")

    p("\n[bold]STOP SIMULATION[/bold]  [dim](if every loser were cut at X)[/dim]")
    for s in r["loss_cap"]["sims"]:
        col = "green" if s["total"] > 0 else "red"
        p(f"  cap -${s['cap']:<4} [{col}]{s['total']:>+8.0f}[/{col}]  "
          f"[dim]delta {s['delta']:+.0f}[/dim]")

    p("\n[bold]BY DECISION # IN DAY[/bold]")
    for s in r["sequence"]:
        p(f"  #{s['label']:<4} {s['win_rate']*100:5.1f}%  "
          f"[dim][{s['ci'][0]*100:4.1f}–{s['ci'][1]*100:4.1f}] n={s['n']:<4} "
          f"exp {s['exp']:+.2f}[/dim]")

    p("\n[bold]BY SYMBOL[/bold]  [dim](n>=25, Holm-corrected)[/dim]")
    for s in r["symbols"]:
        star = " [red]*[/red]" if s["p_adj"] < 0.05 else ""
        p(f"  {s['symbol']:<6} {s['win_rate']*100:5.1f}%  "
          f"[dim]n={s['n']:<4} exp {s['exp']:+7.2f}  p={s['p_adj']:.3f}[/dim]{star}")

    p("\n[bold]RISK[/bold]")
    p(f"  Sharpe (ann.)   {rk['sharpe']:.2f}")
    p(f"  Kelly           {rk['kelly']*100:+.1f}%  "
      f"[dim]{'no edge to size into' if rk['kelly'] < 0 else 'quarter-Kelly = %.1f%%' % (rk['kelly']/4*100)}[/dim]")
    p(f"  Green days      {rk['green_days']}/{rk['days']} "
      f"({rk['green_days']/rk['days']*100:.0f}%)")
    p(f"  5 worst days    {rk['worst5']:.0f} of {rk['total']:.0f} total "
      f"({rk['worst5']/rk['total']*100:.0f}%)")

    found = Q.write_patterns(r)
    if found:
        p(f"\n[bold red]PATTERNS WRITTEN ({len(found)})[/bold red]")
        for key, desc in found:
            p(f"  [red]•[/red] {desc}")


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

        # No daily target exists, so "after target" is not a thing to flag.
        # What is worth flagging: a single trade past the per-trade cap, and
        # the running total reaching the hard stop.
        flag = ""
        if t["pnl"] <= PER_TRADE_CAP:
            flag = f"  [bold red]← PAST ${abs(PER_TRADE_CAP):.0f} CAP[/bold red]"
        elif cum <= DAILY_STOP_HARD:
            flag = "  [bold red]← HARD STOP[/bold red]"

        symbol = t["symbol"] or "UNK"
        side = t["side"] or ""
        p(f"  #{i}  {symbol} {side:<5}  {pnl_color(t['pnl']):>12}   running: {pnl_color(cum)}{timing}{flag}")

    # rules
    p(f"\n[bold]RULES[/bold]")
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
        lines.append(f"Ended ${total_pnl:.2f}. Should have closed at "
                     f"${DAILY_STOP_HARD:.0f}, no exceptions.")
        lines.append(f"What to do: set a price alert at ${DAILY_STOP_HARD:.0f} "
                     f"P&L so you can't ignore it.")
        return lines

    # ── Scenario: ended in soft stop zone, no hard stop ───────────────────────
    # Threshold and text both come from the engine. This branch used to
    # trigger on a hardcoded -35 — it fired on days the rules consider
    # unremarkable and stayed quiet on the ones they flag.
    if total_pnl <= DAILY_STOP_SOFT and not result.hard_stop_triggered:
        lines.append(f"[yellow]Ended ${total_pnl:.2f} — past the soft stop "
                     f"(${DAILY_STOP_SOFT:.0f}).[/yellow]")
        lines.append(f"The soft stop is a reassess point, not a violation — but "
                     f"you carried it to the close instead of stopping there.")
        lines.append(f"Find the decision that took you through ${DAILY_STOP_SOFT:.0f} "
                     f"and ask whether the setup was still valid at that point.")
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
