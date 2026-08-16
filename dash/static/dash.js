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
const dollars = n => '$' + Math.abs(n).toFixed(2);

// Presentation only: cap_warnings already tells us which trade(s) breached
// the per-trade cap and by how much. This just turns that list into English
// and pulls the threshold from DATA.markers.cap — never a hardcoded -50.
function capSummaryText(warnings, cap) {
  const capAmt = dollars(cap);
  if (warnings.length === 1) {
    const w = warnings[0];
    return `Trade #${w.index + 1} lost ${dollars(w.pnl)} — past your ${capAmt} cap.`;
  }
  const parts = warnings.map(w => `#${w.index + 1} (${dollars(w.pnl)})`).join(', ');
  return `${warnings.length} trades lost more than your ${capAmt} cap: ${parts}.`;
}

// A header-only table looks like a bug. If nothing was appended, say why the
// panel is empty instead of leaving column labels floating over nothing.
function emptyNote(selector, text) {
  const body = document.querySelector(selector);
  if (!body || body.children.length) return;
  const head = body.closest('table').querySelector('thead');
  const cols = head ? head.querySelectorAll('th').length : 1;
  if (head) head.hidden = true;   // column labels over nothing read as a bug
  const td = document.createElement('td');
  td.colSpan = cols;
  td.className = 'empty';
  td.textContent = text;
  const tr = document.createElement('tr');
  tr.appendChild(td);
  body.appendChild(tr);
}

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

  // Cap threshold always comes from the page's original view model (DATA),
  // not from `data`, because /api/trade and friends echo back only
  // {state, trades} — no markers. DATA.markers.cap is set once at load and
  // never changes for this page.
  const capWarnings = s.cap_warnings || [];
  const capNote = document.querySelector('#cap-note');
  capNote.textContent = capWarnings.length
    ? capSummaryText(capWarnings, DATA.markers.cap) : '';
  capNote.classList.toggle('hidden', capWarnings.length === 0);
  const capRows = new Map(capWarnings.map(w => [w.index, w.pnl]));

  const tbody = document.querySelector('#trades tbody');
  tbody.innerHTML = '';
  data.trades.forEach((t, i) => {
    const tr = document.createElement('tr');
    const rowClasses = [];
    if (t.synced) rowClasses.push('synced');
    if (capRows.has(i)) rowClasses.push('over-cap');
    if (rowClasses.length) tr.className = rowClasses.join(' ');
    const chip = capRows.has(i)
      ? ' <span class="chip cap" title="past the per-trade cap">over cap</span>' : '';
    tr.innerHTML = `<td>${i + 1}</td><td>${t.symbol}</td><td>${t.side}</td>` +
      `<td class="${cls(t.pnl)}">${money(t.pnl)}${chip}</td>` +
      `<td class="actions">${t.synced ? 'synced' : '<button data-edit="' + t.id + '">edit</button>' +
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

window.DASH = {post, renderLive, startStepAway, emptyNote, DATA, money, cls, pct};
