"""Syncing a whole month in one Robinhood round-trip.

sync_account_history already returns every date the account traded, so filling
a calendar must not cost one login per day.
"""
import json
import threading
import urllib.error
import urllib.request

import pytest

from journal import db, ingest
from journal.dash import server, store


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")
    return "999999999"


FAKE_HISTORY = {
    "account_number": "999999999",
    "trade_map": {
        "2026-08-03": [{"symbol": "SPY", "side": "call", "pnl": 40.0}],
        "2026-08-04": [{"symbol": "SPY", "side": "put", "pnl": -25.0},
                       {"symbol": "QQQ", "side": "call", "pnl": 10.0}],
        "2026-09-01": [{"symbol": "SPY", "side": "call", "pnl": 99.0}],
    },
}


def test_range_sync_writes_every_day_in_the_window(acct, monkeypatch):
    monkeypatch.setattr(ingest, "sync_account_history", lambda *a, **k: FAKE_HISTORY)
    result = ingest.ingest_robinhood_range("2026-08-01", "2026-08-31", account_number=acct)
    assert result["days"] == 2
    assert result["trade_count"] == 3
    assert result["dates"] == ["2026-08-03", "2026-08-04"]
    assert store.day_trades("2026-08-04", account=acct)[0]["pnl"] == -25.0


def test_range_sync_leaves_days_outside_the_window_alone(acct, monkeypatch):
    monkeypatch.setattr(ingest, "sync_account_history", lambda *a, **k: FAKE_HISTORY)
    ingest.ingest_robinhood_range("2026-08-01", "2026-08-31", account_number=acct)
    assert store.day_trades("2026-09-01", account=acct) == []


def test_range_sync_only_logs_in_once(acct, monkeypatch):
    calls = []

    def spy(*a, **k):
        calls.append(1)
        return FAKE_HISTORY

    monkeypatch.setattr(ingest, "sync_account_history", spy)
    ingest.ingest_robinhood_range("2026-08-01", "2026-08-31", account_number=acct)
    assert len(calls) == 1, "one fetch covers the whole range"


def test_range_sync_is_idempotent(acct, monkeypatch):
    monkeypatch.setattr(ingest, "sync_account_history", lambda *a, **k: FAKE_HISTORY)
    ingest.ingest_robinhood_range("2026-08-01", "2026-08-31", account_number=acct)
    ingest.ingest_robinhood_range("2026-08-01", "2026-08-31", account_number=acct)
    assert len(store.day_trades("2026-08-04", account=acct)) == 2, "no duplicates"


def test_range_sync_surfaces_a_login_error_untouched(acct, monkeypatch):
    monkeypatch.setattr(ingest, "sync_account_history",
                        lambda *a, **k: {"error": "run j login"})
    assert ingest.ingest_robinhood_range(
        "2026-08-01", "2026-08-31", account_number=acct) == {"error": "run j login"}


def test_range_sync_rejects_a_backwards_window(acct, monkeypatch):
    monkeypatch.setattr(ingest, "sync_account_history", lambda *a, **k: FAKE_HISTORY)
    with pytest.raises(ValueError):
        ingest.ingest_robinhood_range("2026-08-31", "2026-08-01", account_number=acct)


# ── over HTTP ────────────────────────────────────────────────────────────

@pytest.fixture
def live_server(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    monkeypatch.setattr(server, "run_range_sync",
                        lambda account, start, end: {
                            "days": 2, "trade_count": 3,
                            "dates": ["2026-08-03", "2026-08-04"]})
    httpd = server.make_server("999999999", server.free_port(8899))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def post(base, path, payload, token=None, origin=None):
    req = urllib.request.Request(
        base + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    if token is not None:
        req.add_header("X-CSRF-Token", token)
    if origin is not None:
        req.add_header("Origin", origin)
    return urllib.request.urlopen(req, timeout=5)


def test_month_sync_route(live_server):
    _, base = live_server
    r = post(base, "/api/sync-month", {"month": "2026-08"},
             server.CSRF_TOKEN, base)
    body = json.loads(r.read())
    assert body["synced"]["days"] == 2
    assert body["month"] == "2026-08"


def test_month_sync_rejects_a_bad_month(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        post(base, "/api/sync-month", {"month": "August"}, server.CSRF_TOKEN, base)
    assert exc.value.code == 400


def test_month_sync_needs_the_token(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        post(base, "/api/sync-month", {"month": "2026-08"})
    assert exc.value.code == 403
