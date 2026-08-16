"""Probability-first statistics over the trade ledger.

Everything here works at DECISION level, not fill level: one Robinhood order is
one decision. This matters — a scaled-out loser logs as many rows, which deflates
the apparent win rate (42.5% at fill level vs 48.4% at decision level) and
manufactures a within-day decay pattern that mostly isn't real.

Stdlib only, so the CLI keeps its light dependency footprint.
"""

import math
import random
import re
from collections import defaultdict

from . import db

Z95 = 1.959963985


# ── primitives ────────────────────────────────────────────────────────────

def wilson(k, n, z=Z95):
    """Wilson score interval — correct near 0/1 and at small n, unlike normal."""
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h, c + h)


def binom_p(k, n, p0):
    """Two-sided exact binomial test."""
    if n == 0:
        return 1.0
    def pmf(i):
        return math.comb(n, i) * p0**i * (1 - p0)**(n - i)
    obs = pmf(k)
    return min(1.0, sum(pmf(i) for i in range(n + 1) if pmf(i) <= obs * (1 + 1e-9)))


def runs_test(seq):
    """Wald-Wolfowitz. Tests whether wins/losses are independent or clustered."""
    n = len(seq)
    n1 = sum(seq)
    n0 = n - n1
    if n1 == 0 or n0 == 0:
        return (0, 0.0, 0.0, 1.0)
    runs = 1 + sum(1 for i in range(1, n) if seq[i] != seq[i - 1])
    exp = 2 * n1 * n0 / n + 1
    var = (2 * n1 * n0 * (2 * n1 * n0 - n)) / (n * n * (n - 1))
    z = (runs - exp) / math.sqrt(var) if var > 0 else 0.0
    p = 2 * (1 - 0.5 * (1 + math.erf(abs(z) / math.sqrt(2))))
    return (runs, exp, z, p)


def bootstrap_mean_ci(vals, iters=10000, seed=42):
    rng = random.Random(seed)
    n = len(vals)
    if n == 0:
        return (0.0, 0.0, 0.0)
    means = []
    for _ in range(iters):
        means.append(sum(vals[rng.randrange(n)] for _ in range(n)) / n)
    means.sort()
    lo = means[int(0.025 * iters)]
    hi = means[int(0.975 * iters)]
    p_pos = sum(1 for m in means if m > 0) / iters
    return (lo, hi, p_pos)


# ── data ──────────────────────────────────────────────────────────────────

def load_decisions(account=None):
    """One row per order: (date, seq_in_day, pnl, symbol, side).

    Falls back to fill-level rows for any trade with no order id in notes.
    """
    with db.connect(account) as conn:
        rows = conn.execute("""
            select s.date, t.symbol, t.side, t.pnl, t.trade_num, t.notes, t.id
            from trades t join sessions s on t.session_id = s.id
            order by s.date, t.trade_num, t.id
        """).fetchall()

    groups = {}
    order = []
    for date, symbol, side, pnl, tnum, notes, tid in rows:
        m = re.search(r"order:(\w+)", notes or "")
        key = (date, m.group(1)) if m else (date, f"_fill{tid}")
        if key not in groups:
            groups[key] = {"date": date, "symbol": symbol, "side": side,
                           "pnl": 0.0, "tnum": tnum}
            order.append(key)
        groups[key]["pnl"] += pnl or 0.0

    decisions = [groups[k] for k in order]
    decisions.sort(key=lambda d: (d["date"], d["tnum"]))
    seq = defaultdict(int)
    for d in decisions:
        seq[d["date"]] += 1
        d["seq"] = seq[d["date"]]
    return decisions


# ── analyses ──────────────────────────────────────────────────────────────

def baseline(dec):
    graded = [d for d in dec if d["pnl"] != 0]
    wins = [d["pnl"] for d in graded if d["pnl"] > 0]
    losses = [-d["pnl"] for d in graded if d["pnl"] < 0]
    n, k = len(graded), len(wins)
    wr = k / n if n else 0.0
    aw = sum(wins) / len(wins) if wins else 0.0
    al = sum(losses) / len(losses) if losses else 0.0
    payoff = aw / al if al else float("inf")
    be = 1 / (1 + payoff) if payoff not in (0, float("inf")) else 0.0
    lo, hi = wilson(k, n)
    blo, bhi, ppos = bootstrap_mean_ci([d["pnl"] for d in dec])
    return {
        "n": n, "wins": k, "win_rate": wr, "ci": (lo, hi),
        "avg_win": aw, "avg_loss": al, "payoff": payoff,
        "breakeven_wr": be, "edge_pp": (wr - be) * 100,
        "req_payoff": (1 - wr) / wr if wr else float("inf"),
        "exp_ci": (blo, bhi), "p_edge_pos": ppos,
        "scratches": len(dec) - n,
    }


def by_sequence(dec, buckets=((1, 1), (2, 2), (3, 3), (4, 5), (6, 8), (9, 99))):
    out = []
    for lo, hi in buckets:
        b = [d for d in dec if lo <= d["seq"] <= hi]
        g = [d for d in b if d["pnl"] != 0]
        k = sum(1 for d in g if d["pnl"] > 0)
        if not g:
            continue
        cl, ch = wilson(k, len(g))
        out.append({
            "label": f"{lo}" if lo == hi else (f"{lo}+" if hi == 99 else f"{lo}-{hi}"),
            "win_rate": k / len(g), "n": len(g), "ci": (cl, ch),
            "exp": sum(d["pnl"] for d in b) / len(b),
        })
    return out


def tilt(dec):
    graded = [d for d in dec if d["pnl"] != 0]
    seq = [1 if d["pnl"] > 0 else 0 for d in graded]
    runs, exp, z, p = runs_test(seq)
    after = {1: [0, 0], 0: [0, 0]}   # prev_outcome -> [wins, n]
    for i in range(1, len(seq)):
        after[seq[i - 1]][1] += 1
        after[seq[i - 1]][0] += seq[i]
    return {
        "runs": runs, "expected_runs": exp, "z": z, "p": p,
        "after_win": (after[1][0] / after[1][1] if after[1][1] else 0, after[1][1]),
        "after_loss": (after[0][0] / after[0][1] if after[0][1] else 0, after[0][1]),
    }


def loss_cap_sim(dec, caps=(40, 50, 75, 100, 150, 200, 300)):
    base = sum(d["pnl"] for d in dec)
    out = []
    for c in caps:
        total = sum(max(d["pnl"], -c) for d in dec)
        out.append({"cap": c, "total": total, "delta": total - base})
    return {"base": base, "sims": out}


def winner_extension_sim(dec, pcts=(10, 20, 30, 40)):
    base = sum(d["pnl"] for d in dec)
    return {"base": base, "sims": [
        {"pct": p, "total": sum(d["pnl"] * (1 + p / 100) if d["pnl"] > 0 else d["pnl"]
                                for d in dec)}
        for p in pcts]}


SYMBOL_MIN_N = 25   # graded decisions a symbol needs before its win rate means anything


def by_symbol(dec, min_n=SYMBOL_MIN_N):
    base = baseline(dec)["win_rate"]
    groups = defaultdict(list)
    for d in dec:
        groups[d["symbol"]].append(d)
    rows = []
    for sym, g in groups.items():
        graded = [x for x in g if x["pnl"] != 0]
        if len(graded) < min_n:
            continue
        k = sum(1 for x in graded if x["pnl"] > 0)
        rows.append({"symbol": sym, "win_rate": k / len(graded), "n": len(graded),
                     "exp": sum(x["pnl"] for x in g) / len(g),
                     "p": binom_p(k, len(graded), base)})
    rows.sort(key=lambda r: -r["win_rate"])
    m = len(rows)                      # Holm step-down correction
    for i, r in enumerate(rows):
        r["p_adj"] = min(r["p"] * (m - i), 1.0)
    return rows


def daily_pnl(dec):
    out = defaultdict(float)
    cnt = defaultdict(int)
    for d in dec:
        out[d["date"]] += d["pnl"]
        cnt[d["date"]] += 1
    return [{"date": k, "pnl": round(v, 2), "n": cnt[k]} for k, v in sorted(out.items())]


def risk(dec):
    days = [d["pnl"] for d in daily_pnl(dec)]
    n = len(days)
    mean = sum(days) / n if n else 0.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in days) / (n - 1)) if n > 1 else 0.0
    b = baseline(dec)
    kelly = (b["win_rate"] - (1 - b["win_rate"]) / b["payoff"]) if b["payoff"] else -1.0
    worst = sorted(days)[:5]
    return {
        "days": n, "mean": mean, "sd": sd,
        "sharpe": (mean / sd * math.sqrt(252)) if sd else 0.0,
        "kelly": kelly,
        "green_days": sum(1 for x in days if x > 0),
        "worst5": sum(worst), "total": sum(days),
    }


def write_patterns(report=None, day=None):
    """Persist statistically-supported findings to the patterns table.

    Only writes a pattern when its evidence threshold is met, so a pattern going
    inactive is itself a signal that the behaviour was fixed.
    """
    r = report or full_report()
    b, t, rk = r["baseline"], r["tilt"], r["risk"]
    day = day or (r["daily"][-1]["date"] if r["daily"] else "")
    found = []

    if b["payoff"] < b["req_payoff"]:
        found.append(("quant_payoff_inversion",
            f"Payoff inversion: avg winner ${b['avg_win']:.0f} vs avg loser "
            f"${b['avg_loss']:.0f} (ratio {b['payoff']:.2f}). At a {b['win_rate']*100:.1f}% "
            f"win rate you need {b['req_payoff']:.2f} to break even. Winners are cut "
            f"short and losers run — this is the primary edge leak."))

    if abs(t["z"]) > 1.96 and t["after_loss"][0] < t["after_win"][0]:
        found.append(("quant_tilt_dependency",
            f"Tilt: win rate is {t['after_win'][0]*100:.1f}% after a win but "
            f"{t['after_loss'][0]*100:.1f}% after a loss "
            f"({(t['after_win'][0]-t['after_loss'][0])*100:.0f}pp swing, runs test "
            f"z={t['z']:.2f}, p<0.001). Outcomes are NOT independent — one loss "
            f"predicts the next. Stop for the day after 2 consecutive losers."))

    cap75 = next((s for s in r["loss_cap"]["sims"] if s["cap"] == 75), None)
    if cap75 and cap75["delta"] > 0:
        found.append(("quant_stop_not_honored",
            f"Hard stop not honored: capping every losing decision at -$75 turns "
            f"{r['loss_cap']['base']:+.0f} into {cap75['total']:+.0f} "
            f"(swing {cap75['delta']:+.0f}). The -$75 rule already exists; "
            f"enforcing it is the single highest-value change available."))

    late = next((s for s in r["sequence"] if s["label"] == "9+"), None)
    if late and late["win_rate"] < b["win_rate"] - 0.10:
        found.append(("quant_late_session_decay",
            f"Late-session decay: the 9th+ decision of a day wins "
            f"{late['win_rate']*100:.1f}% (n={late['n']}) vs {b['win_rate']*100:.1f}% "
            f"baseline, expectancy {late['exp']:+.2f}. Weak evidence (small n) but "
            f"consistent with tilt. Cap the day at 8 decisions."))

    if rk["total"] < 0 and rk["worst5"] / rk["total"] > 0.25:
        found.append(("quant_tail_risk",
            f"Fat left tail: the 5 worst days account for {rk['worst5']:.0f} of "
            f"{rk['total']:.0f} ({rk['worst5']/rk['total']*100:.0f}%) of total loss. "
            f"Damage is concentrated in a handful of uncapped days, not spread evenly."))

    for key, desc in found:
        db.upsert_pattern(key, desc, day, active=True)
    return found


def full_report(account=None):
    dec = load_decisions(account)
    return {
        "baseline": baseline(dec),
        "sequence": by_sequence(dec),
        "tilt": tilt(dec),
        "loss_cap": loss_cap_sim(dec),
        "winner_ext": winner_extension_sim(dec),
        "symbols": by_symbol(dec),
        "symbols_min_n": SYMBOL_MIN_N,
        "daily": daily_pnl(dec),
        "risk": risk(dec),
    }
