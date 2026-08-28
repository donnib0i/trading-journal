"""`j verify` — the command whose entire job is to be checkable.

Its output exists to be compared against the Robinhood app by hand, so the
things worth pinning are: the order id survives to the screen, the fills of
one order add up to what the app will show for that order, and a manual
entry is never quietly presented as if the broker confirmed it.
"""
import sqlite3

import pytest
from click.testing import CliRunner

from journal import cli, db


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")
    db.set_active_account("999999999")
    return "999999999"


def seed(day, fills):
    """fills: list of (symbol, side, pnl, notes)."""
    with db.connect() as conn:
        session_id = conn.execute(
            "INSERT INTO sessions (date) VALUES (?)", (day,)).lastrowid
        for i, (sym, side, pnl, notes) in enumerate(fills, start=1):
            conn.execute(
                "INSERT INTO trades (session_id, symbol, side, pnl, trade_num, "
                "notes) VALUES (?,?,?,?,?,?)", (session_id, sym, side, pnl, i, notes))
        total = sum(f[2] for f in fills)
        conn.execute("UPDATE sessions SET total_pnl=?, trade_count=? WHERE id=?",
                     (total, len(fills), session_id))
    return session_id


def run(args):
    return CliRunner().invoke(cli.cli, args)


def test_order_id_extraction():
    row = {"notes": "order:6a7c82fe"}
    assert cli._order_id(row) == "6a7c82fe"


@pytest.mark.parametrize("notes", ["", None, "manual", "note about the setup"])
def test_no_order_id_on_a_manual_entry(notes):
    assert cli._order_id({"notes": notes}) is None


def test_order_id_from_a_real_sqlite_row():
    """db.get_trades hands back sqlite3.Row, which has no .get()."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE t (notes TEXT)")
    conn.execute("INSERT INTO t VALUES ('order:abc123')")
    row = conn.execute("SELECT * FROM t").fetchone()
    assert cli._order_id(row) == "abc123"


def test_fills_of_one_order_are_summed(account):
    """The whole point: four legs of one order are one number in the app."""
    seed("2026-08-12", [
        ("TSLA", "call", -158.0, "order:6a7c82fe"),
        ("TSLA", "call", -69.0, "order:6a7c82fe"),
        ("TSLA", "call", -44.0, "order:6a7c82fe"),
        ("TSLA", "call", -44.0, "order:6a7c82fe"),
    ])
    out = run(["-A", "test", "verify", "-d", "2026-08-12"]).output
    assert "6a7c82fe" in out          # checkable against the broker
    assert "4 fills" in out
    assert "-$315.00" in out or "$-315.00" in out


def test_an_order_past_the_cap_is_called_out(account):
    seed("2026-08-12", [
        ("TSLA", "call", -158.0, "order:x1"),
        ("TSLA", "call", -157.0, "order:x1"),
    ])
    out = run(["-A", "test", "verify", "-d", "2026-08-12"]).output
    assert "past your cap" in out


def test_an_order_inside_the_cap_is_not(account):
    seed("2026-08-12", [("TSLA", "call", -20.0, "order:x1")])
    out = run(["-A", "test", "verify", "-d", "2026-08-12"]).output
    assert "past your cap" not in out


def test_separate_orders_are_not_merged(account):
    """Seven MSFT orders in a day are seven decisions, not one position.

    Real case: 2026-08-28 had seven distinct MSFT call orders. Summing them
    into one line would hide that they were seven separate entries.
    """
    seed("2026-08-28", [("MSFT", "call", 10.0, f"order:o{i}") for i in range(7)])
    out = run(["-A", "test", "verify", "-d", "2026-08-28"]).output
    for i in range(7):
        assert f"o{i}" in out
    assert "7 orders, 7 fills" in out


def test_manual_entries_are_labelled_not_given_a_fake_order(account):
    """A hand-typed trade has no broker record to check against, and must
    never be printed in a way that implies it does."""
    seed("2026-08-12", [("SPY", "call", -10.0, ""),
                        ("SPY", "call", -12.0, "")])
    out = run(["-A", "test", "verify", "-d", "2026-08-12"]).output
    assert "manual entry" in out
    # Two manual fills are two entries, not one merged order.
    assert "2 orders, 2 fills" in out


def test_defaults_to_the_last_traded_day(account):
    seed("2026-08-11", [("QQQ", "put", -38.0, "order:old")])
    seed("2026-08-12", [("TSLA", "call", -158.0, "order:new")])
    out = run(["-A", "test", "verify"]).output
    assert "2026-08-12" in out and "order:new".split(":")[1] in out


def test_a_day_with_nothing_recorded_says_so(account):
    seed("2026-08-12", [("TSLA", "call", -1.0, "order:x")])
    result = run(["-A", "test", "verify", "-d", "2026-08-13"])
    assert result.exit_code != 0
    assert "No session" in result.output


def test_output_tells_you_to_check_it(account):
    """The instruction is the feature — without it this is just another
    table of numbers to take on faith."""
    seed("2026-08-12", [("TSLA", "call", -158.0, "order:x1")])
    out = run(["-A", "test", "verify", "-d", "2026-08-12"]).output
    assert "Robinhood" in out
    assert "bug" in out
