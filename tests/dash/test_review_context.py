"""review.build_context feeds the AI coach. It has to survive the rules it is
describing — and describe the ones actually in force.

DAILY_TARGET is None by design (the month is the unit, not the day). rules.py
guards for that everywhere; review.py did not, so `j review` raised TypeError
on any day that had trades.
"""
import pytest

from journal import db, review, rules
from journal.dash import store


@pytest.fixture
def acct(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_db_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "_registry_path", lambda: tmp_path / "accounts.json")
    db.register_account("999999999", "test")
    db.activate("999999999")
    store.add_manual_trade("2026-08-10", "SPY", "call", 60.0, account="999999999")
    store.add_manual_trade("2026-08-10", "SPY", "put", -20.0, account="999999999")
    return "999999999"


def test_context_builds_with_no_daily_target(acct):
    ctx = review.build_context("2026-08-10")
    assert "2026-08-10" in ctx
    assert "$+40.00" in ctx or "+$40.00" in ctx or "40.00" in ctx


def test_context_never_invents_a_daily_target(acct):
    ctx = review.build_context("2026-08-10")
    assert "Target hit ($50)" not in ctx, "the $50 daily target was retired"
    assert "no daily target" in ctx.lower()


def test_context_quotes_the_live_weekly_and_monthly_targets(acct):
    ctx = review.build_context("2026-08-10")
    assert f"{rules.WEEKLY_TARGET:.0f}" in ctx
    assert f"{rules.MONTHLY_TARGET:.0f}" in ctx
    assert "$250 target" not in ctx and "$1,000 target" not in ctx


def test_context_carries_the_days_notes_and_reflection(acct):
    tid = store.day_trades("2026-08-10", account=acct)[0]["id"]
    store.set_trade_note(tid, "gap fill, clean entry", account=acct)
    store.set_reflection("2026-08-10", "stopped on time for once", account=acct)
    ctx = review.build_context("2026-08-10")
    assert "gap fill, clean entry" in ctx
    assert "stopped on time for once" in ctx


def test_system_prompt_states_the_rules_in_force(acct):
    prompt = review.system_prompt()
    assert f"{rules.DAILY_STOP_HARD:.0f}" in prompt
    assert "Daily target: +$50" not in prompt, "stale rule in the coach's brief"
    assert "no daily target" in prompt.lower()
