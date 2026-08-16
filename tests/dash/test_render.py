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
def test_template_loads_no_external_assets(page):
    """No CDN, no fonts, no telemetry — nothing about the P&L leaves the box.

    Only asset-loading tags are checked. A same-origin <a href="/live"> is
    navigation, not an asset, and must stay a real link.
    """
    text = (server.TEMPLATES / page).read_text()
    assets = re.findall(r'<(?:link|script|img|source|iframe|embed)\b[^>]*?'
                        r'(?:href|src)="([^"]+)"', text, re.I)
    for url in assets:
        assert url.startswith("/static/"), f"{page} loads external asset {url}"


@pytest.mark.parametrize("page", ["preflight.html", "live.html",
                                  "review.html", "settings.html"])
def test_no_absolute_urls_anywhere(page):
    """Belt and braces: no scheme-bearing or protocol-relative URL in any
    attribute, which is what an external request would actually look like."""
    text = (server.TEMPLATES / page).read_text()
    for url in re.findall(r'(?:href|src|action|content)="([^"]+)"', text, re.I):
        assert not re.match(r'(?:[a-z][a-z0-9+.-]*:)?//', url, re.I), \
            f"{page} references an absolute URL: {url}"


@pytest.mark.parametrize("page,expected", [
    ("preflight.html", "/live"), ("live.html", "/review"),
    ("review.html", "/settings"), ("settings.html", "/"),
])
def test_nav_uses_real_links(page, expected):
    """Nav must work with keyboard, middle-click, and a broken dash.js."""
    text = (server.TEMPLATES / page).read_text()
    assert f'href="{expected}"' in text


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


def test_cap_warnings_are_rendered():
    """The per-trade cap is the one rule the data supports; it must be visible."""
    js = (server.STATIC / "dash.js").read_text()
    assert "cap_warnings" in js, "dash.js never reads cap_warnings"


def test_cap_message_uses_the_configured_threshold():
    js = (server.STATIC / "dash.js").read_text()
    assert "markers" in js, "cap message must read the threshold, not hardcode -50"


def test_empty_table_helper_exists():
    """A table with no rows must read as 'nothing here yet', not as broken."""
    js = (server.STATIC / "dash.js").read_text()
    assert "emptyNote" in js, "dash.js has no empty-state helper"
    assert "emptyNote" in window_exports(js), "emptyNote is not exposed on DASH"


def window_exports(js):
    return re.search(r"window\.DASH\s*=\s*\{(.*?)\}", js, re.S).group(1)


@pytest.mark.parametrize("body_id", ["stop-sim-body", "by-decision-body",
                                     "by-symbol-body", "session-strip-body"])
def test_review_tables_have_an_empty_state(body_id):
    text = (server.TEMPLATES / "review.html").read_text()
    assert re.search(r"emptyNote\([^)]*#" + body_id, text), \
        f"{body_id} renders header-only when it has no rows"


def test_symbol_empty_state_quotes_the_real_threshold():
    """The 'not enough data' copy must come from the report, not a hardcoded 25."""
    text = (server.TEMPLATES / "review.html").read_text()
    assert "symbols_min_n" in text
