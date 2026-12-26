// Big files are looked at from disk: the bar that says how much is loaded, rows read from disk while scrolling,
// the window to choose rows and columns, and the guard for typing into a row that is only on disk.
import { h, clear, fmtInt } from './util.js';
import { call, ctx, mutation, sheetInfo } from './ctx.js';
import * as toast from './toast.js';
import { modal, errorBox } from './dialogs.js';
import { bigChecks, bigSelect, MANY } from './picker.js';

let now = null;        // the engine's answer for the shown sheet, with the sheet name: {sheet, loaded, rows, rows_known, done, ...}
let partial = 0;       // rows the open step loaded when it loaded only the start of a file
let grid = null, bar = null, timer = 0, seq = 0;
let loading = null;   // while all rows are being read: {t0, seconds}, the bar counts and offers Stop

export const diskNow = () => now;
// What the whole file will take in memory: the engine's estimate, else about three times its size as text.
const estimateGb = (d) => (d.estimate_gb != null ? d.estimate_gb : d.bytes ? d.bytes * 3 / 1e9 : null);

export function bytesText(n) {
  if (!Number.isFinite(n)) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0, x = n;
  while (x >= 1000 && i < u.length - 1) { x /= 1000; i++; }
  return `${x >= 100 || i === 0 ? Math.round(x) : x >= 10 ? x.toFixed(0) : x.toFixed(1)} ${u[i]}`;
}
export function secondsText(s) {
  if (!(s >= 0)) return '';
  if (s < 1) return 'under a second';
  if (s < 60) return `${Math.round(s)} s`;
  return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

// The rows the open step of a sheet loaded when it loaded only the start of a file, else 0.
function openedRows(name) {
  for (const st of ctx.state?.steps || []) {
    const o = st.op === 'open' && st.params && st.params.options;
    if (o && (st.sheet == null || st.sheet === name)) { if (o.nrows) return o.nrows; if (o.rows) return -1; } // -1: a choice of rows, not the first ones
  }
  return 0;
}

// "(first 200 rows)": what the figures at the bottom, filters, charts and exports are of; null for a whole sheet.
export function figureNote() {
  const s = sheetInfo();
  if (now && now.sheet === s?.name) return `first ${fmtInt(now.loaded)} rows`;
  if (partial > 0) return `first ${fmtInt(s?.rows ?? partial)} rows`;
  return partial ? 'rows chosen from the file' : null;
}

export function initBig(g, barEl) {
  grid = g; bar = barEl;
  bar.classList.add('disk-bar');
  bar.setAttribute('role', 'status');
}

export function syncBig(onChange) {
  clearTimeout(timer);
  const my = ++seq;
  const s = sheetInfo();
  partial = s ? openedRows(s.name) : 0;
  if (!s || !partial) { set(null, onChange); return; }
  call('disk', { sheet: s.name }).then((d) => {
    if (my !== seq) return;
    const ok = d && d.available !== false && d.loaded != null;
    if (d?.whole) partial = 0;   // an Excel sheet that holds all of its file
    set(ok ? { ...d, sheet: s.name } : null, onChange);
    if (ok && !d.done) timer = setTimeout(() => syncBig(onChange), 1500);
  }).catch(() => { if (my === seq) set(null, onChange); });
}

function set(d, onChange) {
  now = d;
  // an Excel file cannot be read from disk row by row: the grid shows the loaded rows only
  grid.setDisk(d && d.kind !== 'excel' ? { sheet: d.sheet, loaded: d.loaded, total: Math.max(d.loaded, d.rows_known ?? d.rows ?? d.loaded) } : null);
  render();
  onChange?.();
}

function render() {
  clear(bar);
  const s = sheetInfo();
  bar.hidden = !(now || partial) || !s;
  if (bar.hidden) return;
  const d = now;
  let text;
  if (loading) {
    const secs = Math.round((Date.now() - loading.t0) / 1000);
    bar.append(h('span', { class: 'disk-text', text: `Loading all rows\u2026 ${secs} s${loading.seconds ? ` (about ${secondsText(loading.seconds)} in all)` : ''}` }), h('span', { class: 'grow' }),
      h('button', { class: 'btn small', onClick: (e) => { e.currentTarget.disabled = true; call('stop').catch(() => {}); } }, 'Stop'));
    return;
  }
  if (d && d.kind === 'excel') {
    const about = d.rows ? ` of about ${fmtInt(d.rows)}` : '';
    text = d.chosen ? `Only some rows of the file are loaded (${fmtInt(d.loaded)} rows).`
      : d.touched ? `This sheet was made from only the first ${fmtInt(d.first)} rows of the file${d.rows ? `, which has about ${fmtInt(d.rows)}` : '; the file has more rows'}.`
      : d.rows ? `Only the first ${fmtInt(d.loaded)}${about} rows are loaded.` : `Only the first ${fmtInt(d.loaded)} rows are loaded; the file has more rows.`;
  } else if (d) {
    const total = Math.max(d.loaded, d.rows ?? d.rows_known ?? d.loaded);
    const of = d.done ? fmtInt(d.rows_known ?? total) : `about ${fmtInt(total)}`;
    const part = d.bytes ? ` (${bytesText(d.bytes * d.loaded / Math.max(total, d.loaded, 1))} of ${bytesText(d.bytes)})` : '';
    // the file is still being counted and nothing is known past the loaded rows: no total yet, not "of about 202"
    text = !d.done && total <= d.loaded ? `First ${fmtInt(d.loaded)} rows are loaded. Counting the rest of the file\u2026` : `First ${fmtInt(d.loaded)} of ${of} rows are loaded${part}.`;
  } else if (partial > 0) text = `Only the first ${fmtInt(s.rows)} rows of the file are loaded.`;
  else text = `Only ${fmtInt(s.rows)} rows chosen from the file are loaded.`;
  bar.append(h('span', { class: 'disk-text', text }));
  if (d?.changed) bar.append(h('span', { class: 'disk-warn', text: d.why || 'The file has changed on disk.' }));
  else if (d?.error) bar.append(h('span', { class: 'disk-warn', text: d.error }));
  bar.append(h('span', { class: 'grow' }),
    h('button', { class: 'btn small', onClick: () => openLoadDialog() }, 'Choose rows and columns...'));
  const gb = d && d.kind !== 'excel' ? estimateGb(d) : null, secs = d?.seconds;
  const detail = [gb != null ? `about ${bytesText(gb * 1e9)}` : null, secs != null ? secondsText(secs) : null].filter(Boolean).join(', ');
  bar.append(h('button', { class: 'btn small', onClick: () => loadAll(),
    title: d?.kind === 'excel' ? 'An Excel sheet is read whole or not at all. Saved once as Parquet or CSV, the same data opens at once and can be scrolled without loading it.' : null },
  detail ? `Load all (${detail})` : 'Load all'));
}

export async function loadAll(sheet, force = false) {
  const s = sheetInfo(); if (!s || loading) return null;
  const target = sheet || s.name;
  let largeErr = null;
  const onError = (e) => { if (e.body?.large) largeErr = e; else toast.error(e.message); };
  if (sheet && sheet !== s.name) {   // another sheet than the shown one (picked in the save window): loaded, said, and not shown with the bar
    const r = await mutation('load_more', { sheet, all: true, ...(force ? { force: true } : {}) }, { onError });
    if (largeErr && !force) {
      const { confirmDialog } = await import('./dialogs.js');
      if (await confirmDialog('This sheet is large', largeErr.message, 'Load it anyway', true)) return loadAll(sheet, true);
      return null;
    }
    if (r) toast.info(`All rows of ${sheet} are loaded. Save it again.`, 8000);
    return r;
  }
  loading = { t0: Date.now(), seconds: now?.seconds };
  const tick = setInterval(render, 1000);
  render();
  let r;
  try { r = await mutation('load_more', { sheet: target, all: true, ...(force ? { force: true } : {}) }, { onError }); }
  finally { clearInterval(tick); loading = null; render(); }
  if (largeErr && !force) {
    const { confirmDialog } = await import('./dialogs.js');
    if (await confirmDialog('This sheet is large', largeErr.message, 'Load it anyway', true)) return loadAll(sheet, true);
  }
  return r;
}

// Typing into a row that is only on disk: said, with the button.
export function diskOnly() {
  toast.info('This row is only on disk. Load all the rows first, then it can be changed.', 10000, { label: 'Load all', run: () => loadAll() });
  return true;
}
// For changes by range: true (and said) when the range reaches rows that are only on disk.
export function guardRows(r1) {
  if (!grid?.disk || r1 < grid.loadedRows) return false;
  return diskOnly();
}

// Rows of a block: the loaded part from the sheet, the rest from disk.
export async function fetchRows(sheet, start, count, c0, c1) {
  const win = c0 === undefined ? {} : { c0, c1 };
  const d = now;
  if (!d || d.sheet !== sheet || d.kind === 'excel' || start + count <= d.loaded) return call('rows', { sheet, start, count, ...win });
  const disk = (from) => call('disk_rows', { sheet, start: from, stop: start + count, ...win });
  if (start >= d.loaded) return disk(start);
  const [a, b] = [await call('rows', { sheet, start, count: d.loaded - start, ...win }), await disk(d.loaded)];
  return { ...a, index: a.index.concat(b.index), rows: a.rows.concat(b.rows) };
}

// ---- Choose rows and columns -----------------------------------------------------------------

// Columns named alike belong together: Name[0], Name[1]... and ch_1, ch_2...
function partsOf(labels) {
  const by = new Map();
  labels.forEach((l, i) => {
    const m = /^(.*)\[\d+\]$/.exec(l) || /^(.*?)[_ ]?\d+$/.exec(l);
    if (m && m[1]) { const key = /\[\d+\]$/.test(l) ? m[1] + '[...]' : m[1] + '_...'; if (!by.has(key)) by.set(key, []); by.get(key).push(i); }
  });
  return [...by].filter(([, ix]) => ix.length >= 3);
}

const WHERE_OPS = [['eq', 'is'], ['ne', 'is not'], ['gt', 'is greater than'], ['ge', 'is at least'], ['lt', 'is less than'], ['le', 'is at most'], ['contains', 'contains'], ['starts', 'starts with']];

export function openLoadDialog() {
  const s = sheetInfo(); if (!s) return;
  const d = now || { loaded: s.rows, rows: s.rows, rows_known: s.rows, bytes: null, estimate_gb: null };
  const cols = s.columns;
  const total = Math.max(d.loaded, d.rows ?? d.rows_known ?? d.loaded);
  const pos = grid.showsPositions(), shift = pos ? 1 : 0;   // the numbers are those the grid shows
  const m = modal({ title: 'Choose rows and columns', width: 520 });
  const st = { rows: 'all', from: '', to: '', every: 10, keep: '', col: 0, op: 'eq', value: '', cols: 'all', chosen: new Set() };
  const err = errorBox();
  const memo = h('div', { class: 'load-memo', 'aria-live': 'polite' });
  const body = h('div', { class: 'load-body' });
  m.body.append(body, memo, err);
  const num = (x) => { const n = parseInt(String(x).replace(/[ ,]/g, ''), 10); return Number.isFinite(n) ? n : null; };

  const sel = (opts, value, on, label) => {
    const el = h('select', { 'aria-label': label }, ...opts.map(([v, t]) => h('option', { value: v, text: t })));
    el.value = value; el.addEventListener('change', () => on(el.value)); return el;
  };
  const input = (key, ph, label, narrow = true) => {
    const el = h('input', { type: 'text', inputMode: 'numeric', value: st[key], placeholder: ph, 'aria-label': label, spellcheck: false, class: narrow ? 'narrow' : null });
    el.addEventListener('input', () => { st[key] = el.value; memory(); }); return el;
  };
  const field = (label, ...kids) => h('div', { class: 'field' }, h('label', { class: 'flabel', text: label }), ...kids);

  function draw() {
    clear(body);
    const rowsSel = sel([['all', 'All rows'], ['range', 'From one row to another'], ...(d.kind === 'excel' ? [] : [['every', 'Every few rows'], ['where', 'Rows where a column has a value']])], st.rows,
      (v) => { st.rows = v; draw(); }, 'Rows');
    body.append(field('Rows', rowsSel));
    if (st.rows === 'range') {
      body.append(h('div', { class: 'frow' }, field('From row', input('from', pos ? '1' : '0', 'From row')), field('To row', input('to', fmtInt(total - 1 + shift), 'To row'))));
      body.append(field('Keep the first rows as well', input('keep', '0', 'Keep the first rows'), 'The row with the positions and other head rows can stay when later rows are wanted.'));
    } else if (st.rows === 'every') {
      body.append(field('Take every', input('every', '10', 'Every nth row'), 'Row 1, then every nth row after it.'));
    } else if (st.rows === 'where') {
      const colSel = cols.length > MANY
        ? (() => { const b = bigSelect({ items: cols.map((c, i) => ({ value: i, label: c.label })), value: st.col, label: 'Column' }); b.addEventListener('change', () => { st.col = +b.value; memory(); }); return b; })()
        : sel(cols.map((c, i) => [String(i), c.label]), String(st.col), (v) => { st.col = +v; memory(); }, 'Column');
      body.append(field('Keep rows where', colSel, sel(WHERE_OPS, st.op, (v) => { st.op = v; }, 'Is'), input('value', 'Value', 'Value', false)));
      body.append(h('div', { class: 'fhelp', text: 'The file is read in pieces and only the matching rows are kept.' }));
    }
    body.append(field('Columns', sel([['all', 'All columns'], ['some', 'Only some columns']], st.cols, (v) => { st.cols = v; draw(); }, 'Columns')));
    if (st.cols === 'some') {
      const items = cols.map((c, i) => ({ value: i, label: c.label, kind: c.kind }));
      const checks = bigChecks({ items, selected: st.chosen, label: 'Columns to load', onChange: () => { memory(); paintParts(); } });
      const parts = partsOf(cols.map((c) => c.label));
      const partRow = h('div', { class: 'load-parts' });
      const paintParts = () => {
        clear(partRow);
        for (const [name, ix] of parts.slice(0, 12)) {
          const all = ix.every((i) => st.chosen.has(i));
          partRow.append(h('button', { type: 'button', class: 'btn small', 'aria-pressed': String(all), title: all ? 'Take them out again' : 'Add all of them',
            onClick: () => { for (const i of ix) (all ? st.chosen.delete(i) : st.chosen.add(i)); checks.redraw(); paintParts(); memory(); } }, `${name} (${fmtInt(ix.length)})`));
        }
      };
      paintParts();
      body.append(parts.length ? field('Parts', partRow) : null, field('Columns to load', checks.el));
    }
    memory();
  }

  // What is asked of the engine, in its words: rows from/to (0 on, `to` not included), keep_rows (a number), columns (names).
  function request() {
    const out = { sheet: s.name };
    const rows = {};
    if (st.rows === 'range') {
      const a = num(st.from), b = num(st.to);
      if (a != null) rows.from = Math.max(0, a - shift);
      if (b != null) rows.to = Math.max(0, b - shift + 1);
      const k = num(st.keep);
      if (k > 0 && (rows.from ?? 0) > 0) out.keep_rows = Math.min(k, rows.from);
    } else if (st.rows === 'every') rows.every = Math.max(1, num(st.every) || 1);
    else if (st.rows === 'where' && st.value.trim() !== '') rows.where = { col: cols[st.col].label, op: st.op, value: st.value.trim() };
    if (Object.keys(rows).length) out.rows = rows;
    if (st.cols === 'some') out.columns = [...st.chosen].sort((x, y) => x - y).map((i) => cols[i].label);
    if (!out.rows) out.all = true;   // no rows chosen: all of them, whichever columns
    return out;
  }
  // What the rows and columns chosen will take in memory: the engine's estimate for exactly this choice.
  let memoSeq = 0, memoTimer = 0;
  m.cleanup.push(() => { memoSeq++; clearTimeout(memoTimer); });
  function memory() {
    go.disabled = st.cols === 'some' && !st.chosen.size;
    go.title = go.disabled ? 'Choose at least one column.' : '';
    anyway.hidden = true;
    clearTimeout(memoTimer);
    memoTimer = setTimeout(async () => {
      const my = ++memoSeq;
      if (go.disabled || (st.rows === 'where' && st.value.trim() === '')) { clear(memo); return; }
      try {
        const e = await call('load_more', { ...request(), estimate: true });
        if (my !== memoSeq) return;
        clear(memo);
        const gb = e.estimate_gb;
        const bits = [e.rows != null ? `${e.exact ? '' : 'Up to '}${fmtInt(e.rows)} rows` : null, gb != null ? `about ${bytesText(gb * 1e9)} of memory` : null,
          e.free_gb != null ? `${bytesText(e.free_gb * 1e9)} free` : null, e.seconds != null ? `about ${secondsText(e.seconds)} to read` : null].filter(Boolean);
        memo.append(h('span', { text: bits.join(', ') + '.' }));
        if (e.fits === false) memo.append(h('div', { class: 'disk-warn', text: 'This is more than the free memory. Choose fewer rows or columns.' }));
      } catch { if (my === memoSeq) clear(memo); }
    }, 250);
  }

  const runLoad = async (force = false) => {
    err.textContent = '';
    if (st.rows === 'where' && st.value.trim() === '') { err.textContent = 'Type the value to look for.'; return; }
    go.disabled = anyway.disabled = true;
    anyway.hidden = true;
    const onError = (e) => { err.textContent = e.message; if (e.body?.large) anyway.hidden = false; };
    const r = await mutation('load_more', { ...request(), ...(force ? { force: true } : {}) }, { onError });
    go.disabled = anyway.disabled = false;
    if (r) m.close();
  };
  const go = h('button', { class: 'btn primary', onClick: () => runLoad(false) }, 'Load');
  const anyway = h('button', { class: 'btn', hidden: true, title: 'Load everything, whatever it takes', onClick: () => runLoad(true) }, 'Load it anyway');
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), anyway, go);
  draw();
}
