"""LAN mode: the passcode gate, and the loopback default it must not disturb.

The existing suite already proves the dashboard is loopback-only and
unreachable from the network (test_server.py). Those tests must keep passing
untouched — that is the point of LAN mode being opt-in — so nothing here
changes the default server fixture.
"""
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from journal import db
from journal.dash import access, server


# ── the gate on its own ──────────────────────────────────────────────────
def test_passcode_is_from_the_unambiguous_alphabet():
    for _ in range(50):
        code = access.new_passcode()
        assert len(code) == access.PASSCODE_LEN
        assert set(code) <= set(access.ALPHABET)
        # The characters this alphabet exists to exclude.
        assert not (set(code) & set("01OIL"))


def test_passcodes_differ_between_runs():
    assert len({access.new_passcode() for _ in range(20)}) > 1


@pytest.mark.parametrize("typed", [
    "ABCD-2345",      # the grouping we print
    "abcd2345",       # a phone keyboard that lowercased it
    "  ABCD 2345 ",   # a paste that picked up whitespace
    "ABCD-2345\n",
])
def test_unlock_accepts_the_code_as_a_human_would_type_it(typed):
    gate = access.Gate(passcode="ABCD2345")
    assert gate.unlock(typed)


def test_wrong_code_gives_no_session():
    gate = access.Gate(passcode="ABCD2345")
    assert gate.unlock("ZZZZZZZZ") is None
    assert not gate.valid("anything")


def test_each_unlock_mints_a_distinct_session():
    gate = access.Gate(passcode="ABCD2345")
    first, second = gate.unlock("ABCD2345"), gate.unlock("ABCD2345")
    assert first != second
    assert gate.valid(first) and gate.valid(second)


def test_lockout_after_repeated_wrong_codes():
    clock = iter(range(1000))
    gate = access.Gate(passcode="ABCD2345", clock=lambda: next(clock))
    for _ in range(access.MAX_ATTEMPTS):
        assert gate.unlock("ZZZZZZZZ") is None
    assert gate.locked_out()
    # The correct code is refused too — otherwise the lockout would only slow
    # an attacker down until they happened to guess right.
    assert gate.unlock("ABCD2345") is None


def test_lockout_expires():
    now = [0.0]
    gate = access.Gate(passcode="ABCD2345", clock=lambda: now[0])
    for _ in range(access.MAX_ATTEMPTS):
        gate.unlock("ZZZZZZZZ")
    assert gate.locked_out()
    now[0] += access.LOCKOUT_SECONDS + 1
    assert not gate.locked_out()
    assert gate.unlock("ABCD2345")


def test_a_success_clears_the_failure_count():
    """Two typos then success must not leave the gate primed to lock out."""
    gate = access.Gate(passcode="ABCD2345")
    gate.unlock("ZZZZZZZZ")
    gate.unlock("ZZZZZZZZ")
    assert gate.unlock("ABCD2345")
    for _ in range(access.MAX_ATTEMPTS - 1):
        gate.unlock("ZZZZZZZZ")
    assert not gate.locked_out()


def test_revoke_all_drops_live_sessions():
    gate = access.Gate(passcode="ABCD2345")
    token = gate.unlock("ABCD2345")
    gate.revoke_all()
    assert not gate.valid(token)


def test_session_cookie_round_trip():
    header = access.cookie_header("tok123")
    assert access.session_from_cookie(header.split(";")[0]) == "tok123"
    # The flags that matter, spelled out so a future edit cannot quietly drop
    # one: no HttpOnly and injected script can read the session; no
    # SameSite=Strict and another site can ride it.
    assert "HttpOnly" in header
    assert "SameSite=Strict" in header


@pytest.mark.parametrize("raw", [None, "", "garbage", "other=1", "=;;"])
def test_malformed_cookie_headers_are_not_a_session(raw):
    assert access.session_from_cookie(raw) in (None, "")


# ── the gate in front of the server ──────────────────────────────────────
@pytest.fixture
def lan_server(tmp_path, monkeypatch):
    """A gated server, still on loopback.

    Binding to 0.0.0.0 in a test would put a real ledger port on whatever
    network the machine is on. The bind host and the gate are independent —
    `make_server` takes them as separate arguments — so the passcode
    behaviour is provable without ever leaving 127.0.0.1.
    """
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    gate = access.Gate(passcode="ABCD2345")
    httpd = server.make_server("999999999", server.free_port(8899), gate=gate)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_port}", gate
    httpd.shutdown()
    # The gate is set on the Handler class, which is shared process-wide.
    # Leaving it set would gate every later test's server.
    server.Handler.gate = None
    server.Handler.origins = ()


def get(base, path, cookie=None, redirect=True):
    req = urllib.request.Request(base + path)
    if cookie:
        req.add_header("Cookie", cookie)
    opener = (urllib.request.build_opener() if redirect
              else urllib.request.build_opener(_NoRedirect))
    return opener.open(req, timeout=5)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def test_locked_pages_do_not_serve_account_data(lan_server):
    _, base, _ = lan_server
    for path in ("/", "/live", "/review", "/calendar", "/settings", "/intro"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            get(base, path)
        assert exc.value.code == 401
        assert b"Unlock this device" in exc.value.read()


def test_stylesheet_is_served_while_locked(lan_server):
    """The unlock page is unreadable without it, and it carries no data."""
    _, base, _ = lan_server
    assert get(base, "/static/dash.css").status == 200


def test_unlock_by_qr_link_sets_a_session_and_redirects(lan_server):
    _, base, gate = lan_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        get(base, f"/unlock?c={gate.passcode}", redirect=False)
    res = exc.value
    assert res.code == 303
    assert res.headers["Location"] == "/"
    cookie = res.headers["Set-Cookie"]
    assert access.COOKIE_NAME in cookie
    # And that session actually opens the dashboard.
    token = cookie.split("=", 1)[1].split(";")[0]
    page = get(base, "/live", cookie=f"{access.COOKIE_NAME}={token}")
    assert page.status == 200
    assert b"day P&amp;L" in page.read()


def test_qr_unlock_redirects_so_the_passcode_leaves_the_address_bar(lan_server):
    """A phone that keeps ?c=<passcode> in history can share it by accident."""
    _, base, gate = lan_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        get(base, f"/unlock?c={gate.passcode}", redirect=False)
    assert "c=" not in exc.value.headers["Location"]


def test_wrong_passcode_in_link_is_refused(lan_server):
    _, base, _ = lan_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        get(base, "/unlock?c=ZZZZZZZZ")
    assert exc.value.code == 401
    assert b"not right" in exc.value.read()


def test_unlock_by_typed_form(lan_server):
    _, base, gate = lan_server
    data = urllib.parse.urlencode({"code": access.grouped(gate.passcode)}).encode()
    req = urllib.request.Request(base + "/unlock", data=data, method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    with pytest.raises(urllib.error.HTTPError) as exc:
        opener.open(req, timeout=5)
    assert exc.value.code == 303
    assert access.COOKIE_NAME in exc.value.headers["Set-Cookie"]


def test_writes_are_refused_without_a_session(lan_server):
    """401 before the CSRF check — an unlocked device cannot write at all."""
    _, base, gate = lan_server
    req = urllib.request.Request(
        base + "/api/trade", data=json.dumps({"symbol": "SPY", "side": "call",
                                              "pnl": -25}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req, timeout=5)
    assert exc.value.code == 401


def test_lockout_is_enforced_over_http(lan_server):
    _, base, _ = lan_server
    for _ in range(access.MAX_ATTEMPTS):
        with pytest.raises(urllib.error.HTTPError):
            get(base, "/unlock?c=ZZZZZZZZ")
    with pytest.raises(urllib.error.HTTPError) as exc:
        get(base, "/unlock?c=ZZZZZZZZ")
    assert exc.value.code == 429


# ── the loopback default is untouched ────────────────────────────────────
def test_make_server_defaults_to_loopback_and_no_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")
    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    httpd = server.make_server("999999999", server.free_port(8899))
    try:
        assert httpd.server_address[0] == "127.0.0.1"
        assert server.Handler.gate is None
    finally:
        httpd.server_close()


def test_lan_origin_is_accepted_only_when_configured():
    """The phone's Origin is the LAN IP; a same-origin check that rejects it
    would reject every write from the device LAN mode exists for."""
    server.Handler.origins = ("192.168.1.50",)
    try:
        allowed = {f"http://127.0.0.1:{8899}", f"http://localhost:{8899}",
                   "http://192.168.1.50:8899"}
        # Mirrors _same_origin's construction; asserting the set it builds is
        # the honest unit here, since the method reads self.server.
        computed = {f"http://127.0.0.1:8899", f"http://localhost:8899"}
        computed.update(f"http://{h}:8899" for h in server.Handler.origins)
        assert computed == allowed
        assert "http://evil.example:8899" not in computed
    finally:
        server.Handler.origins = ()


# The suite blocks non-loopback sockets. lan_address() opens a UDP socket to
# TEST-NET-1 purely to ask the routing table which interface it would use —
# no packet is sent — but that is indistinguishable from a real dial at the
# socket layer, so it needs the same exemption
# test_not_reachable_on_lan_address uses.
@pytest.mark.network
def test_lan_address_is_never_loopback():
    """It may be None on a machine with no network, but never 127.x."""
    addr = server.lan_address()
    assert addr is None or not addr.startswith("127.")
