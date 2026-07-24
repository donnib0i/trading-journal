"""
Tests for per-account, verified Robinhood sync.

Covers the offline-verifiable logic: meta/account storage, wipe, qty in the
trade map, grade=False sessions, account resolution, and that the read-only
fetch passes account_number through to Robinhood. The live login/MFA path is
not tested here (requires interactive auth).
"""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def journal(tmp_path, monkeypatch):
    """Fresh journal package bound to a temp DB."""
    import journal.db as db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    db.init_db()
    import journal.ingest as ingest
    importlib.reload(ingest)  # rebind ingest.db to patched module state
    return db, ingest


# ── meta / account storage ────────────────────────────────────────────────────

def test_meta_roundtrip(journal):
    db, _ = journal
    assert db.get_meta("nope", "default") == "default"
    db.set_meta("k", "v")
    assert db.get_meta("k") == "v"
    db.set_meta("k", "v2")  # upsert
    assert db.get_meta("k") == "v2"


def test_active_and_graded_account(journal):
    db, _ = journal
    assert db.get_active_account() is None
    db.set_active_account("753687144")
    assert db.get_active_account() == "753687144"
    db.set_graded_account("753687144")
    assert db.get_graded_account() == "753687144"


def test_nicknames(journal):
    db, _ = journal
    assert db.get_account_nicknames() == {}
    db.set_account_nickname("753687144", "options")
    db.set_account_nickname("999887844", "longterm")
    nicks = db.get_account_nicknames()
    assert nicks == {"753687144": "options", "999887844": "longterm"}


def test_wipe_preserves_meta(journal):
    db, _ = journal
    db.set_account_nickname("753687144", "options")
    db.set_active_account("753687144")
    sid = db.upsert_session("2026-07-21", 100.0, 2)
    db.add_trade(sid, "SPX", "call", 100.0)
    db.add_violation(sid, "2026-07-21", "overtrade", "x")
    db.upsert_pattern("k", "d", "2026-07-21")

    db.wipe_all_trade_data()

    assert db.get_sessions(limit=10) == []
    assert db.get_trades(sid) == []
    assert db.get_all_patterns() == []
    # meta survives the wipe
    assert db.get_active_account() == "753687144"
    assert db.get_account_nicknames() == {"753687144": "options"}


# ── trade map qty ─────────────────────────────────────────────────────────────

def _order(order_id, updated_at, side, effect, opt_type, price, qty, instrument):
    return {
        "id": order_id, "state": "filled", "updated_at": updated_at,
        "chain_symbol": "SPX",
        "legs": [{
            "side": side, "position_effect": effect, "option_type": opt_type,
            "option": instrument,
            "executions": [{"price": str(price), "quantity": str(qty)}],
        }],
    }


def test_build_trade_map_includes_qty(journal):
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/abc/"
    orders = [
        _order("open1111", "2026-07-21T14:00:00Z", "buy", "open", "call", 1.00, 3, inst),
        _order("clos2222", "2026-07-21T15:00:00Z", "sell", "close", "call", 1.50, 3, inst),
    ]
    tmap = ingest._build_trade_map(orders, cutoff_date="2026-07-22")
    trades = tmap["2026-07-21"]
    assert len(trades) == 1
    assert trades[0]["qty"] == 3
    assert trades[0]["pnl"] == pytest.approx(150.0)  # (1.50-1.00)*3*100


def test_build_trade_map_expired_has_qty(journal):
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/xyz/"
    orders = [
        _order("open3333", "2026-07-10T14:00:00Z", "buy", "open", "put", 0.80, 2, inst),
    ]
    tmap = ingest._build_trade_map(orders, cutoff_date="2026-07-22")
    trades = tmap["2026-07-10"]
    assert trades[0]["qty"] == 2
    assert trades[0]["pnl"] == pytest.approx(-160.0)  # -0.80*2*100


# ── grade flag ────────────────────────────────────────────────────────────────

def test_ingest_ungraded_session_has_no_violations(journal):
    db, ingest = journal
    # a -$300 day would normally trip the hard-stop rule
    trades = [{"symbol": "NVDA", "side": "call", "qty": 1, "pnl": -300.0}]
    res = ingest.ingest_manual_session("2026-07-21", trades, grade=False)
    assert res["graded"] is False
    assert res["violations"] == []
    s = db.get_session("2026-07-21")
    assert s["hard_stop_triggered"] == 0
    assert s["total_pnl"] == -300.0
    assert db.get_violations(s["id"]) == []


def test_ingest_graded_session_flags_violation(journal):
    db, ingest = journal
    trades = [{"symbol": "SPX", "side": "call", "qty": 1, "pnl": -300.0}]
    res = ingest.ingest_manual_session("2026-07-21", trades, grade=True)
    assert res["graded"] is True
    s = db.get_session("2026-07-21")
    # -$300 breaches the -$75 hard stop → graded account records it
    assert s["hard_stop_triggered"] == 1


# ── account resolution ────────────────────────────────────────────────────────

def test_resolve_account_by_nickname_and_tail(journal):
    db, ingest = journal
    db.set_account_nickname("753687144", "options")
    db.set_account_nickname("999887844", "longterm")
    assert ingest.resolve_account("options") == "753687144"
    assert ingest.resolve_account("LongTerm") == "999887844"   # case-insensitive
    assert ingest.resolve_account("7844") == "999887844"       # number tail
    assert ingest.resolve_account("#…7844") == "999887844"     # stripped decoration
    assert ingest.resolve_account("nope") is None


# ── read-only fetch passes account_number through ─────────────────────────────

class _FakeRH:
    def __init__(self, orders):
        self._orders = orders
        self.called_with = None
        self.logged_out = False

    def get_all_option_orders(self, account_number=None, **_):
        self.called_with = account_number
        return self._orders

    def logout(self):
        self.logged_out = True


def test_sync_account_history_scopes_to_account(journal, monkeypatch):
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/abc/"
    orders = [
        _order("open1111", "2026-07-21T14:00:00Z", "buy", "open", "call", 1.00, 1, inst),
        _order("clos2222", "2026-07-21T15:00:00Z", "sell", "close", "call", 2.00, 1, inst),
    ]
    fake = _FakeRH(orders)
    monkeypatch.setattr(ingest, "_rh_login", lambda: (fake, None))

    data = ingest.sync_account_history("999887844")
    assert fake.called_with == "999887844"      # scoped to the chosen account
    assert fake.logged_out is True
    assert data["account_number"] == "999887844"
    assert data["trade_count"] == 1
    assert data["day_count"] == 1
    assert data["total_pnl"] == pytest.approx(100.0)
    assert data["flat"][0]["date"] == "2026-07-21"
    assert data["flat"][0]["qty"] == 1


# ── end-to-end sync command (CliRunner) ───────────────────────────────────────

def test_sync_command_replaces_legacy_and_writes(tmp_path, monkeypatch):
    """`j sync -a options -y` wipes legacy merged data, writes the account, sets active."""
    from click.testing import CliRunner
    import journal.db as db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "cli.db")
    db.init_db()

    # legacy mixed-account data present, no active account yet
    old = db.upsert_session("2020-01-01", 999.0, 5)
    db.add_trade(old, "OLD", "call", 999.0)
    assert len(db.get_sessions(limit=100)) == 1

    import journal.ingest as ingest
    import journal.cli as cli

    db.set_account_nickname("753687144", "options")
    db.set_graded_account("753687144")

    inst = "https://api.robinhood.com/options/instruments/abc/"
    orders = [
        _order("open1111", "2026-07-21T14:00:00Z", "buy", "open", "call", 1.00, 1, inst),
        _order("clos2222", "2026-07-21T15:00:00Z", "sell", "close", "call", 2.00, 1, inst),
    ]
    fake = _FakeRH(orders)
    monkeypatch.setattr(ingest, "_rh_login", lambda: (fake, None))

    runner = CliRunner()
    # -a options resolves via nickname; -y skips the write confirm; still answers
    # the replace guard prompt with "y"
    result = runner.invoke(cli.sync, ["-a", "options", "-y"], input="y\n")

    assert result.exit_code == 0, result.output
    assert fake.called_with == "753687144"
    sessions = db.get_sessions(limit=100)
    dates = {s["date"] for s in sessions}
    assert "2020-01-01" not in dates          # legacy wiped
    assert "2026-07-21" in dates              # new account written
    assert db.get_active_account() == "753687144"
