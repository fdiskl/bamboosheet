// Messy files: a quiet bar with what is worth fixing first, the window behind it (Clean > Suggestions), and the window that
// merges values spelled in more than one way. Nothing here is applied by itself, and nothing here holds up the table: the
// engine is asked a moment after the sheet is shown, and a failure is not an error worth a message.
import { h, clear, icon, fmtInt, debounce } from './util.js';
import { ctx, call, on, runOp, sheetInfo } from './ctx.js';
import { modal, errorBox } from './dialogs.js';

const KEY = 'bamboosheet.dismissed';
const read = () => { try { return JSON.parse(localStorage.getItem(KEY) || '{}') || {}; } catch { return {}; } };

// What a person calls "this file": the path the sheet was opened from, else the sheet's own name.
function fileKey(name) {
  const open = (ctx.state?.steps || []).find((s) => s.op === 'open' && s.sheet === name && s.params?.path);
  return open ? open.params.path : 'sheet:' + name;
}
const dismissedFor = (name) => read()[fileKey(name)] || [];
function dismiss(name, ids) {
  const all = read(), key = fileKey(name);
  all[key] = [...new Set([...(all[key] || []), ...ids])].slice(-200);
  try { localStorage.setItem(KEY, JSON.stringify(all)); } catch { /* storage blocked: it comes back next time */ }
}

// A sheet typed by hand has blank rows by design (the room to type in); empty rows are only worth saying for a file.
// The bar, the number on Clean and the window all use this list, so that they never disagree.
const worthSaying = (name, list) => {
  const fromFile = (ctx.state?.steps || []).some((st) => st.op === 'open' && st.sheet === name);
  return (list || []).filter((x) => fromFile || x.id !== 'empty_rows');
};

const example = (e) => `“${e.from}” → ${e.to === '' ? '(empty)' : e.to}`;

// The files whose bar has been shown: once is enough, after that a number on Clean. Kept in the browser, so that a reload does not bring it back.
const SHOWN_KEY = 'bamboosheet.barshown';
const barShown = {
  has: (k) => { try { return (JSON.parse(localStorage.getItem(SHOWN_KEY) || '[]') || []).includes(k); } catch { return false; } },
  add: (k) => { try { const l = JSON.parse(localStorage.getItem(SHOWN_KEY) || '[]') || []; if (!l.includes(k)) localStorage.setItem(SHOWN_KEY, JSON.stringify([...l, k].slice(-200))); } catch { /* storage blocked: it comes back next time */ } },
};
let found = { sheet: null, rev: null, list: [] };   // the last answer, for the menu and the window

export const suggestionCount = () => (found.sheet === ctx.sheetName ? found.list.length : 0);
let repaint = () => {};   // set by initSuggestions: the bar and the number on Clean follow `found`

// ---- the bar ----------------------------------------------------------------------------------------------------------

export function initSuggestions(bars) {
  const bar = h('div', { class: 'bar suggest-bar', hidden: true, role: 'region', 'aria-label': 'Suggestions' });
  bars.append(bar);
  let seq = 0;

  const badge = (n) => ctx.setBadge?.('clean', n);
  repaint = () => paint();
  const hide = () => { bar.hidden = true; clear(bar); };
  const paint = () => {
    const list = found.sheet === ctx.sheetName ? found.list.filter((s) => !dismissedFor(found.sheet).includes(s.id)) : [];
    badge(0);
    if (!list.length) { hide(); return; }
    if (barShown.has(fileKey(found.sheet)) && bar.hidden) { badge(list.length); return; }   // the bar came once for this file: now a number on Clean
    barShown.add(fileKey(found.sheet));
    const s = list[0];
    clear(bar);
    const body = h('span', { class: 'sug-text' }, h('span', { text: s.text }));
    if (s.examples?.length) body.append(h('span', { class: 'sug-ex', text: ' ' + s.examples.slice(0, 2).map(example).join(',  ') }));
    bar.append(body, h('span', { class: 'grow' }));
    if (s.ambiguous && s.choices) for (const c of s.choices) bar.append(h('button', { class: 'btn small', type: 'button', onClick: () => applyOne(s.op, c.params) }, c.label));
    else bar.append(h('button', { class: 'btn small', type: 'button', onClick: () => applyOne(s.op, s.params) }, 'Apply'));
    if (list.length > 1) bar.append(h('button', { class: 'btn small quiet', type: 'button', onClick: () => openSuggestions() }, `${list.length - 1} more`));
    bar.append(h('button', { class: 'tbtn', type: 'button', title: 'Hide these suggestions for this file', 'aria-label': 'Hide the suggestions', onClick: () => { dismiss(found.sheet, list.map((x) => x.id)); hide(); } }, icon('close', 11)));
    bar.hidden = false;
  };
  const ask = async () => {
    const s = sheetInfo();
    if (!s || !s.columns.length || !s.rows) { found = { sheet: null, rev: null, list: [] }; hide(); badge(0); return; }
    const my = ++seq;
    try {
      const r = await call('suggestions', { sheet: s.name });
      if (my !== seq || sheetInfo()?.name !== s.name) return;
      found = { sheet: s.name, rev: r.rev, list: worthSaying(s.name, r.suggestions) };
    } catch { if (my === seq) found = { sheet: null, rev: null, list: [] }; }
    paint();
  };
  const later = debounce(ask, 1200);
  on('state', ({ state }) => {
    if (found.sheet === ctx.sheetName && found.rev === state.rev) { paint(); return; }
    // what was found for an older version no longer stands: not shown while the new look is being made
    if (found.sheet !== ctx.sheetName || found.rev !== state.rev) { hide(); if (found.sheet !== ctx.sheetName) badge(0); }   // another sheet: its number is not this one's
    later();
  });
}

async function applyOne(op, params) {
  await runOp(op, params);
}

// ---- Clean > Suggestions ----------------------------------------------------------------------------------------------

export async function openSuggestions() {
  const sheet = ctx.sheetName;
  const m = modal({ title: 'Suggestions', sub: sheet, width: 640, help: 'suggestions' });
  const box = h('div', { class: 'sug-list' });
  const err = errorBox();
  m.body.append(box, err);
  m.foot.append(h('button', { class: 'btn primary', onClick: () => m.close() }, 'Close'));
  const draw = (list) => {
    clear(box);
    if (!list.length) { box.append(h('p', { class: 'plain', text: 'Nothing to suggest. The columns look tidy.' })); return; }
    box.append(h('p', { class: 'plain', text: 'Found by looking at the data. Nothing changes until you press a button.' }));
    for (const s of list) {
      const act = (params) => async () => { err.textContent = ''; const st = await runOp(s.op, params, { onError: (e) => { err.textContent = e.message; } }); if (st) m.close(); };
      const btns = s.ambiguous && s.choices ? s.choices.map((c) => h('button', { class: 'btn small', type: 'button', onClick: act(c.params) }, c.label))
        : [h('button', { class: 'btn small primary', type: 'button', onClick: act(s.params) }, 'Apply')];
      box.append(h('div', { class: 'sug' }, h('div', { class: 'sug-main' }, h('div', { class: 'sug-text', text: s.text }),
        s.examples?.length ? h('div', { class: 'sug-exs' }, ...s.examples.map((e) => h('div', { class: 'sug-ex', text: example(e) }))) : null),
      h('div', { class: 'sug-act' }, ...btns)));
    }
  };
  box.append(h('div', { class: 'pv-hint', text: 'Looking at the columns…' }));
  try {
    const r = await call('suggestions', { sheet });
    const list = worthSaying(sheet, r.suggestions);
    draw(list);
    // what this window found is what the number on Clean must say too
    if (sheet === ctx.sheetName && ctx.state?.rev === r.rev) { found = { sheet, rev: r.rev, list }; repaint(); }
  } catch (e) { clear(box); err.textContent = e.message; }
  m.body.querySelector('button')?.focus();
}

// ---- values that mean the same ----------------------------------------------------------------------------------------

const SHOWN = 200;

export async function openSimilarValues(col) {
  const sheet = ctx.sheetName;
  const info = sheetInfo();
  const label = info?.columns[col]?.label ?? '';
  const m = modal({ title: 'Unify similar spellings', sub: `${sheet}  ${label}`, width: 640, className: 'similar', help: 'merge_similar' });
  const box = h('div', { class: 'sim-list' });
  const err = errorBox();
  const go = h('button', { class: 'btn primary', disabled: true }, 'Merge');
  m.body.append(h('p', { class: 'plain', text: 'Values that look like the same thing written differently. Tick the groups to merge, and pick the spelling each one should become.' }), box, err);
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), go);
  box.append(h('div', { class: 'pv-hint', text: 'Comparing the values…' }));
  let groups = [];
  try { groups = (await call('similar_values', { sheet, col })).groups || []; } catch (e) { clear(box); err.textContent = e.message; return; }
  const state = groups.map((g) => ({ on: g.ticked ?? !!g.certain, to: g.best }));
  let shown = SHOWN;
  const sum = () => {
    const n = state.filter((x) => x.on).length;
    go.disabled = n === 0;
    go.textContent = n ? `Merge ${fmtInt(n)} group${n === 1 ? '' : 's'}` : 'Merge';
  };
  const draw = () => {
    clear(box);
    if (!groups.length) { box.append(h('p', { class: 'plain', text: `No values of “${label}” look alike.` })); sum(); return; }
    groups.slice(0, shown).forEach((g, gi) => {
      const st = state[gi];
      const cb = h('input', { type: 'checkbox', checked: st.on, 'aria-label': `Merge the group of ${g.values.map((v) => v[0]).slice(0, 2).join(', ')}` });
      cb.addEventListener('change', () => { st.on = cb.checked; sum(); });
      const radios = g.values.map(([text, n]) => {
        const r = h('input', { type: 'radio', name: 'sim' + gi, checked: st.to === text, 'aria-label': `Use ${text}` });
        r.addEventListener('change', () => { st.to = text; if (!cb.checked) { cb.checked = true; st.on = true; sum(); } });
        return h('label', { class: 'sim-val' }, r, h('span', { class: 'sim-text', text: text === '' ? '(empty)' : text.replace(/^ | $/g, '·'), title: JSON.stringify(text) }), h('span', { class: 'sim-n', text: fmtInt(n) }));
      });
      box.append(h('div', { class: 'sim-group' + (g.certain ? '' : ' unsure') }, h('div', { class: 'sim-tick' }, cb),
        h('div', { class: 'sim-vals' }, ...radios),
        h('div', { class: 'sim-note', text: g.certain ? '' : 'Less certain' })));
    });
    if (groups.length > shown) box.append(h('button', { class: 'btn small', type: 'button', onClick: () => { shown += SHOWN; draw(); } }, `Show more (${fmtInt(groups.length - shown)} more groups)`));
    sum();
  };
  go.addEventListener('click', async () => {
    const map = {};
    groups.forEach((g, i) => { if (state[i].on) for (const [text] of g.values) if (text !== state[i].to) map[text] = state[i].to; });
    if (!Object.keys(map).length) { err.textContent = 'Every value is already the one it should become.'; return; }
    err.textContent = ''; go.disabled = true;
    const st = await runOp('merge_values', { col, map }, { onError: (e) => { err.textContent = e.message; } });
    if (st) m.close(); else sum();
  });
  draw();
  m.body.querySelector('input')?.focus();
}
