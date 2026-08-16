import pytest

from journal import db
from journal.dash import store


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


DAY = "2026-08-10"


# ── validation ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("symbol", ["", "TOOLONGSYM", "spx;", "'; DROP TABLE", "AB CD"])
def test_bad_symbol_rejected(symbol):
    with pytest.raises(ValueError):
        store.validate_trade(symbol, "call", 10.0)


@pytest.mark.parametrize("side", ["", "long", "CALLS", "put "])
def test_bad_side_rejected(side):
    with pytest.raises(ValueError):
        store.validate_trade("SPY", side, 10.0)


@pytest.mark.parametrize("pnl", [float("nan"), float("inf"), 1e30, -1e30, "abc", None])
def test_bad_pnl_rejected(pnl):
    with pytest.raises(ValueError):
        store.validate_trade("SPY", "call", pnl)


def test_symbol_is_upcased_and_side_lowercased():
    assert store.validate_trade("spy", "CALL", -12.5) == ("SPY", "call", -12.5)


# ── synced trades are read-only ───────────────────────────────────────────

@pytest.mark.parametrize("notes,expected", [
    ("order:6a75dde1", True),
    ("synced from robinhood", True),
    ("order:6a75dde1 expired worthless", True),
    ("", False),
    ("manual", False),
])
def test_is_synced(notes, expected):
    assert store.is_synced(notes) is expected


def test_editing_a_synced_trade_raises(acct):
    sid = db.upsert_session(DAY, 0, 0)
    tid = db.add_trade(sid, "SPY", "call", -27.0, notes="order:6a74a991")
    with pytest.raises(store.SyncedTradeError):
        store.edit_trade(tid, "SPY", "call", -20.0, account=acct)
    with pytest.raises(store.SyncedTradeError):
        store.delete_trade(tid, account=acct)


def test_editing_a_manual_trade_works(acct):
    tid = store.add_manual_trade(DAY, "QQQ", "put", 23.0, account=acct)
    store.edit_trade(tid, "QQQ", "put", 69.0, account=acct)
    trades = store.day_trades(DAY, account=acct)
    assert trades[0]["pnl"] == 69.0
    assert trades[0]["synced"] is False


# ── session bookkeeping ───────────────────────────────────────────────────

def test_adding_a_trade_updates_the_session_row(acct):
    store.add_manual_trade(DAY, "TSLA", "call", 14.0, account=acct)
    store.add_manual_trade(DAY, "TSLA", "call", 39.0, account=acct)
    with db.connect(acct) as conn:
        row = conn.execute("SELECT * FROM sessions WHERE date=?", (DAY,)).fetchone()
    assert row["total_pnl"] == 53.0
    assert row["trade_count"] == 2


def test_deleting_a_trade_updates_the_session_row(acct):
    a = store.add_manual_trade(DAY, "TSLA", "call", 14.0, account=acct)
    store.add_manual_trade(DAY, "TSLA", "call", 39.0, account=acct)
    store.delete_trade(a, account=acct)
    with db.connect(acct) as conn:
        row = conn.execute("SELECT * FROM sessions WHERE date=?", (DAY,)).fetchone()
    assert row["total_pnl"] == 39.0
    assert row["trade_count"] == 1


def test_live_state_reflects_stored_trades(acct):
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    s = store.live_state(DAY, account=acct)
    assert s.total_pnl == -200.0
    assert s.locked is True


def test_live_state_survives_a_rebuild(acct):
    """The refresh path: state comes from rows, never browser memory."""
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    store.add_manual_trade(DAY, "SPY", "call", -100.0, account=acct)
    first = store.live_state(DAY, account=acct)
    second = store.live_state(DAY, account=acct)
    assert first == second and second.locked is True


# ── overrides ─────────────────────────────────────────────────────────────

def test_override_unlocks_and_is_recorded(acct):
    store.add_manual_trade(DAY, "SPY", "call", -200.0, account=acct)
    assert store.live_state(DAY, account=acct).locked is True
    store.record_override(DAY, "news spike, taking one more", -200.0, account=acct)
    assert store.live_state(DAY, account=acct).locked is False
    ov = store.active_override(DAY, account=acct)
    assert ov["pnl_at_override"] == -200.0


def test_override_history_counts_and_averages(acct):
    for day, pnl in (("2026-08-10", -300.0), ("2026-08-11", -100.0)):
        store.add_manual_trade(day, "SPY", "call", pnl, account=acct)
        store.record_override(day, "reason", pnl, account=acct)
    hist = store.override_history(days=3650, account=acct)
    assert hist["count"] == 2
    assert hist["avg_session_pnl"] == -200.0


def test_override_history_empty_is_safe(acct):
    hist = store.override_history(days=30, account=acct)
    assert hist == {"count": 0, "avg_session_pnl": 0.0}


def test_override_history_weights_each_day_once(acct):
    """A day overridden three times must not count three times in the average."""
    store.add_manual_trade("2026-08-10", "SPY", "call", -100.0, account=acct)
    store.record_override("2026-08-10", "once", -100.0, account=acct)
    store.add_manual_trade("2026-08-11", "SPY", "call", -300.0, account=acct)
    for reason in ("first", "second", "third"):
        store.record_override("2026-08-11", reason, -300.0, account=acct)
    hist = store.override_history(days=3650, account=acct)
    assert hist["count"] == 2
    assert hist["avg_session_pnl"] == -200.0


# ── session-row creation race ─────────────────────────────────────────────

def test_session_row_is_created_once_under_repeated_calls(acct):
    """First-trade-of-the-day double submit must not raise or duplicate."""
    first = store._session_id(DAY, acct)
    second = store._session_id(DAY, acct)
    assert first == second
    with db.connect(acct) as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM sessions WHERE date=?", (DAY,)).fetchone()["c"]
    assert n == 1


# ── notes and reflections ────────────────────────────────────────────────

def test_note_saves_and_comes_back_on_the_trade(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", -25.0, account=acct)
    tid = store.day_trades("2026-08-10", account=acct)[0]["id"]
    store.set_trade_note(tid, "  gap fill, entered too early  ", account=acct)
    assert store.day_trades("2026-08-10", account=acct)[0]["note"] == \
        "gap fill, entered too early"


def test_note_can_be_written_on_a_synced_trade_without_unsyncing_it(acct):
    """The note lives in its own table precisely so provenance survives."""
    with db.connect(acct) as conn:
        sid = conn.execute("INSERT INTO sessions (date) VALUES ('2026-08-11')").lastrowid
        tid = conn.execute(
            "INSERT INTO trades (session_id, symbol, side, pnl, notes) "
            "VALUES (?,'SPY','call',-10,'order:abc')", (sid,)).lastrowid
    store.set_trade_note(tid, "chased it", account=acct)
    t = store.day_trades("2026-08-11", account=acct)[0]
    assert t["note"] == "chased it"
    assert t["synced"] is True, "a note must not make a synced trade editable"


def test_note_is_replaced_not_appended(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", -25.0, account=acct)
    tid = store.day_trades("2026-08-10", account=acct)[0]["id"]
    store.set_trade_note(tid, "first", account=acct)
    store.set_trade_note(tid, "second", account=acct)
    assert store.day_trades("2026-08-10", account=acct)[0]["note"] == "second"


def test_empty_note_clears_it(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", -25.0, account=acct)
    tid = store.day_trades("2026-08-10", account=acct)[0]["id"]
    store.set_trade_note(tid, "something", account=acct)
    store.set_trade_note(tid, "   ", account=acct)
    assert store.day_trades("2026-08-10", account=acct)[0]["note"] == ""


def test_note_on_an_unknown_trade_is_rejected(acct):
    with pytest.raises(ValueError):
        store.set_trade_note(999999, "ghost", account=acct)


def test_note_length_is_bounded(acct):
    store.add_manual_trade("2026-08-10", "SPY", "call", -25.0, account=acct)
    tid = store.day_trades("2026-08-10", account=acct)[0]["id"]
    with pytest.raises(ValueError):
        store.set_trade_note(tid, "x" * (store.NOTE_LIMIT + 1), account=acct)


def test_reflection_round_trips(acct):
    assert store.reflection("2026-08-10", account=acct) == ""
    store.set_reflection("2026-08-10", "  overtraded after 2pm  ", account=acct)
    assert store.reflection("2026-08-10", account=acct) == "overtraded after 2pm"
    store.set_reflection("2026-08-10", "revised", account=acct)
    assert store.reflection("2026-08-10", account=acct) == "revised"


def test_reflection_needs_a_real_date(acct):
    with pytest.raises(ValueError):
        store.set_reflection("not-a-date", "hi", account=acct)


def test_ensure_schema_adds_tables_to_an_older_database(acct):
    """A database written before these tables existed must still gain them."""
    with db.connect(acct) as conn:
        conn.execute("DROP TABLE trade_notes")
        conn.execute("DROP TABLE reflections")
    db.ensure_schema(acct)
    with db.connect(acct) as conn:
        names = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"trade_notes", "reflections"} <= names


# ── per-account preferences ──────────────────────────────────────────────

def test_auto_sync_defaults_off_and_toggles(acct):
    assert store.auto_sync(account=acct) is False
    store.set_auto_sync(True, account=acct)
    assert store.auto_sync(account=acct) is True
    store.set_auto_sync(False, account=acct)
    assert store.auto_sync(account=acct) is False


def test_auto_sync_is_per_account(acct, tmp_path):
    db.register_account("111111111", "other")
    store.set_auto_sync(True, account=acct)
    assert store.auto_sync(account="111111111") is False, "a preference is not global"


def test_last_sync_is_recorded_and_read_back(acct):
    assert store.last_sync(account=acct) is None
    stamp = store.mark_synced(account=acct)
    assert store.last_sync(account=acct) == stamp
