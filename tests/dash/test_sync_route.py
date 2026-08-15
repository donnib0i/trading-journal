import json
import threading
import urllib.error
import urllib.request

import pytest

from journal import db
from journal.dash import server, store


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.register_account("888888888", "other")
    db.activate("999999999")
    db.init_db("888888888")
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    httpd = server.make_server("999999999", server.free_port(8899))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd, f"http://127.0.0.1:{httpd.server_port}", monkeypatch
    httpd.shutdown()


def post(base, path, payload):
    req = urllib.request.Request(
        base + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "X-CSRF-Token": server.CSRF_TOKEN, "Origin": base},
        method="POST")
    return urllib.request.urlopen(req, timeout=5)


# ── sync ──────────────────────────────────────────────────────────────────

def test_broker_error_becomes_502_with_the_real_message(live):
    _, base, monkeypatch = live
    monkeypatch.setattr(server, "run_day_sync",
                        lambda account, day: {"error": "No Robinhood credentials. Run: j login"})
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/sync", {"day": "2026-08-10"})
    assert e.value.code == 502
    assert "j login" in e.value.read().decode()


def test_no_fills_that_day_is_not_an_error(live):
    _, base, monkeypatch = live
    monkeypatch.setattr(server, "run_day_sync",
                        lambda account, day: {"message": "No filled options trades found for 2026-08-10."})
    body = json.loads(post(base, "/api/sync", {"day": "2026-08-10"}).read())
    assert "No filled options trades" in body["message"]
    assert "error" not in body


def test_successful_sync_reports_what_it_replaced(live):
    _, base, monkeypatch = live
    store.add_manual_trade("2026-08-10", "SPY", "call", -20.0, account="999999999")
    store.add_manual_trade("2026-08-10", "SPY", "call", -25.0, account="999999999")

    def fake(account, day):
        return {"date": day, "trade_count": 3, "total_pnl": -41.0}

    monkeypatch.setattr(server, "run_day_sync", fake)
    body = json.loads(post(base, "/api/sync", {"day": "2026-08-10"}).read())
    assert body["synced"]["trade_count"] == 3
    assert body["synced"]["replaced_manual"] == 2
    assert "state" in body and "trades" in body


def test_sync_response_carries_no_trade_payload(live):
    """trade_map and flat hold the full history — they must not reach the browser."""
    _, base, monkeypatch = live
    monkeypatch.setattr(server, "run_day_sync", lambda account, day: {
        "date": day, "trade_count": 1, "total_pnl": 5.0,
        "trade_map": {"2026-08-10": [{"symbol": "SPY"}]},
        "flat": [{"symbol": "SPY", "pnl": 5.0}],
        "access_token": "SECRET",
    })
    raw = post(base, "/api/sync", {"day": "2026-08-10"}).read().decode()
    assert "SECRET" not in raw
    assert "trade_map" not in raw
    assert "flat" not in raw


def test_nested_payload_under_a_permitted_key_is_dropped(live):
    """A shallow allowlist would forward this; depth must not smuggle data."""
    _, base, monkeypatch = live
    monkeypatch.setattr(server, "run_day_sync", lambda account, day: {
        "date": day, "trade_count": 2, "total_pnl": 5.0,
        "trades": {"leaked": "NESTED-SECRET"},
        "sessions": [{"token": "SESSIONSECRET"}],
    })
    raw = post(base, "/api/sync", {"day": "2026-08-10"}).read().decode()
    assert "NESTED-SECRET" not in raw
    assert "SESSIONSECRET" not in raw
    body = json.loads(raw)
    assert body["synced"]["trade_count"] == 2
    assert body["synced"]["trades"] is None


def test_sync_activates_the_served_account_before_writing(live):
    """Fetching account A and writing into B is the failure mode here."""
    _, base, monkeypatch = live
    seen = {}

    def fake(account, day):
        seen["account"] = account
        seen["active"] = db.current_account()
        return {"date": day, "trade_count": 0, "total_pnl": 0.0}

    monkeypatch.setattr(server, "run_day_sync", fake)
    post(base, "/api/account", {"account": "888888888"})
    post(base, "/api/sync", {"day": "2026-08-10"})
    assert seen["account"] == "888888888"
    assert seen["active"] == "888888888"


# ── account switching ─────────────────────────────────────────────────────

def test_account_switch_returns_the_new_header(live):
    _, base, _ = live
    body = json.loads(post(base, "/api/account", {"account": "888888888"}).read())
    assert body["account"] == "888888888"
    assert body["nickname"] == "other"


def test_account_switch_rejects_an_unregistered_account(live):
    _, base, _ = live
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/account", {"account": "000000000"})
    assert e.value.code == 400


@pytest.mark.parametrize("bad", [None, "", 5, {"a": 1}])
def test_account_switch_rejects_junk(live, bad):
    _, base, _ = live
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/account", {"account": bad})
    assert e.value.code == 400


def test_account_switch_updates_last_account_meta(live):
    """So `j dash` reopens the same book next time, via db.current_account()."""
    _, base, _ = live
    post(base, "/api/account", {"account": "888888888"})
    assert db.current_account() == "888888888"
