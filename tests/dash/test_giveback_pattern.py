"""The 'hit target then kept trading' detector was dead.

It keyed off sessions.target_hit, which is written from DAILY_TARGET — None
since the recalibration — so the flag is always 0 and the detector could never
fire. The behaviour it was aimed at is real and still measurable without a
target: run a day up, then hand it back.
"""
import pytest

from journal import db, patterns, rules
from journal.dash import store


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "journal.db")
    db.register_account("999999999", "test")
    db.activate("999999999")
    return "999999999"


def day(acct, date_, pnls):
    for i, p in enumerate(pnls):
        store.add_manual_trade(date_, "SPY", "call" if i % 2 else "put", p,
                               account=acct)


def test_giveback_fires_when_a_winning_day_is_handed_back(acct):
    day(acct, "2026-08-03", [120.0, -40.0, -45.0, -60.0])   # peak +120 -> -25
    day(acct, "2026-08-04", [90.0, -30.0, -35.0, -40.0])    # peak +90  -> -15
    found = patterns.detect_gave_back_a_winning_day(
        db.get_sessions(limit=60, account=acct), account=acct)
    assert found, "two give-back days should register"
    assert found[0]["key"] == "gave_back_winning_day"
    assert "2026-08-03" in found[0]["dates"]


def test_giveback_ignores_a_day_that_simply_lost(acct):
    day(acct, "2026-08-03", [-40.0, -45.0])                 # never up
    day(acct, "2026-08-04", [-20.0, -30.0])
    assert patterns.detect_gave_back_a_winning_day(
        db.get_sessions(limit=60, account=acct), account=acct) == []


def test_giveback_ignores_a_day_that_closed_near_its_peak(acct):
    day(acct, "2026-08-03", [120.0, -5.0])
    day(acct, "2026-08-04", [90.0, -8.0])
    assert patterns.detect_gave_back_a_winning_day(
        db.get_sessions(limit=60, account=acct), account=acct) == []


def test_giveback_needs_more_than_one_occurrence(acct):
    day(acct, "2026-08-03", [120.0, -40.0, -45.0, -60.0])
    assert patterns.detect_gave_back_a_winning_day(
        db.get_sessions(limit=60, account=acct), account=acct) == []


def test_description_quotes_no_retired_target(acct):
    day(acct, "2026-08-03", [120.0, -40.0, -45.0, -60.0])
    day(acct, "2026-08-04", [90.0, -30.0, -35.0, -40.0])
    desc = patterns.detect_gave_back_a_winning_day(
        db.get_sessions(limit=60, account=acct), account=acct)[0]["description"]
    assert "$50 target" not in desc
    assert "gave it back" in desc.lower()


def test_dead_detector_is_gone():
    assert not hasattr(patterns, "detect_target_hit_then_overtrade"), \
        "a detector that can never fire is worse than none — it looks like coverage"
