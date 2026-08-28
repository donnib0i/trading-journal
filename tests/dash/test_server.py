import json
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from journal import db
from journal.dash import server, store


@pytest.fixture
def live_server(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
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


def test_binds_to_loopback_only(live_server):
    httpd, _ = live_server
    assert httpd.server_address[0] == "127.0.0.1"


@pytest.mark.network   # proving unreachability requires trying the address
def test_not_reachable_on_lan_address(live_server):
    httpd, _ = live_server
    lan = socket.gethostbyname(socket.gethostname())
    if lan.startswith("127."):
        pytest.skip("host has no non-loopback address")
    s = socket.socket()
    s.settimeout(2)
    with pytest.raises((ConnectionRefusedError, OSError)):
        s.connect((lan, httpd.server_port))


def test_get_pages_render(live_server):
    _, base = live_server
    for path in ("/", "/live", "/review", "/settings"):
        with urllib.request.urlopen(base + path, timeout=5) as r:
            assert r.status == 200
            assert b"<html" in r.read().lower()


def test_review_day_query_param_is_served(live_server):
    _, base = live_server
    store.add_manual_trade("2026-08-06", "GLD", "call", 20.0, account="999999999")
    with urllib.request.urlopen(base + "/review?day=2026-08-06", timeout=5) as r:
        assert r.status == 200
        assert b"2026-08-06" in r.read()


@pytest.mark.parametrize("bad", ["notadate", "2026-13-01",
                                  "2026-08-06'; DROP TABLE trades;--", ""])
def test_bad_day_query_param_is_400(live_server, bad):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{base}/review?day={urllib.parse.quote(bad)}", timeout=5)
    assert e.value.code == 400


def test_no_cors_headers(live_server):
    _, base = live_server
    with urllib.request.urlopen(base + "/", timeout=5) as r:
        assert not any(k.lower().startswith("access-control-")
                       for k in r.headers.keys())


def test_post_without_csrf_token_is_403(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", {"symbol": "SPY", "side": "call", "pnl": 10},
             origin=base)
    assert e.value.code == 403


def test_post_with_foreign_origin_is_403(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", {"symbol": "SPY", "side": "call", "pnl": 10},
             token=server.CSRF_TOKEN, origin="http://evil.example")
    assert e.value.code == 403


def test_post_without_origin_is_403(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", {"symbol": "SPY", "side": "call", "pnl": 10},
             token=server.CSRF_TOKEN)
    assert e.value.code == 403


def test_valid_post_creates_a_trade(live_server):
    _, base = live_server
    r = post(base, "/api/trade", {"symbol": "spy", "side": "call", "pnl": -80},
             token=server.CSRF_TOKEN, origin=base)
    body = json.loads(r.read())
    assert body["state"]["total_pnl"] == -80.0
    assert len(body["state"]["cap_warnings"]) == 1


def test_live_state_json_carries_position_warnings(live_server):
    """Two SPCX fills, neither past the fill cap, one position $80 down. The
    browser can only show what the state payload carries."""
    _, base = live_server
    for pnl in (-40, -40):
        r = post(base, "/api/trade", {"symbol": "SPCX", "side": "call", "pnl": pnl},
                 token=server.CSRF_TOKEN, origin=base)
    body = json.loads(r.read())

    assert body["state"]["cap_warnings"] == []
    assert len(body["state"]["position_warnings"]) == 1
    w = body["state"]["position_warnings"][0]
    assert w["symbol"] == "SPCX" and w["pnl"] == -80.0 and w["fills"] == [0, 1]


@pytest.mark.parametrize("payload", [
    {"symbol": "'; DROP TABLE trades;--", "side": "call", "pnl": 1},
    {"symbol": "SPY", "side": "long", "pnl": 1},
    {"symbol": "SPY", "side": "call", "pnl": "abc"},
    {"symbol": "SPY", "side": "call", "pnl": 1e30},
])
def test_invalid_trade_payload_is_400(live_server, payload):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", payload, token=server.CSRF_TOKEN, origin=base)
    assert e.value.code == 400


@pytest.mark.parametrize("reason", ["", "   ", "\n\t", None, 5, {"a": 1}])
def test_override_without_a_real_reason_is_400(live_server, reason):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/override", {"reason": reason},
             token=server.CSRF_TOKEN, origin=base)
    assert e.value.code == 400


def test_override_with_a_reason_succeeds(live_server):
    _, base = live_server
    r = post(base, "/api/override", {"reason": "news spike, taking one more"},
             token=server.CSRF_TOKEN, origin=base)
    assert r.status == 200


def test_editing_a_synced_trade_is_409(live_server):
    _, base = live_server
    sid = db.upsert_session("2026-08-10", 0, 0)
    tid = db.add_trade(sid, "SPY", "call", -27.0, notes="order:6a74a991")
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, f"/api/trade/{tid}", {"symbol": "SPY", "side": "call", "pnl": -1},
             token=server.CSRF_TOKEN, origin=base)
    assert e.value.code == 409
    assert store.SYNCED_ERROR in e.value.read().decode()


def test_favicon_returns_204(live_server):
    _, base = live_server
    with urllib.request.urlopen(base + "/favicon.ico", timeout=5) as r:
        assert r.status == 204


def test_unknown_static_path_cannot_escape(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + "/static/../../db.py", timeout=5)
    assert e.value.code in (403, 404)


@pytest.mark.parametrize("payload", [None, 5, "hi", [1, 2, 3]])
def test_non_object_body_is_400(live_server, payload):
    """A body that parses as JSON but isn't an object (null/number/string/
    array) used to crash the handler with AttributeError on body.get('day'),
    dropping the connection with no response at all instead of a 400."""
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base, "/api/trade", payload, token=server.CSRF_TOKEN, origin=base)
    assert e.value.code == 400


def test_rendered_blob_has_no_literal_angle_bracket_and_round_trips():
    """A stored value containing "<!--<script" puts the HTML tokenizer into
    script-data-double-escaped state, where the element's own </script> no
    longer closes it — swallowing everything after, including the CSRF meta
    tag. Escaping every "<" in the JSON blob prevents any value from being
    able to influence HTML tokenization at all, and must still round-trip
    losslessly through JSON.parse."""
    payload = "<!--<script>x</script ><script>alert(1)</script>"
    ctx = {"header": {}, "notes": payload}
    html = server._render("live.html", ctx)

    match = re.search(
        r'<script id="data" type="application/json">(.*?)</script>',
        html, re.S)
    assert match, "the data script tag must survive intact"
    blob = match.group(1)

    assert "<" not in blob
    assert json.loads(blob) == ctx

    assert '<meta name="csrf"' in html


def test_free_port_skips_a_busy_one():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    busy = s.getsockname()[1]
    assert server.free_port(busy) != busy
    s.close()


def test_calendar_and_intro_render(live_server):
    _, base = live_server
    for path in ("/intro", "/calendar", "/calendar?month=2026-08"):
        with urllib.request.urlopen(base + path, timeout=5) as r:
            assert r.status == 200, path
            body = r.read().decode()
        assert "<title>" in body


def test_calendar_rejects_a_bad_month(live_server):
    _, base = live_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(base + "/calendar?month=nope", timeout=5)
    assert exc.value.code == 400


def test_every_page_links_the_whole_nav(live_server):
    """A view you cannot reach from the other views does not exist."""
    _, base = live_server
    for path in ("/intro", "/", "/live", "/calendar", "/review", "/settings"):
        with urllib.request.urlopen(base + path, timeout=5) as r:
            body = r.read().decode()
        for target in ('href="/intro"', 'href="/"', 'href="/live"',
                       'href="/calendar"', 'href="/review"', 'href="/settings"'):
            assert target in body, f"{path} is missing {target}"


def test_restart_keeps_the_same_port(monkeypatch, tmp_path):
    """A port left in TIME_WAIT by the previous run must not push the
    dashboard onto a new URL — the bookmark has to keep working."""
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)

    port = server.free_port(8899)
    httpd = server.make_server("999999999", port)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    urllib.request.urlopen(f"http://127.0.0.1:{port}/live", timeout=5).read()
    httpd.shutdown()
    httpd.server_close()

    assert server.free_port(port) == port, "restart moved to a different port"
    server.make_server("999999999", port).server_close()


def test_note_and_reflection_round_trip_over_http(live_server):
    _, base = live_server
    token = server.CSRF_TOKEN
    store.add_manual_trade("2026-08-10", "SPY", "call", -25.0, account="999999999")
    tid = store.day_trades("2026-08-10", account="999999999")[0]["id"]

    r = post(base, f"/api/trade/{tid}/note",
             {"day": "2026-08-10", "note": "chased the open"}, token, base)
    body = json.loads(r.read())
    assert body["trades"][0]["note"] == "chased the open"
    assert "state" in body, "note writes answer like every other trade write"

    post(base, "/api/reflection", {"day": "2026-08-10", "text": "stopped late"},
         token, base)
    assert store.reflection("2026-08-10", account="999999999") == "stopped late"


def test_note_write_needs_the_csrf_token(live_server):
    _, base = live_server
    store.add_manual_trade("2026-08-10", "SPY", "call", -25.0, account="999999999")
    tid = store.day_trades("2026-08-10", account="999999999")[0]["id"]
    with pytest.raises(urllib.error.HTTPError) as exc:
        post(base, f"/api/trade/{tid}/note", {"note": "nope"})
    assert exc.value.code == 403


def test_trade_writes_answer_for_the_day_they_were_sent_for(live_server):
    """The live view can show a past session. A write from that page must come
    back with THAT day's rows, not today's — otherwise saving a note silently
    repaints the screen as today."""
    _, base = live_server
    store.add_manual_trade("2026-08-06", "GLD", "call", 20.0, account="999999999")
    tid = store.day_trades("2026-08-06", account="999999999")[0]["id"]
    r = post(base, f"/api/trade/{tid}/note",
             {"day": "2026-08-06", "note": "gap fill"}, server.CSRF_TOKEN, base)
    body = json.loads(r.read())
    assert len(body["trades"]) == 1
    assert body["trades"][0]["note"] == "gap fill"
    assert body["state"]["total_pnl"] == 20.0
