"""Risk card — the operating rules, with a live calculator. Companion to the
edge report. All constants traced back to journal.quant."""
import sys
sys.path.insert(0, "/Users/ll/AiAgent")
from journal import quant

R = quant.full_report()
B = R["baseline"]
AVG_WIN = B["avg_win"]
WR = B["win_rate"] * 100

# measured elsewhere in this analysis; kept here so the page states its sources
DAY_ONLY = [(50, -1542, -0.79), (75, -2249, -1.10), (100, -2377, -1.11), (150, -4528, -1.93)]
TRADE_CAP = [(40, 6096, 3.30), (50, 4152, 2.17), (75, 755, 0.37)]
COMBO = [(40, 120, 6389, 3.53), (50, 125, 4407, 2.37), (50, 150, 4345, 2.32)]
RUIN = [(4.2, 3.9, 4.44), (3.0, 0.9, 3.48), (2.0, 0.1, 2.65), (1.0, 0.0, 1.83)]
TIGHT = [(0.72, 1.86, 13.4), (1.20, 1.35, 5.8), (1.81, 1.11, 1.0),
         (1.93, 1.08, 0.0), (2.41, 0.99, -1.8)]

HTML = f"""<title>Risk Card — position sizing rules</title>
<style>
:root {{
  --bg:#F4F7F5; --surf:#FFFFFF; --line:#DDE5E1; --ink:#12211D; --ink2:#3E524C;
  --mut:#6B7F79; --gain:#00A184; --loss:#C93B22; --ref:#6E6AD6; --zero:#E6ECE9;
  --warn:#B0821F;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,monospace;
  --sans:system-ui,-apple-system,"Segoe UI",sans-serif;
}}
@media (prefers-color-scheme:dark) {{ :root {{
  --bg:#0D1412; --surf:#141D1A; --line:#243330; --ink:#E6EFEB; --ink2:#B4C6C0;
  --mut:#7E948E; --zero:#1B2724; --gain:#12A184; --loss:#E4694A; --ref:#8E88E8;
  --warn:#D2A63C; }} }}
:root[data-theme="dark"] {{
  --bg:#0D1412; --surf:#141D1A; --line:#243330; --ink:#E6EFEB; --ink2:#B4C6C0;
  --mut:#7E948E; --zero:#1B2724; --gain:#12A184; --loss:#E4694A; --ref:#8E88E8;
  --warn:#D2A63C; }}
:root[data-theme="light"] {{
  --bg:#F4F7F5; --surf:#FFFFFF; --line:#DDE5E1; --ink:#12211D; --ink2:#3E524C;
  --mut:#6B7F79; --zero:#E6ECE9; --gain:#00A184; --loss:#C93B22; --ref:#6E6AD6;
  --warn:#B0821F; }}
* {{ box-sizing:border-box }}
body {{ margin:0; background:var(--bg); color:var(--ink); font-family:var(--sans);
  line-height:1.55; -webkit-font-smoothing:antialiased }}
.wrap {{ max-width:940px; margin:0 auto; padding:36px 20px 70px }}
h1 {{ font-size:clamp(24px,4vw,34px); margin:0 0 5px; letter-spacing:-.02em }}
.sub {{ color:var(--mut); font-family:var(--mono); font-size:12px; margin-bottom:26px }}
h2 {{ font-size:11.5px; text-transform:uppercase; letter-spacing:.13em; color:var(--mut);
  margin:38px 0 13px; font-weight:600 }}
p {{ margin:0 0 13px; color:var(--ink2); max-width:66ch }}
.note {{ font-size:12.5px; color:var(--mut); border-left:2px solid var(--line);
  padding-left:13px; max-width:70ch }}
.pos {{ color:var(--gain) }} .neg {{ color:var(--loss) }} .warnc {{ color:var(--warn) }}
/* calculator */
.calc {{ background:var(--surf); border:1px solid var(--line); border-radius:12px;
  padding:22px; margin-bottom:10px }}
.inrow {{ display:flex; gap:22px; flex-wrap:wrap; align-items:flex-end;
  padding-bottom:20px; border-bottom:1px solid var(--line); margin-bottom:20px }}
.field label {{ display:block; font-size:10.5px; text-transform:uppercase;
  letter-spacing:.1em; color:var(--mut); margin-bottom:7px }}
.money {{ display:flex; align-items:center; gap:5px; font-family:var(--mono) }}
.money span {{ font-size:23px; color:var(--mut) }}
input[type=number] {{ font-family:var(--mono); font-size:26px; font-weight:600;
  width:150px; background:transparent; border:0; border-bottom:2px solid var(--gain);
  color:var(--ink); padding:2px 0; -moz-appearance:textfield }}
input:focus {{ outline:2px solid var(--gain); outline-offset:4px; border-radius:2px }}
input::-webkit-outer-spin-button,input::-webkit-inner-spin-button {{
  -webkit-appearance:none; margin:0 }}
.seg {{ display:flex; gap:0; border:1px solid var(--line); border-radius:8px;
  overflow:hidden }}
.seg button {{ font-family:var(--mono); font-size:13px; padding:9px 15px; border:0;
  background:var(--surf); color:var(--ink2); cursor:pointer; border-right:1px solid var(--line) }}
.seg button:last-child {{ border-right:0 }}
.seg button[aria-pressed="true"] {{ background:var(--gain); color:#fff; font-weight:600 }}
.seg button:focus-visible {{ outline:2px solid var(--ref); outline-offset:-2px }}
.outs {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:11px }}
.out {{ border:1px solid var(--line); border-radius:10px; padding:14px 15px }}
.out.hero {{ border-color:var(--loss); border-width:2px }}
.out .k {{ font-size:10px; text-transform:uppercase; letter-spacing:.1em;
  color:var(--mut); margin-bottom:6px }}
.out .v {{ font-family:var(--mono); font-size:26px; font-weight:600;
  letter-spacing:-.02em; font-variant-numeric:tabular-nums }}
.out .m {{ font-family:var(--mono); font-size:11px; color:var(--mut); margin-top:4px }}
.ruinline {{ font-family:var(--mono); font-size:12.5px; margin-top:16px;
  padding:11px 14px; border-radius:8px; background:var(--zero) }}
/* tiers */
.tiers {{ display:flex; flex-direction:column; gap:9px }}
.tier {{ display:grid; grid-template-columns:26px 1fr auto; gap:14px; align-items:center;
  background:var(--surf); border:1px solid var(--line); border-radius:10px; padding:14px 17px }}
.tier .n {{ font-family:var(--mono); font-size:11px; color:var(--mut); font-weight:700 }}
.tier h3 {{ margin:0 0 3px; font-size:14.5px }}
.tier p {{ margin:0; font-size:12.5px }}
.tier .amt {{ font-family:var(--mono); font-size:17px; font-weight:600;
  white-space:nowrap; font-variant-numeric:tabular-nums }}
.tier.primary {{ border-color:var(--gain); border-width:2px }}
/* tables */
.scroll {{ overflow-x:auto }}
table {{ width:100%; border-collapse:collapse; font-family:var(--mono); font-size:12.5px;
  font-variant-numeric:tabular-nums }}
th {{ text-align:right; font-weight:500; color:var(--mut); font-size:10px;
  text-transform:uppercase; letter-spacing:.08em; padding:0 0 8px;
  border-bottom:1px solid var(--line) }}
th:first-child,td:first-child {{ text-align:left }}
td {{ text-align:right; padding:7px 0; border-bottom:1px solid var(--line) }}
tr:last-child td {{ border-bottom:0 }}
tr.mark td {{ background:rgba(0,161,132,.08); font-weight:600 }}
tr.bad td {{ color:var(--loss) }}
.card {{ background:var(--surf); border:1px solid var(--line); border-radius:11px; padding:18px }}
ul.chk {{ list-style:none; padding:0; margin:0; display:flex; flex-direction:column; gap:8px }}
ul.chk li {{ display:grid; grid-template-columns:20px 1fr; gap:11px; font-size:13.5px;
  color:var(--ink2) }}
ul.chk li::before {{ content:"\\25A2"; color:var(--gain); font-size:15px; line-height:1.3 }}
@media (prefers-reduced-motion:reduce) {{ * {{ transition:none!important }} }}
</style>

<div class="wrap">
<h1>Risk Card</h1>
<div class="sub">DERIVED FROM 994 DECISIONS / 262 SESSIONS &middot; COMPANION TO THE EDGE REPORT</div>

<p>Three limits, and they are <strong>not</strong> the same number. The per-decision cap
is the one that creates your edge; the day and week limits only stop a bad day from
compounding. Your old rule had a day stop and no trade cap &mdash; which is why it never worked.</p>

<h2>Calculator</h2>
<div class="calc">
  <div class="inrow">
    <div class="field"><label for="acct">Account size</label>
      <div class="money"><span>$</span>
        <input id="acct" type="number" value="2500" min="100" step="100"
               aria-describedby="acct-help"></div></div>
    <div class="field"><label id="risk-label">Risk per decision</label>
      <div class="seg" role="group" aria-labelledby="risk-label">
        <button data-r="1" aria-pressed="false">1%</button>
        <button data-r="2" aria-pressed="true">2%</button>
        <button data-r="3" aria-pressed="false">3%</button>
        <button data-r="4.2" aria-pressed="false">4.2%</button>
      </div></div>
  </div>
  <div class="outs">
    <div class="out hero"><div class="k">Cap per decision</div>
      <div class="v neg" id="o-cap">$50</div><div class="m" id="o-capm">2% of account</div></div>
    <div class="out"><div class="k">Stop for the day</div>
      <div class="v" id="o-day">$150</div><div class="m">3&times; the cap</div></div>
    <div class="out"><div class="k">Stop for the week</div>
      <div class="v" id="o-week">$300</div><div class="m">2&times; the day</div></div>
    <div class="out"><div class="k">Avg winner needed</div>
      <div class="v pos" id="o-win">$42</div><div class="m">cap &divide; 1.2 &mdash; or no edge</div></div>
    <div class="out"><div class="k">Max decisions/day</div>
      <div class="v">8</div><div class="m">and 2 losers ends it</div></div>
    <div class="out"><div class="k">Max gain / target</div>
      <div class="v" style="color:var(--mut)">none</div>
      <div class="m">targets cost money &mdash; see below</div></div>
  </div>
  <div class="ruinline" id="o-ruin"></div>
  <div class="ruinline" id="o-floor" style="display:none"></div>
  <p class="note" id="acct-help" style="margin-top:15px">Position size follows from the
  cap, not the other way round: enter small enough that a typical winner still clears
  the &ldquo;avg winner needed&rdquo; figure. If your wins come in under it, the cap is
  too tight for that size &mdash; trade bigger or accept no edge.</p>
</div>

<h2>The three limits</h2>
<div class="tiers">
  <div class="tier primary"><span class="n">1</span>
    <div><h3>Per decision &mdash; this is the one that matters</h3>
    <p>A bracket order attached at entry, every time. This single rule is what moves
    your payoff ratio from 0.81 to 1.35 and turns the edge positive.</p></div>
    <span class="amt neg" id="t-cap">$50</span></div>
  <div class="tier"><span class="n">2</span>
    <div><h3>Per day &mdash; circuit breaker</h3>
    <p>Three full stop-outs and the day is over. Also ends on 2 consecutive losers,
    whichever comes first &mdash; after one loss your win rate is 34.8%.</p></div>
    <span class="amt" id="t-day">$150</span></div>
  <div class="tier"><span class="n">3</span>
    <div><h3>Per week &mdash; backstop</h3>
    <p>Statistically almost never binds if rules 1 and 2 hold (it changed the
    backtest by $17). It exists to catch the week where you ignore them.</p></div>
    <span class="amt" id="t-week">$300</span></div>
</div>

<h2>Why there is no profit target</h2>
<div class="card scroll"><table>
<thead><tr><th>Daily profit target</th><th>Total P&amp;L</th><th>Sharpe</th></tr></thead><tbody>
<tr class="mark"><td>none</td><td>+4,345</td><td>2.32</td></tr>
<tr class="bad"><td>stop day at +$50</td><td>+644</td><td>0.49</td></tr>
<tr class="bad"><td>stop day at +$100 &mdash; the old rule</td><td>+2,436</td><td>1.65</td></tr>
<tr><td>stop day at +$200</td><td>+4,060</td><td>2.27</td></tr>
<tr><td>stop day at +$300</td><td>+4,721</td><td>2.45</td></tr>
</tbody></table></div>
<p class="note">The +$100 target costs roughly $1,900 across this sample. After a win
your rate is 63.0% &mdash; a target closes the day exactly when you are in your best
state. It made sense only as a substitute for a loss cap: with give-back unbounded,
quitting while ahead was the sole protection. Cap the losses and the day stop bounds
give-back already, so the target becomes pure cost. <strong>Fix the loss rule and the
profit rule stops being necessary.</strong></p>

<h2>Why the day stop alone failed you</h2>
<div class="card scroll"><table>
<thead><tr><th>Rule</th><th>Total P&amp;L</th><th>Sharpe</th></tr></thead><tbody>
<tr class="bad"><td>as traded &mdash; no rule</td><td>-6,426</td><td>-2.43</td></tr>
{"".join(f'<tr class="bad"><td>DAY stop -${d} only</td><td>{t:+,}</td><td>{s:.2f}</td></tr>' for d,t,s in DAY_ONLY)}
{"".join(f'<tr><td>TRADE cap -${c} only</td><td class="pos">{t:+,}</td><td class="pos">{s:.2f}</td></tr>' for c,t,s in TRADE_CAP)}
{"".join(f'<tr class="mark"><td>trade -${c} + day -${d}</td><td class="pos">{t:+,}</td><td class="pos">{s:.2f}</td></tr>' for c,d,t,s in COMBO)}
</tbody></table></div>
<p class="note">Every day-stop-only row is still negative. A daily limit cannot help
when a single trade blows through it on its own &mdash; and 111 of your decisions
(22% of losers) carried 59% of all your loss.</p>

<h2>Tightness sets your edge</h2>
<div class="card scroll"><table>
<thead><tr><th>Cap &divide; avg winner</th><th>Payoff</th><th>Edge</th></tr></thead><tbody>
{"".join(f'<tr class="{"mark" if r==1.20 else ("bad" if e<=0 else "")}"><td>{r:.2f}&times;</td><td>{p:.2f}</td><td>{e:+.1f}pp</td></tr>' for r,p,e in TIGHT)}
</tbody></table></div>
<p class="note">Account size is irrelevant here &mdash; only the ratio matters. Your edge
dies at 1.93&times;. The old $75 rule sat at 1.81&times;, just inside the cliff. Target 1.20&times;.</p>

<h2>Size sets your survival</h2>
<div class="card scroll"><table>
<thead><tr><th>Risk per decision</th><th>P(ruin) in 14 months</th><th>Median outcome</th></tr></thead><tbody>
{"".join(f'<tr class="{"mark" if r==2.0 else ("bad" if ru>3 else "")}"><td>{r}%</td><td>{ru}%</td><td>{m:.2f}&times;</td></tr>' for r,ru,m in RUIN)}
</tbody></table></div>
<p class="note">Day-block bootstrap, 20,000 trials, clustering preserved. Assumes the
1.20&times; cap is actually held. Your old 4.2% rule carries a 1-in-25 ruin chance even
with perfect exits &mdash; and a 24% chance at the looser 1.81&times; cap you were running.</p>

<h2>Before every session</h2>
<div class="card"><ul class="chk">
<li>Cap is set as a bracket order <em>before</em> entry &mdash; not in my head</li>
<li>I know my three numbers for today's account size</li>
<li>Two losing decisions in a row = platform closed, no exceptions</li>
<li>Eight decisions maximum, regardless of P&amp;L</li>
<li>Size unchanged until <code>j stats --quant</code> shows positive edge on 100+ new decisions</li>
</ul></div>

<h2>What this is built on</h2>
<p class="note">Win rate {WR:.1f}% over 994 decisions, average winner ${AVG_WIN:.2f}.
Edge and payoff figures are counterfactuals on your own fills &mdash; they assume you
could always exit at the cap, which on 0DTE gaps you sometimes cannot, so treat them
as upper bounds. Nothing here is evidence you now have the discipline; it is evidence
of what the discipline would have been worth. Re-measure with
<code>j stats --quant</code> after 100 fresh decisions.</p>
</div>

<script>
const A = document.getElementById('acct');
let risk = 2;
const f = n => '$' + Math.round(n).toLocaleString();
const RUIN = {{ '1': [0.0, 1.83], '2': [0.1, 2.65], '3': [0.9, 3.48], '4.2': [3.9, 4.44] }};
function paint() {{
  const a = Math.max(0, +A.value || 0);
  const cap = a * risk / 100, day = cap * 3, week = day * 2, win = cap / 1.2;
  document.getElementById('o-cap').textContent = f(cap);
  document.getElementById('o-capm').textContent = risk + '% of account';
  document.getElementById('o-day').textContent = f(day);
  document.getElementById('o-week').textContent = f(week);
  document.getElementById('o-win').textContent = f(win);
  document.getElementById('t-cap').textContent = f(cap);
  document.getElementById('t-day').textContent = f(day);
  document.getElementById('t-week').textContent = f(week);
  // A cap below the median winner ($28) gets shaken out by ordinary noise on
  // 0DTE — the backtest can't see winners a live stop would have killed.
  const fl = document.getElementById('o-floor');
  if (cap > 0 && cap < 30) {{
    fl.style.display = '';
    fl.innerHTML = '<b class="neg">Cap is below your median winner ($28).</b> ' +
      'A $' + Math.round(cap) + ' stop on 0DTE gets hit by normal noise, and the ' +
      'backtest cannot see the winners it would have killed. Need about $' +
      Math.ceil(30 / (risk / 100) / 100) * 100 + ' at ' + risk + '% for a workable cap.';
  }} else {{ fl.style.display = 'none'; }}
  const [ru, med] = RUIN[String(risk)];
  const el = document.getElementById('o-ruin');
  const cls = ru > 3 ? 'neg' : (ru > 0.5 ? 'warnc' : 'pos');
  el.innerHTML = 'At ' + risk + '% per decision: <b class="' + cls + '">' + ru +
    '% chance of ruin</b> over ~14 months, median outcome <b>' + med.toFixed(2) +
    '&times;</b> &mdash; ending near ' + f(a * med) + '.' +
    (ru > 3 ? '  <b class="neg">Too high. Use 2%.</b>' : '');
}}
A.addEventListener('input', paint);
document.querySelectorAll('.seg button').forEach(b => b.addEventListener('click', () => {{
  document.querySelectorAll('.seg button').forEach(x => x.setAttribute('aria-pressed', 'false'));
  b.setAttribute('aria-pressed', 'true');
  risk = parseFloat(b.dataset.r);
  paint();
}}));
paint();
</script>
"""

HTML = "".join(c if ord(c) < 128 else f"&#{ord(c)};" for c in HTML)
out = "/private/tmp/claude-501/-Users-ll-AiAgent-journal/319edf84-6782-4cf3-8a8b-11103aa1e3e9/scratchpad/risk-card.html"
open(out, "w").write(HTML)
print("wrote", out, len(HTML))
