import pytest

from journal import db
from journal.dash import server, views


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


def test_defaults_show_every_panel(acct):
    lay = views.layout("live", acct)
    assert [p["panel"] for p in lay] == views.PANELS["live"]
    assert all(p["visible"] for p in lay)


def test_hidden_panel_is_respected(acct):
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','streak',0,0)")
    lay = {p["panel"]: p["visible"] for p in views.layout("live", acct)}
    assert lay["streak"] is False
    assert lay["pnl"] is True


def test_stored_order_wins(acct):
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','trades',1,0)")
    assert views.layout("live", acct)[0]["panel"] == "trades"


def test_unknown_stored_panel_is_ignored(acct):
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','bogus',1,0)")
    assert "bogus" not in [p["panel"] for p in views.layout("live", acct)]


def test_unknown_view_raises(acct):
    with pytest.raises(KeyError):
        views.layout("nope", acct)


@pytest.mark.parametrize("view", ["preflight", "live", "review"])
def test_every_view_model_carries_its_layout(acct, view):
    v = getattr(views, view)(account=acct, day="2026-08-10")
    assert [p["panel"] for p in v["layout"]] == views.PANELS[view]


def test_hidden_panel_is_hidden_in_the_served_html(acct):
    """Layout must arrive as CSS, not be patched in by JS after paint."""
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','streak',0,0)")
    html = server._render("live.html", views.live(acct))
    assert "#streak{display:none}" in html.replace(" ", "")
    assert "#pnl{display:none}" not in html.replace(" ", "")


def test_lockout_is_never_a_configurable_panel():
    """Hiding the lockout would let the trader switch off the hard stop —
    the only rule the full-history simulation supports."""
    for view, panels in views.PANELS.items():
        assert "lockout" not in panels, f"{view} exposes the lockout panel"


def test_lockout_survives_a_layout_row_that_tries_to_hide_it(acct):
    with db.connect(acct) as conn:
        conn.execute("INSERT INTO dash_layout (view, panel, visible, sort_order) "
                     "VALUES ('live','lockout',0,0)")
    assert "lockout" not in [p["panel"] for p in views.layout("live", acct)]
    html = server._render("live.html", views.live(acct))
    assert "#lockout{display:none}" not in html.replace(" ", "")


def test_layout_write_rejects_an_unknown_view(acct, monkeypatch):
    """dash_layout is keyed by view; a junk view would write rows that no
    screen reads and that layout() silently drops. Reject at the door."""
    import json, threading, urllib.error, urllib.request
    from journal.dash import server

    monkeypatch.setattr(server, "enforce_token_permissions", lambda: None)
    httpd = server.make_server(acct, server.free_port(8899))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        req = urllib.request.Request(
            base + "/api/layout",
            data=json.dumps({"view": "nope", "panels": []}).encode(),
            headers={"Content-Type": "application/json",
                     "X-CSRF-Token": server.CSRF_TOKEN, "Origin": base},
            method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code == 400
    finally:
        httpd.shutdown()
