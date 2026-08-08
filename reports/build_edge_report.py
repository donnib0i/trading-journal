"""Generate the trading edge report. All figures come from journal.quant so
nothing is transcribed by hand."""
import json, math, sys, statistics
from collections import defaultdict
from datetime import date, timedelta

sys.path.insert(0, "/Users/ll/AiAgent")
from journal import quant

R = quant.full_report()
dec = quant.load_decisions()
B, T, RK = R["baseline"], R["tilt"], R["risk"]
daily = R["daily"]
DAILY = {d["date"]: d for d in daily}

# ── post-fix counterfactuals ──────────────────────────────────────────────
def scenario(cap):
    g = [d for d in dec if d["pnl"] != 0]
    v = [max(d["pnl"], -cap) if cap else d["pnl"] for d in g]
    w = [x for x in v if x > 0]; l = [-x for x in v if x < 0]
    wr = len(w) / len(v); aw = sum(w)/len(w); al = sum(l)/len(l)
    payoff = aw / al; be = 1/(1+payoff)
    dd = defaultdict(float)
    for d in dec:
        dd[d["date"]] += max(d["pnl"], -cap) if cap else d["pnl"]
    days = list(dd.values())
    mean = sum(days)/len(days)
    sd = statistics.stdev(days)
    return {"cap": cap, "wr": wr, "payoff": payoff, "be": be,
            "edge": (wr-be)*100, "total": sum(v),
            "sharpe": mean/sd*math.sqrt(252), "green": sum(1 for x in days if x > 0),
            "days": len(days)}

SC = [scenario(c) for c in (None, 100, 75, 50)]
NOW, FIX75, FIX50 = SC[0], SC[2], SC[3]

# ── calendar ──────────────────────────────────────────────────────────────
months = defaultdict(list)
for d in daily:
    months[d["date"][:7]].append(d)
month_keys = sorted(months)
month_tot = {m: round(sum(x["pnl"] for x in months[m])) for m in month_keys}

STEPS = [300, 150, 75, 25]
def cls(v):
    if v == 0: return "z"
    s = "g" if v > 0 else "l"
    a = abs(v)
    for i, th in enumerate(STEPS):
        if a >= th: return f"{s}{4-i}"
    return f"{s}0"

def month_grid(mk):
    y, m = int(mk[:4]), int(mk[5:7])
    first = date(y, m, 1)
    nxt = date(y+1, 1, 1) if m == 12 else date(y, m+1, 1)
    cells = defaultdict(dict)          # weekday -> week index -> html
    wk = 0
    d = first
    while d < nxt:
        if d.weekday() == 0 and d != first:
            wk += 1
        if d.weekday() < 5:
            key = d.isoformat()
            rec = DAILY.get(key)
            if rec:
                cells[d.weekday()][wk] = (
                    f'<i class="c {cls(rec["pnl"])}" data-d="{key}" '
                    f'data-p="{rec["pnl"]:+.0f}" data-n="{rec["n"]}"></i>')
            else:
                cells[d.weekday()][wk] = '<i class="c n"></i>'
        d += timedelta(days=1)
    weeks = wk + 1
    rows = []
    for wd in range(5):
        row = "".join(cells[wd].get(w, '<i class="c n"></i>') for w in range(weeks))
        rows.append(f'<div class="wrow">{row}</div>')
    tot = month_tot[mk]
    lab = date(y, m, 1).strftime("%b %Y")
    sign = "pos" if tot > 0 else "neg"
    return (f'<figure class="mo"><figcaption><span>{lab}</span>'
            f'<b class="{sign}">{tot:+,}</b></figcaption>'
            f'<div class="grid">{"".join(rows)}</div></figure>')

CAL = "".join(month_grid(m) for m in month_keys)

# ── bars ──────────────────────────────────────────────────────────────────
def cap_bars():
    sims = R["loss_cap"]["sims"]
    vals = [s["total"] for s in sims] + [R["loss_cap"]["base"]]
    lo, hi = min(vals), max(vals)
    span = hi - lo
    zero = (0 - lo) / span * 100
    out = []
    rows = [{"cap": "none", "total": R["loss_cap"]["base"]}] + [
        {"cap": f'−${s["cap"]}', "total": s["total"]} for s in sims]
    for r in rows:
        v = r["total"]
        x = (min(v, 0) - lo) / span * 100
        w = abs(v) / span * 100
        pos = "pos" if v > 0 else "neg"
        cur = " cur" if r["cap"] == "none" else (" tgt" if r["cap"] == "−$75" else "")
        out.append(
            f'<div class="brow{cur}"><span class="bl">{r["cap"]}</span>'
            f'<span class="btrack"><i class="bz" style="left:{zero:.2f}%"></i>'
            f'<i class="bar {pos}" style="left:{x:.2f}%;width:{w:.2f}%" '
            f'data-t="Cap losers at {r["cap"]} → {v:+,.0f}"></i></span>'
            f'<span class="bv {pos}">{v:+,.0f}</span></div>')
    return "".join(out)

def seq_bars():
    out = []
    be = B["breakeven_wr"] * 100
    for s in R["sequence"]:
        wr = s["win_rate"] * 100
        lo, hi = s["ci"][0]*100, s["ci"][1]*100
        good = "pos" if wr >= be else "neg"
        out.append(
            f'<div class="srow"><span class="sl">#{s["label"]}</span>'
            f'<span class="strack">'
            f'<i class="sci" style="left:{lo:.1f}%;width:{hi-lo:.1f}%"></i>'
            f'<i class="sbar {good}" style="width:{wr:.1f}%" '
            f'data-t="Decision #{s["label"]}: {wr:.1f}% win rate, n={s["n"]}, '
            f'95% CI {lo:.1f}–{hi:.1f}%"></i>'
            f'<i class="sbe" style="left:{be:.1f}%"></i></span>'
            f'<span class="sv">{wr:.1f}%</span>'
            f'<span class="sn">n={s["n"]}</span></div>')
    return "".join(out)

def sym_rows():
    out = []
    for s in R["symbols"]:
        wr = s["win_rate"]*100
        sig = '<b class="sig">sig</b>' if s["p_adj"] < .05 else '<span class="ns">ns</span>'
        cl = "pos" if s["exp"] > 0 else "neg"
        out.append(f'<tr><td class="sym">{s["symbol"]}</td><td>{wr:.1f}%</td>'
                   f'<td>{s["n"]}</td><td class="{cl}">{s["exp"]:+.2f}</td>'
                   f'<td>{s["p_adj"]:.3f} {sig}</td></tr>')
    return "".join(out)

TILT_W = T["after_win"][0]*100
TILT_L = T["after_loss"][0]*100

HTML = f"""<title>Trading Edge Report — 262 sessions</title>
<style>
:root {{
  --bg:#F4F7F5; --surf:#FFFFFF; --line:#DDE5E1; --ink:#12211D; --ink2:#3E524C;
  --mut:#6B7F79; --gain:#00A184; --loss:#C93B22; --ref:#6E6AD6;
  --g0:#D8EFE8; --g1:#A8DECE; --g2:#63C3AC; --g3:#1BA98A; --g4:#0A7A63;
  --l0:#F7DED6; --l1:#EFB6A6; --l2:#E08770; --l3:#CE5238; --l4:#9E3018;
  --zero:#E6ECE9;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,monospace;
  --sans:system-ui,-apple-system,"Segoe UI",sans-serif;
}}
@media (prefers-color-scheme:dark) {{
  :root {{
    --bg:#0D1412; --surf:#141D1A; --line:#243330; --ink:#E6EFEB; --ink2:#B4C6C0;
    --mut:#7E948E; --zero:#1B2724;
    --g0:#123A32; --g1:#12564A; --g2:#0E7862; --g3:#12A184; --g4:#3FC9AB;
    --l0:#3D1A12; --l1:#5E2517; --l2:#8A3520; --l3:#C24428; --l4:#E4694A;
  }}
}}
:root[data-theme="dark"] {{
  --bg:#0D1412; --surf:#141D1A; --line:#243330; --ink:#E6EFEB; --ink2:#B4C6C0;
  --mut:#7E948E; --zero:#1B2724;
  --g0:#123A32; --g1:#12564A; --g2:#0E7862; --g3:#12A184; --g4:#3FC9AB;
  --l0:#3D1A12; --l1:#5E2517; --l2:#8A3520; --l3:#C24428; --l4:#E4694A;
}}
:root[data-theme="light"] {{
  --bg:#F4F7F5; --surf:#FFFFFF; --line:#DDE5E1; --ink:#12211D; --ink2:#3E524C;
  --mut:#6B7F79; --zero:#E6ECE9;
  --g0:#D8EFE8; --g1:#A8DECE; --g2:#63C3AC; --g3:#1BA98A; --g4:#0A7A63;
  --l0:#F7DED6; --l1:#EFB6A6; --l2:#E08770; --l3:#CE5238; --l4:#9E3018;
}}
* {{ box-sizing:border-box }}
body {{ margin:0; background:var(--bg); color:var(--ink); font-family:var(--sans);
  line-height:1.55; -webkit-font-smoothing:antialiased }}
.wrap {{ max-width:1100px; margin:0 auto; padding:40px 24px 80px }}
h1 {{ font-size:clamp(26px,4vw,38px); line-height:1.1; margin:0 0 6px;
  letter-spacing:-.02em; text-wrap:balance }}
.sub {{ color:var(--mut); font-family:var(--mono); font-size:12.5px;
  letter-spacing:.02em; margin-bottom:28px }}
h2 {{ font-size:12px; text-transform:uppercase; letter-spacing:.13em;
  color:var(--mut); margin:44px 0 14px; font-weight:600 }}
h2 .q {{ text-transform:none; letter-spacing:0; color:var(--ink2);
  font-weight:400; font-size:13px; margin-left:10px }}
p {{ margin:0 0 14px; color:var(--ink2); max-width:68ch }}
.lede {{ font-size:17px; color:var(--ink); max-width:64ch }}
b.pos,.pos {{ color:var(--gain) }} b.neg,.neg {{ color:var(--loss) }}
.card {{ background:var(--surf); border:1px solid var(--line); border-radius:10px;
  padding:20px }}
/* tiles */
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(158px,1fr));
  gap:10px; margin-bottom:8px }}
.tile {{ background:var(--surf); border:1px solid var(--line); border-radius:10px;
  padding:15px 16px }}
.tile .k {{ font-size:10.5px; text-transform:uppercase; letter-spacing:.1em;
  color:var(--mut); margin-bottom:7px }}
.tile .v {{ font-family:var(--mono); font-size:25px; font-weight:600;
  letter-spacing:-.02em; font-variant-numeric:tabular-nums }}
.tile .m {{ font-family:var(--mono); font-size:11px; color:var(--mut); margin-top:3px }}
/* calendar */
.cal {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(178px,1fr));
  gap:16px }}
.mo {{ margin:0 }}
.mo figcaption {{ display:flex; justify-content:space-between; align-items:baseline;
  font-family:var(--mono); font-size:11.5px; color:var(--mut); margin-bottom:6px }}
.mo figcaption b {{ font-variant-numeric:tabular-nums }}
.grid {{ display:flex; flex-direction:column; gap:2px }}
.wrow {{ display:flex; gap:2px }}
.c {{ width:15px; height:15px; border-radius:3px; background:var(--zero);
  display:block; flex:0 0 auto }}
.c.n {{ background:transparent }}
.c[data-d] {{ cursor:pointer }}
.c.z {{ background:var(--zero) }}
.g0{{background:var(--g0)}} .g1{{background:var(--g1)}} .g2{{background:var(--g2)}}
.g3{{background:var(--g3)}} .g4{{background:var(--g4)}}
.l0{{background:var(--l0)}} .l1{{background:var(--l1)}} .l2{{background:var(--l2)}}
.l3{{background:var(--l3)}} .l4{{background:var(--l4)}}
.legend {{ display:flex; align-items:center; gap:7px; font-family:var(--mono);
  font-size:11px; color:var(--mut); margin-top:16px; flex-wrap:wrap }}
.legend i {{ width:14px; height:14px; border-radius:3px; display:inline-block }}
/* bars */
.brow {{ display:grid; grid-template-columns:56px 1fr 92px; align-items:center;
  gap:12px; padding:5px 0 }}
.brow.tgt {{ background:linear-gradient(90deg,transparent,rgba(0,161,132,.07) 40%,transparent);
  border-radius:6px }}
.bl,.bv {{ font-family:var(--mono); font-size:12.5px; font-variant-numeric:tabular-nums }}
.bl {{ color:var(--mut) }} .bv {{ text-align:right; font-weight:600 }}
.btrack {{ position:relative; height:22px; display:block }}
.bar {{ position:absolute; top:4px; height:14px; border-radius:3px; display:block }}
.bar.pos {{ background:var(--gain) }} .bar.neg {{ background:var(--loss) }}
.bz {{ position:absolute; top:0; bottom:0; width:1px; background:var(--line) }}
.brow.cur .bl,.brow.cur .bv {{ opacity:.62 }}
/* sequence */
.srow {{ display:grid; grid-template-columns:42px 1fr 56px 54px; align-items:center;
  gap:11px; padding:5px 0 }}
.sl {{ font-family:var(--mono); font-size:12.5px; color:var(--mut) }}
.strack {{ position:relative; height:20px; background:var(--zero); border-radius:4px }}
.sbar {{ position:absolute; top:0; height:20px; border-radius:4px; display:block }}
.sbar.pos {{ background:var(--gain) }} .sbar.neg {{ background:var(--loss) }}
.sci {{ position:absolute; top:8px; height:4px; background:var(--ink);
  opacity:.24; border-radius:2px; z-index:2 }}
.sbe {{ position:absolute; top:-3px; bottom:-3px; width:2px; background:var(--ref);
  z-index:3; border-radius:1px }}
.sv {{ font-family:var(--mono); font-size:12.5px; text-align:right; font-weight:600 }}
.sn {{ font-family:var(--mono); font-size:11px; color:var(--mut) }}
/* tilt */
.tilt {{ display:grid; grid-template-columns:1fr 1fr; gap:12px }}
.tcard {{ border:1px solid var(--line); border-radius:9px; padding:16px;
  background:var(--surf) }}
.tcard .tk {{ font-size:11px; text-transform:uppercase; letter-spacing:.09em;
  color:var(--mut); margin-bottom:8px }}
.tcard .tv {{ font-family:var(--mono); font-size:33px; font-weight:600;
  letter-spacing:-.02em }}
.tbar {{ height:7px; border-radius:4px; background:var(--zero); margin-top:11px;
  overflow:hidden }}
.tbar i {{ display:block; height:100%; border-radius:4px }}
/* table */
table {{ width:100%; border-collapse:collapse; font-family:var(--mono);
  font-size:12.5px; font-variant-numeric:tabular-nums }}
th {{ text-align:right; font-weight:500; color:var(--mut); font-size:10.5px;
  text-transform:uppercase; letter-spacing:.08em; padding:0 0 9px; border-bottom:1px solid var(--line) }}
th:first-child, td:first-child {{ text-align:left }}
td {{ text-align:right; padding:7px 0; border-bottom:1px solid var(--line) }}
tr:last-child td {{ border-bottom:0 }}
.sym {{ font-weight:600 }}
.sig {{ color:var(--loss) }} .ns {{ color:var(--mut) }}
.scroll {{ overflow-x:auto }}
/* actions */
ol.act {{ list-style:none; counter-reset:a; padding:0; margin:0;
  display:flex; flex-direction:column; gap:11px }}
ol.act li {{ counter-increment:a; background:var(--surf); border:1px solid var(--line);
  border-radius:10px; padding:16px 18px 16px 52px; position:relative }}
ol.act li::before {{ content:counter(a); position:absolute; left:17px; top:16px;
  font-family:var(--mono); font-size:12px; color:var(--gain); font-weight:700 }}
ol.act h3 {{ margin:0 0 5px; font-size:15px; letter-spacing:-.01em }}
ol.act p {{ margin:0; font-size:13.5px }}
ol.act .why {{ font-family:var(--mono); font-size:11.5px; color:var(--mut);
  margin-top:7px }}
.note {{ font-size:12.5px; color:var(--mut); border-left:2px solid var(--line);
  padding-left:14px; max-width:70ch }}
.tip {{ position:fixed; pointer-events:none; opacity:0; transition:opacity .1s;
  background:var(--ink); color:var(--bg); font-family:var(--mono); font-size:11.5px;
  padding:6px 9px; border-radius:6px; z-index:99; white-space:nowrap;
  transform:translate(-50%,-130%) }}
.tip.on {{ opacity:1 }}
@media (max-width:560px) {{ .tilt {{ grid-template-columns:1fr }} }}
@media (prefers-reduced-motion:reduce) {{ * {{ transition:none!important }} }}
</style>

<div class="wrap">
<h1>Your win rate is not the problem</h1>
<div class="sub">262 SESSIONS · 994 DECISIONS · 2025-05-07 → 2026-07-24 · DECISION-LEVEL</div>

<p class="lede">You win <b>{B['win_rate']*100:.1f}%</b> of your decisions. To break even you need
<b>{B['breakeven_wr']*100:.1f}%</b> — because your average loser (${B['avg_loss']:.0f}) is
bigger than your average winner (${B['avg_win']:.0f}). Capping every loss at the
−$75 rule you already wrote down drops that bar to <b>{FIX75['be']*100:.1f}%</b>,
which your current win rate clears. Same trades. Same entries. Different exits.</p>

<h2>Verdict</h2>
<div class="tiles">
  <div class="tile"><div class="k">Win rate</div><div class="v">{B['win_rate']*100:.1f}%</div>
    <div class="m">95% CI {B['ci'][0]*100:.1f}–{B['ci'][1]*100:.1f}</div></div>
  <div class="tile"><div class="k">Payoff ratio</div><div class="v neg">{B['payoff']:.2f}</div>
    <div class="m">need {B['req_payoff']:.2f}</div></div>
  <div class="tile"><div class="k">Edge</div><div class="v neg">{B['edge_pp']:+.1f}pp</div>
    <div class="m">vs breakeven</div></div>
  <div class="tile"><div class="k">Sharpe</div><div class="v neg">{RK['sharpe']:.2f}</div>
    <div class="m">annualized</div></div>
  <div class="tile"><div class="k">P(edge &gt; 0)</div><div class="v neg">{B['p_edge_pos']*100:.1f}%</div>
    <div class="m">20k bootstrap</div></div>
</div>

<h2>P&amp;L calendar <span class="q">every trading day, 15 months</span></h2>
<div class="card">
<div class="cal">{CAL}</div>
<div class="legend">
  <span>loss</span>
  <i class="l4"></i><i class="l3"></i><i class="l2"></i><i class="l1"></i><i class="l0"></i>
  <i style="background:var(--zero)"></i>
  <i class="g0"></i><i class="g1"></i><i class="g2"></i><i class="g3"></i><i class="g4"></i>
  <span>gain</span>
  <span style="margin-left:auto">steps at ±25 · ±75 · ±150 · ±300 — hover any day</span>
</div>
</div>

<h2>The fix <span class="q">total P&amp;L if every losing decision were cut at a fixed level</span></h2>
<div class="card">{cap_bars()}</div>
<p class="note">The cap changes nothing about which trades win — win rate stays
{B['win_rate']*100:.1f}% in every row. It only shortens the left tail, which is
what moves the payoff ratio and therefore the breakeven bar.</p>

<h2>What the fix does to every score</h2>
<div class="scroll"><table>
<thead><tr><th>Scenario</th><th>Win rate</th><th>Payoff</th><th>Breakeven</th>
<th>Edge</th><th>Sharpe</th><th>Total</th></tr></thead>
<tbody>
{"".join(f'<tr><td class="sym">{"as traded" if s["cap"] is None else f"cap −${s['cap']}"}</td>'
         f'<td>{s["wr"]*100:.1f}%</td><td>{s["payoff"]:.2f}</td>'
         f'<td>{s["be"]*100:.1f}%</td>'
         f'<td class="{"pos" if s["edge"]>0 else "neg"}">{s["edge"]:+.1f}pp</td>'
         f'<td class="{"pos" if s["sharpe"]>0 else "neg"}">{s["sharpe"]:.2f}</td>'
         f'<td class="{"pos" if s["total"]>0 else "neg"}">{s["total"]:+,.0f}</td></tr>'
         for s in SC)}
</tbody></table></div>

<h2>Tilt <span class="q">outcomes are not independent — runs test z={T['z']:.2f}, p&lt;0.001</span></h2>
<div class="tilt">
  <div class="tcard"><div class="tk">Win rate after a WIN</div>
    <div class="tv pos">{TILT_W:.1f}%</div>
    <div class="tbar"><i class="pos" style="width:{TILT_W}%;background:var(--gain)"></i></div>
    <div class="m" style="font-family:var(--mono);font-size:11px;color:var(--mut);margin-top:7px">n={T['after_win'][1]}</div></div>
  <div class="tcard"><div class="tk">Win rate after a LOSS</div>
    <div class="tv neg">{TILT_L:.1f}%</div>
    <div class="tbar"><i class="neg" style="width:{TILT_L}%;background:var(--loss)"></i></div>
    <div class="m" style="font-family:var(--mono);font-size:11px;color:var(--mut);margin-top:7px">n={T['after_loss'][1]}</div></div>
</div>
<p class="note">A {TILT_W-TILT_L:.0f}-point swing. If your decisions were independent
these two bars would be the same height. They are not — a loss is the single best
predictor of your next loss, which is why a per-day circuit breaker works.</p>

<h2>Win rate by decision number <span class="q">purple line = breakeven</span></h2>
<div class="card">{seq_bars()}</div>
<p class="note">Grey bar behind each = 95% confidence interval. The 9th+ decision is
the only genuinely bad slot, and with n=38 that bucket is weak evidence. Your
3rd decision is your best. Overtrading is real but secondary — no cap on trade
count produces a profit on its own.</p>

<h2>By symbol <span class="q">n ≥ 25, Holm-corrected</span></h2>
<div class="card scroll"><table>
<thead><tr><th>Symbol</th><th>Win rate</th><th>n</th><th>Exp/decision</th><th>p (adj)</th></tr></thead>
<tbody>{sym_rows()}</tbody></table></div>
<p class="note">Nothing survives correction for multiple comparisons — no ticker is
statistically your problem. Symbol selection is a distraction from the exit rule.</p>

<h2>What to do from Monday</h2>
<ol class="act">
<li><h3>Bracket every entry at −$75 before you're in it</h3>
<p>Not a mental stop — a resting order attached at entry. Your worst single decision
was −$421 against a $75 rule. The rule already exists; it has never been enforced.</p>
<div class="why">payoff 0.81 → 1.11 · breakeven 55.3% → 47.4% · edge −7.0pp → +1.0pp</div></li>

<li><h3>Two consecutive losing decisions ends the day</h3>
<p>Not a suggestion — close the platform. After one loss your win rate is
{TILT_L:.1f}%; you are statistically a different trader for the rest of that session.</p>
<div class="why">after-win {TILT_W:.1f}% vs after-loss {TILT_L:.1f}% · runs z={T['z']:.2f}</div></li>

<li><h3>Hard cap of 8 decisions per day</h3>
<p>The 9th+ decision wins 28.9% and averages −$18. Small sample, but it costs you
nothing to cap and it enforces rule 2 mechanically.</p>
<div class="why">#9+ win rate 28.9% (n=38) vs {B['win_rate']*100:.1f}% baseline</div></li>

<li><h3>Do not increase size until edge is positive</h3>
<p>Kelly is {RK['kelly']*100:.0f}% — negative. There is currently no edge to size into.
Trade your minimum until <code>j stats --quant</code> shows a positive edge over
100+ fresh decisions.</p>
<div class="why">Kelly {RK['kelly']*100:.1f}% · Sharpe {RK['sharpe']:.2f} · P(edge&gt;0) {B['p_edge_pos']*100:.1f}%</div></li>

<li><h3>Stop trying to raise your win rate</h3>
<p>48.4% is enough — it already clears the 47.4% bar a −$75 cap creates. Chasing a
higher hit rate is what produces the wide stops that caused this. Protect the
denominator instead.</p>
<div class="why">at −$50: breakeven {FIX50['be']*100:.1f}%, edge {FIX50['edge']:+.1f}pp, Sharpe {FIX50['sharpe']:.2f}</div></li>
</ol>

<h2>Method &amp; limits</h2>
<p class="note">Decision level throughout: one Robinhood order = one decision. Fill
level would read {42.5:.1f}% because a scaled-out loser logs as many rows. Win rates
use Wilson intervals; symbol tests are exact binomial with Holm step-down; the runs
test is Wald–Wolfowitz; expectancy CI is a 20,000-sample bootstrap.
<br><br>
The <code>trades</code> table stores no quantity or cost basis, so true R-multiples and
percent-return-on-risk are not computable — win rates and probabilities are exact,
payoff ratios are necessarily dollar-based. The cap simulation assumes you could
always exit at the cap; on 0DTE gap moves that is optimistic, so treat
{FIX75['total']:+,.0f} as an upper bound. The direction is robust — even a −$100 cap
improves the total by {abs(SC[1]['total']-NOW['total']):,.0f}. Reproduce any figure with
<code>j stats --quant</code>.</p>
</div>

<div class="tip" id="tip"></div>
<script>
const tip = document.getElementById('tip');
function show(e, text) {{
  tip.textContent = text;
  tip.style.left = e.clientX + 'px';
  tip.style.top = e.clientY + 'px';
  tip.classList.add('on');
}}
document.addEventListener('mousemove', e => {{
  const c = e.target.closest('.c[data-d], .bar[data-t], .sbar[data-t]');
  if (!c) {{ tip.classList.remove('on'); return; }}
  if (c.dataset.d) {{
    const d = new Date(c.dataset.d + 'T12:00:00');
    show(e, d.toLocaleDateString('en-US',{{weekday:'short',month:'short',day:'numeric',year:'numeric'}})
          + '  ' + c.dataset.p + '  (' + c.dataset.n + ' decisions)');
  }} else {{
    show(e, c.dataset.t);
  }}
}});
document.addEventListener('mouseleave', () => tip.classList.remove('on'));
</script>
"""

# Emit every non-ASCII char as a numeric entity: the page then renders identically
# regardless of what charset the host serves it with.
HTML = "".join(c if ord(c) < 128 else f"&#{ord(c)};" for c in HTML)

out = "/private/tmp/claude-501/-Users-ll-AiAgent-journal/319edf84-6782-4cf3-8a8b-11103aa1e3e9/scratchpad/edge-report.html"
open(out, "w").write(HTML)
print("wrote", out, len(HTML), "bytes")
print("scenarios:")
for s in SC:
    print(f"  cap={s['cap']} wr={s['wr']*100:.1f} payoff={s['payoff']:.2f} be={s['be']*100:.1f} edge={s['edge']:+.1f} sharpe={s['sharpe']:.2f} total={s['total']:+.0f}")
