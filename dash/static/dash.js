// The server computes every number (P&L, streak, expectancy, rule state).
// This file only formats those values and drives presentation: showing and
// hiding panels, opening an inline edit prompt, running the step-away
// countdown. It must never re-derive a total from raw trades.
const DATA = JSON.parse(document.getElementById('data').textContent);
const CSRF = document.querySelector('meta[name="csrf"]').content;

async function post(path, payload) {
  const res = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': CSRF},
    body: JSON.stringify(payload || {})
  });
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || 'request failed');
  return body;
}

const money = n => (n < 0 ? '-' : '+') + '$' + Math.abs(n).toFixed(2);
const cls = n => (n < 0 ? 'loss' : 'gain');
const pct = n => (n * 100).toFixed(1) + '%';

function renderLive(data) {
  const s = data.state;
  document.querySelector('#pnl .big').textContent = money(s.total_pnl);
  document.querySelector('#pnl .big').className = 'big num ' + cls(s.total_pnl);
  document.querySelector('#counter .big').textContent = s.decision_count;
  document.querySelector('#streak .big').textContent = s.streak;

  const shell = document.querySelector('main');
  shell.dataset.locked = s.locked ? '1' : '0';
  document.querySelector('#lockout').classList.toggle('hidden', !s.locked);
  document.querySelector('#lock-rule').textContent = s.lock_rule || '';

  const advisory = document.querySelector('#advisory');
  advisory.textContent = s.advisories.map(a => ({
    consec_losses: 'Two losers in a row. Step away — take 15. Not a stop, a pause.',
    max_trades: 'Past 8 decisions. Expectancy from here has been negative.',
    daily_stop_soft: 'Soft stop reached. Reassess before the next entry.'
  }[a] || a)).join('  ·  ');
  advisory.classList.toggle('hidden', s.advisories.length === 0);

  const tbody = document.querySelector('#trades tbody');
  tbody.innerHTML = '';
  data.trades.forEach((t, i) => {
    const tr = document.createElement('tr');
    if (t.synced) tr.className = 'synced';
    tr.innerHTML = `<td>${i + 1}</td><td>${t.symbol}</td><td>${t.side}</td>` +
      `<td class="${cls(t.pnl)}">${money(t.pnl)}</td>` +
      `<td>${t.synced ? 'synced' : '<button data-edit="' + t.id + '">edit</button>' +
        '<button class="danger" data-del="' + t.id + '">×</button>'}</td>`;
    tbody.appendChild(tr);
  });
}

function startStepAway(seconds) {
  const el = document.querySelector('#stepaway');
  let left = seconds;
  el.classList.remove('hidden');
  const tick = () => {
    const m = String(Math.floor(left / 60)).padStart(2, '0');
    const s = String(left % 60).padStart(2, '0');
    el.textContent = `step away — ${m}:${s}`;
    if (left-- <= 0) { clearInterval(id); el.textContent = 'clear. one setup, then reassess.'; }
  };
  tick();
  const id = setInterval(tick, 1000);
}

// Applies a `layout` list (from views.layout(), shape [{panel, visible}])
// to the panel <section> elements inside `main`. Hides panels marked
// invisible and re-orders the rest to match the list. Panels not present
// in the layout (e.g. #lockout on the live view, which is intentionally
// never hideable) are left exactly where they are — untouched, unmoved.
function applyLayout(main, layout) {
  if (!layout) return;
  layout.forEach(p => {
    const el = main.querySelector('#' + p.panel);
    if (el) el.classList.toggle('hidden', !p.visible);
  });
  layout.forEach(p => {
    const el = main.querySelector('#' + p.panel);
    if (el) main.appendChild(el);
  });
}

window.DASH = {post, renderLive, startStepAway, applyLayout, DATA, money, cls, pct};
