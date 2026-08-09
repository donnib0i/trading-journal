import pytest

from journal import db
from journal.dash import views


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
