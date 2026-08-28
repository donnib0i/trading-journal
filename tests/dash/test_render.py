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


@pytest.mark.parametrize("page", ["preflight.html", "live.html", "calendar.html",
                                  "review.html", "settings.html", "intro.html"])
def test_template_has_data_and_csrf_placeholders(page):
    text = (server.TEMPLATES / page).read_text()
    assert "{{DATA}}" in text, f"{page} must receive its view model"
    assert "{{CSRF}}" in text, f"{page} must receive the CSRF token"


@pytest.mark.parametrize("page", ["preflight.html", "live.html", "calendar.html",
                                  "review.html", "settings.html", "intro.html"])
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


@pytest.mark.parametrize("page", ["preflight.html", "live.html", "calendar.html",
                                  "review.html", "settings.html", "intro.html"])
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
    ("calendar.html", "/review"), ("intro.html", "/calendar"),
])
def test_nav_uses_real_links(page, expected):
    """Nav must work with keyboard, middle-click, and a broken dash.js."""
    text = (server.TEMPLATES / page).read_text()
    assert f'href="{expected}"' in text


def test_rendered_data_is_valid_json(acct):
    html = server._render("preflight.html", {"day": "2026-08-10", "x": 1})
    blob = re.search(r'id="data"[^>]*>(.*?)</script>', html, re.S).group(1)
    assert json.loads(blob)["day"] == "2026-08-10"


def test_css_is_dark_only_and_high_contrast():
    """One committed dark look. Body text is pure white — the old dark mode
    dimmed it to #E6EFEB and numbers read as grey on black."""
    css = (server.STATIC / "dash.css").read_text().replace(" ", "")
    assert "prefers-color-scheme" not in css, "no light-mode branch survives"
    assert "--ink:#FFFFFF" in css, "body text must be pure white"


def test_lock_pulse_is_defined_and_bound_to_the_lock():
    """The whole viewport breathes red when the hard stop trips — and only then."""
    css = (server.STATIC / "dash.css").read_text().replace(" ", "")
    assert "@keyframeslock-pulse" in css
    assert 'main[data-locked="1"]::after' in css
    assert "pointer-events:none" in css, "the glow must never eat a click"


def test_motion_is_optional():
    css = (server.STATIC / "dash.css").read_text().replace(" ", "")
    assert "prefers-reduced-motion:reduce" in css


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


def test_position_warnings_are_rendered():
    """Scaling out of one position writes several rows; the position view of
    the cap is the one that sees the real loss, so it must reach the page."""
    js = (server.STATIC / "dash.js").read_text()
    assert "position_warnings" in js, "dash.js never reads position_warnings"


def test_position_message_is_one_sentence_per_position():
    """A sentence per fill would read as four small mistakes instead of one
    big one. The message names the total and the fill count."""
    js = (server.STATIC / "dash.js").read_text()
    assert "fill_count" in js, "position message must say how many fills"
    assert "across" in js


def test_position_message_does_not_hardcode_the_cap():
    js = (server.STATIC / "dash.js").read_text()
    body = re.search(r"function positionSummaryText\(.*?\n\}", js, re.S).group(0)
    assert "cap" in body and "-50" not in body and "$50" not in body


def test_fills_inside_a_breached_position_get_their_own_row_class():
    """The group is tinted as a block, so the CSS needs a class distinct from
    over-cap — a fill inside a breached position did not itself break the cap."""
    js = (server.STATIC / "dash.js").read_text()
    css = (server.STATIC / "dash.css").read_text()
    assert "in-over-cap-position" in js
    assert "in-over-cap-position" in css, "the row class has no styling"


def test_the_per_fill_chip_survives():
    """Adding the position view must not cost the fill-level marking."""
    js = (server.STATIC / "dash.js").read_text()
    assert "chip cap" in js and "over-cap" in js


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


@pytest.mark.parametrize("page", ["preflight.html", "live.html", "calendar.html",
                                  "review.html", "settings.html", "intro.html"])
def test_template_declares_a_doctype(page):
    """Without it the browser renders in quirks mode, where `table` ignores
    inherited colour and falls back to black — every table on the page turns
    unreadable on the dark ground."""
    text = (server.TEMPLATES / page).read_text()
    assert text.lstrip().lower().startswith("<!doctype html>"), \
        f"{page} would render in quirks mode"
