"""Every number a message states must be the number the engine enforces.

rules.py was recalibrated 2026-08-05 (soft -125, hard -200, cap -50) but the
violation text and the mini-review still said -$35, -$50 and -$20. Worse, the
mini-review's soft-stop branch *triggered* on a hardcoded -35, so it fired on
days the engine considers unremarkable and stayed silent on days it flags.
"""
import pytest

from journal import cli as cli_mod, rules


def check(pnls):
    return rules.check_session(
        total_pnl=round(sum(pnls), 2), trade_count=len(pnls),
        running_pnl_sequence=[round(sum(pnls[:i + 1]), 2) for i in range(len(pnls))])


def test_soft_stop_violation_quotes_the_live_soft_stop():
    result = check([-60.0, -45.0, -30.0])          # -135, past soft, above hard
    soft = [v for v in result.violations if v.rule == "SOFT_STOP"]
    assert soft, "a day past the soft stop must raise it"
    assert f"{abs(rules.DAILY_STOP_SOFT):.0f}" in soft[0].description
    assert "-$35" not in soft[0].description


def test_hard_stop_violation_quotes_the_live_hard_stop():
    result = check([-120.0, -100.0, -40.0])        # crosses -200, keeps trading
    hard = [v for v in result.violations if v.rule == "HARD_STOP"]
    assert hard, "trading on past the hard stop must raise it"
    assert f"{abs(rules.DAILY_STOP_HARD):.0f}" in hard[0].description
    assert "-$50)" not in hard[0].description


def test_mini_review_soft_branch_uses_the_engines_threshold():
    """A -$40 day is nowhere near the -$125 soft stop and must not be
    described as inside the soft-stop zone."""
    result = check([-40.0])
    lines = " ".join(cli_mod._mini_review(-40.0, 1, 0.0, 0.0, None, result))
    assert "soft stop zone" not in lines.lower()


def test_mini_review_names_the_live_numbers_when_it_does_fire():
    result = check([-70.0, -60.0])                 # -130, past soft stop
    lines = " ".join(cli_mod._mini_review(-130.0, 2, 0.0, 0.0, None, result))
    assert "-$35" not in lines and "-$20" not in lines
    assert f"{abs(rules.DAILY_STOP_SOFT):.0f}" in lines


def test_no_module_states_a_retired_stop_value():
    from pathlib import Path
    import re
    root = Path(cli_mod.__file__).parent
    offenders = []
    for name in ("rules.py", "cli.py", "review.py", "patterns.py"):
        text = (root / name).read_text()
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue                        # commentary about the old rules is fine
            if re.search(r'-\$(?:35|20)\b', line):
                offenders.append(f"{name}: {line.strip()[:70]}")
    assert not offenders, offenders
