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
// Whole dollars, for the month grid. A calendar cell answers "how did this
// day go, and roughly how big" — the exact figure is one tap away on that
// day's review. Cents cost two characters that a seventh-of-a-phone-wide
// column does not have: -$1113.00 clipped to -$1113.0, which reads as a
// different and much smaller number.
const moneyRound = n => (n < 0 ? '-' : '+') + '$' + Math.round(Math.abs(n));
// Exactly zero is neither. A flat day painted green reads as a small win.
const cls = n => (n < 0 ? 'loss' : n > 0 ? 'gain' : 'flat');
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

// The same cap, seen at the position level. Scaling out of one position writes
// several rows, and a sentence per row would read as four small mistakes when
// it was one big one — so a breached position gets exactly one message naming
// the total and how many fills it took.
function positionSummaryText(w, cap) {
  return `${w.symbol} lost ${dollars(w.pnl)} across ${w.fill_count} fills ` +
         `— past your ${dollars(cap)} cap.`;
}

// Builds the whole #cap-note. Position messages come first because the
// position total is the bigger, truer number. Any fill already covered by a
// breached position is dropped from the per-fill sentences: it is the same
// dollars, and saying "TSLA lost $315 across 4 fills" and then "trade #1 lost
// $158" invites him to read them as two separate losses. The row chip still
// marks that oversized fill, which is where the fill-level detail belongs.
function capNoteText(capWarnings, positionWarnings, cap) {
  const covered = new Set();
  positionWarnings.forEach(p => (p.fills || []).forEach(i => covered.add(i)));
  const uncovered = capWarnings.filter(w => !covered.has(w.index));
  const lines = positionWarnings.map(p => positionSummaryText(p, cap));
  if (uncovered.length) lines.push(capSummaryText(uncovered, cap));
  return lines.join('  ·  ');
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

// Writes a value and, when it actually changed, replays the flash keyframe so
// a fill you weren't watching for cannot slide past. Reading offsetWidth is
// what forces the restart; without it the class re-add is coalesced away.
function setNum(el, text, extraClass) {
  const changed = el.textContent !== String(text);
  el.textContent = text;
  el.className = (extraClass || el.className.replace(/\s*flash\b/, '')).trim();
  if (!changed) return;
  el.classList.remove('flash');
  void el.offsetWidth;
  el.classList.add('flash');
}

function renderLive(data) {
  const s = data.state;
  setNum(document.querySelector('#pnl .big'), money(s.total_pnl),
         'big num ' + cls(s.total_pnl));
  setNum(document.querySelector('#counter .big'), s.decision_count, 'big num');
  setNum(document.querySelector('#streak .big'), s.streak, 'big num');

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
  const positionWarnings = s.position_warnings || [];
  const capNote = document.querySelector('#cap-note');
  const anyBreach = capWarnings.length || positionWarnings.length;
  capNote.textContent = anyBreach
    ? capNoteText(capWarnings, positionWarnings, DATA.markers.cap) : '';
  capNote.classList.toggle('hidden', !anyBreach);
  const capRows = new Map(capWarnings.map(w => [w.index, w.pnl]));
  // Every fill of a breached position is tinted so the group reads as one
  // block, but only the first fill carries the position chip — repeating
  // "-$315.00" on four rows would look like four separate $315 losses.
  const positionRows = new Map();
  positionWarnings.forEach(p => (p.fills || []).forEach((i, n) => {
    positionRows.set(i, n === 0 ? p : null);
  }));

  const tbody = document.querySelector('#trades tbody');
  tbody.innerHTML = '';
  data.trades.forEach((t, i) => {
    const tr = document.createElement('tr');
    const rowClasses = [];
    if (t.synced) rowClasses.push('synced');
    if (capRows.has(i)) rowClasses.push('over-cap');
    if (positionRows.has(i)) rowClasses.push('in-over-cap-position');
    if (rowClasses.length) tr.className = rowClasses.join(' ');
    let chip = capRows.has(i)
      ? ' <span class="chip cap" title="past the per-trade cap">over cap</span>' : '';
    const lead = positionRows.get(i);
    if (lead) {
      // Only markup and numbers this file produced — dollars() is arithmetic on
      // a server-computed float, never a stored string.
      chip += ' <span class="chip position" title="this position, all fills">' +
              `position ${dollars(lead.pnl)}</span>`;
    }
    // Only markup this file authored goes through innerHTML. Every value
    // that came from a database row — symbol, side, the note — is written
    // with textContent, so a stored string can never be parsed as markup.
    tr.innerHTML = '<td class="num"></td><td class="sym"></td><td class="side"></td>' +
      `<td class="${cls(t.pnl)}">${money(t.pnl)}${chip}</td>` +
      `<td class="notecell" data-note="${Number(t.id)}"></td>` +
      `<td class="actions">${t.synced ? 'synced' : '<button data-edit="' + Number(t.id) + '">edit</button>' +
        '<button class="danger" data-del="' + Number(t.id) + '">×</button>'}</td>`;
    tr.querySelector('td.num').textContent = i + 1;
    tr.querySelector('td.sym').textContent = t.symbol;
    tr.querySelector('td.side').textContent = t.side;
    const cell = tr.querySelector('.notecell');
    cell.textContent = t.note || '+ note';
    cell.classList.toggle('placeholder', !t.note);
    tbody.appendChild(tr);
  });
}

// Click a note cell to edit it in place. Enter saves, Escape cancels, blur
// saves — the same three keys every inline editor has, so it needs no
// explaining. onSaved re-renders whatever view called this.
function bindNoteEditing(root, onSaved) {
  root.addEventListener('click', e => {
    const cell = e.target.closest('.notecell');
    if (!cell || cell.querySelector('textarea')) return;
    const id = cell.dataset.note;
    const current = cell.classList.contains('placeholder') ? '' : cell.textContent;
    cell.textContent = '';
    cell.classList.remove('placeholder');
    const box = document.createElement('textarea');
    box.className = 'noteedit';
    box.rows = 2;
    box.value = current;
    box.placeholder = 'setup, what you saw, why you took it';
    cell.appendChild(box);
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);

    let done = false;
    const restore = (text) => {
      cell.textContent = text || '+ note';
      cell.classList.toggle('placeholder', !text);
    };
    const finish = async (save) => {
      if (done) return;
      done = true;
      if (!save) return restore(current);      // Escape: nothing was written
      try {
        // The day matters: every trade write answers with {state, trades} for
        // `day`, and the server defaults it to today. Without this, saving a
        // note while looking at a past session re-renders the page as today.
        onSaved(await post(`/api/trade/${id}/note`,
                           {note: box.value, day: DATA.day}));
      } catch (err) {
        alert(err.message);
        restore(current);
      }
    };
    box.addEventListener('keydown', ev => {
      if (ev.key === 'Escape') { ev.preventDefault(); finish(false); }
      if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); finish(true); }
    });
    box.addEventListener('blur', () => finish(true));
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

// Every page shows which account it is looking at. Getting this wrong is the
// expensive mistake — two accounts, one login, very different P&L.
function showAccount() {
  const el = document.querySelector('#acct');
  const h = DATA.header;
  if (!el || !h) return;
  const tail = '#…' + String(h.account || '').slice(-4);
  // Nicknames often just are the last four digits — don't print them twice.
  el.textContent = h.nickname && h.nickname !== String(h.account).slice(-4)
    ? h.nickname + ' · ' + tail : tail;
}
document.addEventListener('DOMContentLoaded', showAccount);

window.DASH = {post, renderLive, startStepAway, emptyNote, setNum, showAccount,
               bindNoteEditing, DATA, money, moneyRound, cls, pct,
               // Exported so the cap copy can be asserted directly. These are
               // the only strings that tell him a rule broke; a silent typo
               // here is a rule that stops being read.
               capSummaryText, positionSummaryText, capNoteText};
