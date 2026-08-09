"""Pattern warnings must come from the account being viewed, never the
process-global active one. Two books with opposite behaviour share this
process; crossing them is the failure this whole tool exists to prevent."""
import pytest

from journal import db, patterns
from journal.dash import store, views


@pytest.fixture
def two_books(tmp_path, monkeypatch):
    """'active' is a losing, overtrading book. 'other' is clean and quiet."""
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("111111111", "active")
    db.register_account("222222222", "other")
    db.activate("111111111")          # process-global points at the losing book
    db.init_db("222222222")

    # The active book: several heavy losing days with many trades, the shape
    # the detectors flag.
    for day, n in (("2026-07-06", 14), ("2026-07-07", 21), ("2026-06-29", 23)):
        for _ in range(n):
            store.add_manual_trade(day, "SPY", "call", -20.0, account="111111111")

    # The other book: two small clean winning days.
    for day in ("2026-07-06", "2026-07-07"):
        store.add_manual_trade(day, "QQQ", "put", 35.0, account="222222222")
    return "111111111", "222222222"


def test_scan_reads_the_named_account(two_books):
    active, other = two_books
    found = patterns.run_pattern_scan("2026-07-13", account=other)
    assert found == [] or all(p for p in found), "scan must not raise"
    stored = db.get_active_patterns(account=other)
    assert stored == [], "the clean book must have no patterns written to it"


def test_scan_does_not_write_into_the_active_account(two_books):
    active, other = two_books
    before = len(db.get_active_patterns(account=active))
    patterns.run_pattern_scan("2026-07-13", account=other)
    after = len(db.get_active_patterns(account=active))
    assert after == before, "scanning one account wrote patterns into another"


def test_warnings_are_scoped_to_the_named_account(two_books):
    active, other = two_books
    _, active_warnings = patterns.get_preflight_warnings("2026-07-13", account=active)
    _, other_warnings = patterns.get_preflight_warnings("2026-07-13", account=other)
    assert active_warnings, "the losing book should produce warnings"
    assert other_warnings == [], "the clean book must not inherit them"


def test_preflight_view_uses_its_own_account(two_books):
    """The bug as the trader would have hit it: viewing the clean book while
    the losing book is active."""
    active, other = two_books
    v = views.preflight(account=other, day="2026-07-13")
    assert v["patterns"] == [], "preflight showed another account's warnings"


def test_default_account_still_means_the_active_one(two_books):
    active, _ = two_books
    _, warnings = patterns.get_preflight_warnings("2026-07-13")
    _, explicit = patterns.get_preflight_warnings("2026-07-13", account=active)
    assert warnings == explicit


def test_db_helpers_are_account_scoped(two_books):
    active, other = two_books
    assert len(db.get_sessions(limit=60, account=active)) == 3
    assert len(db.get_sessions(limit=60, account=other)) == 2
