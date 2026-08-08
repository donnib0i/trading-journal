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

def _order(order_id, updated_at, side, effect, opt_type, price, qty, instrument,
           expiration=None):
    leg = {
        "side": side, "option_type": opt_type, "option": instrument,
        "executions": [{"price": str(price), "quantity": str(qty)}],
    }
    if effect is not None:
        leg["position_effect"] = effect
    if expiration is not None:
        leg["expiration_date"] = expiration
    return {
        "id": order_id, "state": "filled", "updated_at": updated_at,
        "chain_symbol": "SPX", "legs": [leg],
    }


def _event(instrument, ev_type, qty, cash, direction, event_date):
    return {
        "option": instrument, "type": ev_type, "quantity": str(qty),
        "total_cash_amount": str(cash), "direction": direction,
        "event_date": event_date, "state": "confirmed",
    }


def test_build_trade_map_includes_qty(journal):
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/abc/"
    orders = [
        _order("open1111", "2026-07-21T14:00:00Z", "buy", "open", "call", 1.00, 3, inst),
        _order("clos2222", "2026-07-21T15:00:00Z", "sell", "close", "call", 1.50, 3, inst),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")
    trades = tmap["2026-07-21"]
    assert len(trades) == 1
    assert trades[0]["qty"] == 3
    assert trades[0]["pnl"] == pytest.approx(150.0)  # (1.50-1.00)*3*100
    assert report.clean
    assert report.total_pnl == pytest.approx(150.0)


def test_build_trade_map_expired_has_qty(journal):
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/xyz/"
    orders = [
        _order("open3333", "2026-07-10T14:00:00Z", "buy", "open", "put", 0.80, 2, inst,
               expiration="2026-07-10"),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")
    trades = tmap["2026-07-10"]
    assert trades[0]["qty"] == 2
    assert trades[0]["pnl"] == pytest.approx(-160.0)  # -0.80*2*100
    assert report.expired_trades == 1
    assert report.clean  # provable expiry is not a guess


# ── the accounting bugs that put the ledger $6k off ──────────────────────────

def test_unmatched_close_is_not_silently_dropped(journal):
    """A sell-to-close with no open on file used to vanish, deleting the profit."""
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/orphan/"
    orders = [
        _order("clos4444", "2026-07-15T15:00:00Z", "sell", "close", "call", 2.00, 1, inst),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")

    assert report.unmatched_closes == 1
    assert report.unmatched_close_proceeds == pytest.approx(200.0)
    assert not report.clean
    assert "2026-07-15" in report.incomplete_dates
    trades = tmap["2026-07-15"]
    assert len(trades) == 1
    assert trades[0]["unresolved"] is True
    assert trades[0]["pnl"] == 0.0  # unknown, never invented


def test_partial_close_records_only_the_matched_portion(journal):
    """Closing 3 against 1 open lot books 1 real trade + 2 unresolved."""
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/partial/"
    orders = [
        _order("open5555", "2026-07-15T14:00:00Z", "buy", "open", "call", 1.00, 1, inst),
        _order("clos5555", "2026-07-15T15:00:00Z", "sell", "close", "call", 1.50, 3, inst),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")

    assert report.matched_trades == 1
    assert report.matched_pnl == pytest.approx(50.0)
    assert report.unmatched_closes == 1
    assert report.unmatched_close_proceeds == pytest.approx(300.0)  # 1.50*2*100
    assert not report.clean


def test_unresolved_open_is_not_booked_as_a_total_loss(journal):
    """No close, no event, no expiration date = unknown. Old code said -100%."""
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/unknown/"
    orders = [
        _order("open6666", "2026-07-10T14:00:00Z", "buy", "open", "call", 3.00, 2, inst),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")

    assert report.unresolved_opens == 1
    assert report.unresolved_open_cost == pytest.approx(600.0)
    assert report.expired_pnl == 0.0
    assert report.total_pnl == 0.0  # not -600
    assert not report.clean


def test_unexpired_open_position_is_not_realized(journal):
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/live/"
    orders = [
        _order("open7777", "2026-07-20T14:00:00Z", "buy", "open", "call", 1.00, 1, inst,
               expiration="2026-12-18"),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")

    assert report.still_open == 1
    assert report.total_pnl == 0.0
    assert report.clean  # a live position is accounted for, just not realized


def test_broker_event_supplies_real_cash_amount(journal):
    """An in-the-money expiration settles for cash — not a total loss."""
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/itm/"
    orders = [
        _order("open8888", "2026-07-10T14:00:00Z", "buy", "open", "call", 1.00, 1, inst,
               expiration="2026-07-10"),
    ]
    events = [_event(inst, "expiration", 1, 250.00, "credit", "2026-07-10")]
    tmap, report = ingest._build_trade_map(
        orders, cutoff_date="2026-07-22", events=events)

    assert report.event_trades == 1
    assert report.event_pnl == pytest.approx(150.0)  # 250 cash - 100 cost
    assert report.clean


def test_missing_position_effect_is_inferred_not_dropped(journal):
    """Robinhood omits position_effect on some legs; the leg still counts."""
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/noeffect/"
    orders = [
        _order("open9999", "2026-07-15T14:00:00Z", "buy", None, "call", 1.00, 1, inst),
        _order("clos9999", "2026-07-15T15:00:00Z", "sell", None, "call", 1.80, 1, inst),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")

    assert report.matched_trades == 1
    assert report.matched_pnl == pytest.approx(80.0)
    assert report.legs_seen == 2


def test_short_side_expiry_keeps_the_premium(journal):
    _, ingest = journal
    inst = "https://api.robinhood.com/options/instruments/short/"
    orders = [
        _order("shrt1010", "2026-07-10T14:00:00Z", "sell", "open", "put", 1.20, 1, inst,
               expiration="2026-07-10"),
    ]
    tmap, report = ingest._build_trade_map(orders, cutoff_date="2026-07-22")

    assert report.expired_pnl == pytest.approx(120.0)
    assert report.clean


def test_incomplete_day_is_flagged_in_session_notes(journal):
    db, ingest = journal
    trade_map = {
        "2026-07-15": [
            {"symbol": "SPX", "side": "call", "qty": 1, "pnl": 40.0, "notes": "order:a"},
            {"symbol": "SPX", "side": "call", "qty": 1, "pnl": 0.0,
             "notes": "order:b unmatched-close", "unresolved": True},
        ],
    }
    res = ingest.write_trade_map(trade_map, graded=False)

    assert res["incomplete"] == ["2026-07-15"]
    assert "INCOMPLETE" in db.get_session("2026-07-15")["notes"]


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
    monkeypatch.setattr(ingest, "_rh_login", lambda profile=None: (fake, None))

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
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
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
    monkeypatch.setattr(ingest, "_rh_login", lambda profile=None: (fake, None))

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


# ── multi-account isolation ───────────────────────────────────────────────────

def test_registry_seeds_from_legacy_db(tmp_path, monkeypatch):
    """An existing single-account journal keeps its file and gets registered."""
    import journal.db as db
    legacy = tmp_path / "journal.db"
    monkeypatch.setattr(db, "DB_PATH", legacy)
    db.init_db()
    db.set_account_nickname("753687144", "options")
    db.set_graded_account("753687144")

    reg = db.load_registry()

    assert reg["753687144"]["nickname"] == "options"
    assert reg["753687144"]["db"] == "journal.db"   # data stays put
    assert reg["753687144"]["graded"] is True


def test_each_account_gets_its_own_file(tmp_path, monkeypatch):
    import journal.db as db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.init_db()
    db.set_account_nickname("753687144", "options")

    db.register_account("999887844", "longterm")
    opts = db.activate("753687144")
    lt = db.activate("999887844")

    assert opts.name == "journal.db"
    assert lt.name == "journal-longterm.db"
    assert opts != lt


def test_syncing_one_account_cannot_destroy_another(tmp_path, monkeypatch):
    """The failure mode the old wipe-on-switch design allowed."""
    import journal.db as db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.init_db()
    db.set_account_nickname("753687144", "options")

    db.activate("753687144")
    db.set_active_account("753687144")
    sid = db.upsert_session("2026-07-21", -3410.0, 131)
    db.add_trade(sid, "SPXW", "put", -3410.0)

    # switch to the long-term account and write a completely separate history
    db.register_account("999887844", "longterm")
    db.activate("999887844")
    db.set_active_account("999887844")
    db.upsert_session("2026-06-15", 2754.0, 12)

    # the options book is untouched
    db.activate("753687144")
    sessions = db.get_sessions(limit=100)
    assert len(sessions) == 1
    assert sessions[0]["total_pnl"] == pytest.approx(-3410.0)
    assert db.get_active_account() == "753687144"

    # and so is the long-term book
    db.activate("999887844")
    lt = db.get_sessions(limit=100)
    assert len(lt) == 1
    assert lt[0]["total_pnl"] == pytest.approx(2754.0)


def test_resolve_registered_by_nickname_and_tail(tmp_path, monkeypatch):
    import journal.db as db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.init_db()
    db.register_account("753687144", "options")
    db.register_account("999887844", "longterm")

    assert db.resolve_registered("longterm") == "999887844"
    assert db.resolve_registered("7844") == "999887844"
    assert db.resolve_registered("#…7144") == "753687144"
    assert db.resolve_registered("nope") is None


def test_parse_money_handles_broker_formats():
    import journal.cli as cli
    assert cli._parse_money("-3397") == pytest.approx(-3397.0)
    assert cli._parse_money("-$3,397.00") == pytest.approx(-3397.0)
    assert cli._parse_money("($3,397.00)") == pytest.approx(-3397.0)
    assert cli._parse_money("+2,754") == pytest.approx(2754.0)
    assert cli._parse_money("banana") is None


# ── multiple Robinhood logins ─────────────────────────────────────────────────

def test_profiles_get_separate_credential_and_session_paths():
    import journal.ingest as ingest
    import journal.rh_auth as rh_auth

    assert ingest.creds_file(None).name == ".rh_creds"
    assert ingest.creds_file("longterm").name == ".rh_creds-longterm"
    assert rh_auth.pickle_path(None).endswith("robinhood.pickle")
    assert rh_auth.pickle_path("longterm").endswith("robinhood-longterm.pickle")
    # a profile must never resolve onto the primary paths
    assert ingest.creds_file("longterm") != ingest.creds_file(None)
    assert rh_auth.pickle_path("longterm") != rh_auth.pickle_path(None)


def test_env_credentials_do_not_leak_into_a_profile(monkeypatch, tmp_path):
    """RH_USERNAME must not silently authenticate the second login as the first."""
    import journal.ingest as ingest
    monkeypatch.setenv("RH_USERNAME", "main@example.com")
    monkeypatch.setenv("RH_PASSWORD", "secret")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    assert ingest._get_rh_creds() == ("main@example.com", "secret")
    assert ingest._get_rh_creds("longterm") == (None, None)


def test_saved_profile_credentials_round_trip(monkeypatch, tmp_path):
    import journal.ingest as ingest
    monkeypatch.delenv("RH_USERNAME", raising=False)
    monkeypatch.delenv("RH_PASSWORD", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    ingest.save_rh_creds("lt@example.com", "pw2", profile="longterm")

    assert ingest._get_rh_creds("longterm") == ("lt@example.com", "pw2")
    assert ingest._get_rh_creds() == (None, None)      # primary untouched
    assert (ingest.creds_file("longterm").stat().st_mode & 0o777) == 0o600


def test_registry_records_which_login_reaches_an_account(tmp_path, monkeypatch):
    import journal.db as db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.init_db()
    db.register_account("753687144", "options")
    db.register_account("111111111", "longterm")

    db.set_account_login("753687144", None)
    db.set_account_login("111111111", "longterm")

    assert db.get_account_login("753687144") is None
    assert db.get_account_login("111111111") == "longterm"
