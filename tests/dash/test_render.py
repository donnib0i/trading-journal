"""The rendered pages must carry their data and never leak the CSRF token
into a place a foreign page could read it."""
import json
import re

import pytest

from journal import db
from journal.dash import server


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")   # scopes the process-global DB_PATH too
    return "999999999"


@pytest.mark.parametrize("page", ["preflight.html", "live.html",
                                  "review.html", "settings.html"])
def test_template_has_data_and_csrf_placeholders(page):
    text = (server.TEMPLATES / page).read_text()
    assert "{{DATA}}" in text, f"{page} must receive its view model"
    assert "{{CSRF}}" in text, f"{page} must receive the CSRF token"


@pytest.mark.parametrize("page", ["preflight.html", "live.html",
                                  "review.html", "settings.html"])
def test_template_loads_only_local_assets(page):
    """No CDN, no fonts, no telemetry — nothing about the P&L leaves the box."""
    text = (server.TEMPLATES / page).read_text()
    for url in re.findall(r'(?:href|src)="([^"]+)"', text):
        assert url.startswith("/static/"), f"{page} loads external asset {url}"


def test_rendered_data_is_valid_json(acct):
    html = server._render("preflight.html", {"day": "2026-08-10", "x": 1})
    blob = re.search(r'id="data"[^>]*>(.*?)</script>', html, re.S).group(1)
    assert json.loads(blob)["day"] == "2026-08-10"


def test_css_defines_both_themes():
    css = (server.STATIC / "dash.css").read_text()
    assert "--gain:#00A184" in css.replace(" ", "")
    assert "prefers-color-scheme:dark" in css.replace(" ", "")


def test_js_does_no_pnl_arithmetic():
    """The server computes, the browser displays. Presentation only."""
    js = (server.STATIC / "dash.js").read_text()
    for banned in ("total_pnl +", "total_pnl+", "streak +", "streak+"):
        assert banned not in js, f"dash.js computes state: {banned!r}"
