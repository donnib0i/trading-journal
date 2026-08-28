"""The exact wording of the cap messages, executed rather than grepped.

Every other JS test in this suite asserts on the source text, which catches a
deleted feature but not a wrong sentence. These messages are the only place the
per-trade cap ever speaks to him, so they are worth running: a position that
lost $315 must not read as four small losses, and the same dollars must never
be counted twice in one note.

dash.js is a plain script that ends by assigning window.DASH, so it is loaded
under node with a minimal DOM shim. No network, no browser, no build step.
"""
import json
import shutil
import subprocess

import pytest

from journal.dash import server

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")

# Enough of a document for dash.js to reach its window.DASH assignment. The
# functions under test touch nothing else.
SHIM = """
const stub = {textContent: '{}', content: '', addEventListener(){}};
global.document = {
  getElementById: () => stub,
  querySelector: () => stub,
  addEventListener(){},
};
global.window = {};
"""

CAP = -50.0


def run(expr):
    """Evaluate a JS expression against the real dash.js and return its JSON."""
    js = (server.STATIC / "dash.js").read_text()
    prog = SHIM + js + f"\nconsole.log(JSON.stringify({expr}));\n"
    out = subprocess.run([NODE, "-e", prog], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def note(cap_warnings, position_warnings, cap=CAP):
    return run(f"window.DASH.capNoteText({json.dumps(cap_warnings)}, "
               f"{json.dumps(position_warnings)}, {cap})")


def position(symbol, pnl, fills):
    return {"symbol": symbol, "side": "call", "pnl": pnl,
            "fill_count": len(fills), "fills": fills}


def test_a_breached_position_reads_as_one_sentence():
    """2026-08-12 TSLA: four fills, -$315. One message, not four."""
    text = note([{"index": 0, "pnl": -158.0}],
                [position("TSLA", -315.0, [0, 1, 2, 3])])

    assert text == "TSLA lost $315.00 across 4 fills — past your $50.00 cap."


def test_the_oversized_fill_is_not_repeated_in_the_note():
    """The -$158 fill is part of the -$315 position. Naming both in the same
    note invites reading them as two separate losses; the row chip is where
    the fill-level detail belongs."""
    text = note([{"index": 0, "pnl": -158.0}],
                [position("TSLA", -315.0, [0, 1, 2, 3])])

    assert "158" not in text
    assert "Trade #1" not in text


def test_a_lone_fill_breach_still_gets_the_old_message():
    """The fill-level rule keeps its exact previous wording."""
    text = note([{"index": 1, "pnl": -80.0}], [])
    assert text == "Trade #2 lost $80.00 — past your $50.00 cap."


def test_a_fill_outside_any_breached_position_is_still_named():
    """A one-fill loser alongside a scale-out: both facts are true and neither
    covers the other, so both are said — position first, it is the bigger
    number."""
    text = note([{"index": 0, "pnl": -158.0}, {"index": 4, "pnl": -90.0}],
                [position("TSLA", -315.0, [0, 1, 2, 3])])

    assert text.startswith("TSLA lost $315.00 across 4 fills")
    assert "Trade #5 lost $90.00" in text


def test_two_breached_positions_get_two_sentences():
    text = note([], [position("TSLA", -315.0, [0, 1]),
                     position("SPCX", -198.0, [2, 3, 4, 5, 6])])

    assert "TSLA lost $315.00 across 2 fills" in text
    assert "SPCX lost $198.00 across 5 fills" in text


def test_the_message_uses_the_configured_cap():
    """He can move the cap in settings; the sentence must move with it."""
    text = note([], [position("GLD", -107.0, [0, 1, 2])], cap=-25.0)
    assert "past your $25.00 cap" in text


def test_no_breaches_produces_no_note():
    assert note([], []) == ""
