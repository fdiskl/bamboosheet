// The columns table: one row per column with its type, blanks, distinct values and figures. A view of the sheet, not a sheet:
// it writes no code. Rows come from the engine in blocks of 100 as they scroll into view (35,000 columns are no problem);
// what the engine is still working out (`ready: false`) is asked for again.
import { h, clear, icon, fmtInt, fmtStat, debounce } from './util.js';
import { ctx, call, runOp } from './ctx.js';
import { modal } from './dialogs.js';

const ROW_H = 28, BLOCK = 100, MAX_TICK = 5000;
const COLS = [
  ['name', 'Name'], ['type', 'Type'], ['blanks', 'Blanks', 1], ['distinct', 'Distinct', 1], ['mean', 'Mean', 1], ['std', 'Std', 1],
  ['min', 'Min', 1], ['median', 'Median', 1], ['max', 'Max', 1], ['spike', 'Spike', 1],
];
const SLOW = new Set(['distinct', 'median', 'spike']);
const TYPES = { number: 'Number', text: 'Text', date: 'Date', bool: 'Yes or no', category: 'Category' };
const SPIKE = 'How far the most extreme value lies from the median, counted in robust standard deviations (the interquartile range divided by 1.349). A large spike points to an outlier or a glitch.';

export const RULES = [['constant', 'Constant: every row the same'], ['nearly_constant', 'Nearly constant: one value in almost every row'],
  ['mostly_blank', 'Mostly blank: half of the rows or more are empty'], ['correlated', 'A copy of another column: the two rise and fall together']];

// actions: goTo(cols), chart(cols). Both select the columns in the sheet. rule: one of RULES, applied at once (from the search).
export function openColumnsTable({ goTo, chart, rule }) {
  const sheetName = ctx.sheetName;
  const sheet = ctx.state?.sheets.find((s) => s.name === sheetName);
  if (!sheet) return;
  const partial = ctx.grid?.disk && ctx.grid.disk.sheet === sheetName ? ctx.grid.loadedRows : null;
  const m = modal({ title: 'Columns', sub: sheetName, width: 1120, className: 'ctable', help: 'columns_table' });

  let sort = 'c', desc = false, search = '', kind = '';
  let total = sheet.columns.length, all = total, gen = 0;
  const cache = new Map(), loading = new Set(), timers = new Set();
  const ticked = new Set();
  let cur = 0, working = false, error = '';

  // ---- the controls above the table
  const find = h('input', { type: 'text', placeholder: 'Search the names', spellcheck: false, 'aria-label': 'Search the column names' });
  const kinds = [...new Set(sheet.columns.map((c) => c.kind))].sort();
  const kindSel = h('select', { 'aria-label': 'Show columns of one type' }, h('option', { value: '', text: 'All types' }), ...kinds.map((k) => h('option', { value: k, text: TYPES[k] || k })));
  const count = h('span', { class: 'ct-count', 'aria-live': 'polite' });
  const ruleSel = h('select', { 'aria-label': 'Select columns by rule', title: 'Ticks the columns that a rule finds, so that you can look at them and delete them' },
    h('option', { value: '', text: 'Select by rule\u2026' }), ...RULES.map(([k, t]) => h('option', { value: k, text: t })));
  const bar = h('div', { class: 'ct-bar' }, find, kindSel, ruleSel, h('span', { class: 'grow' }), count);

  // ---- the table: a header that stays, and rows made only for what is on screen
  const head = h('div', { class: 'ct-head ct-grid', role: 'row' });
  const allBox = h('input', { type: 'checkbox', 'aria-label': 'Tick every column in the list' });
  head.append(h('div', { class: 'ct-c ct-tick' }, allBox));
  const sorters = new Map();
  for (const [key, label, num] of COLS) {
    const b = h('button', { type: 'button', class: 'ct-sort' + (num ? ' num' : ''), 'data-key': key, title: key === 'spike' ? SPIKE : `Sort by ${label.toLowerCase()}`, onClick: () => sortBy(key) }, h('span', { text: label }), h('span', { class: 'ct-arrow' }));
    sorters.set(key, b);
    head.append(h('div', { class: 'ct-c' + (num ? ' num' : ''), role: 'columnheader' }, b));
  }
  const rowsBox = h('div', { class: 'ct-rows', role: 'rowgroup' });
  const scroller = h('div', { class: 'ct-scroll', tabindex: 0, role: 'table', 'aria-label': 'Columns of ' + sheetName, 'aria-rowcount': total }, h('div', { class: 'ct-inner' }, head, rowsBox));
  const hint = h('div', { class: 'ct-note' }, h('span', { text: 'Spike: ' + SPIKE.charAt(0).toLowerCase() + SPIKE.slice(1) }),
    partial ? h('span', { text: ` These are the figures of the ${fmtInt(partial)} loaded rows.` }) : null);

  // ---- what is done with ticked columns
  const status = h('span', { class: 'ct-status', 'aria-live': 'polite' });
  const btn = (label, fn, extra = {}) => h('button', { type: 'button', class: 'btn small' + (extra.danger ? ' danger' : ''), title: extra.title || null, disabled: !!extra.disabled, onClick: fn }, label);
  const acts = h('div', { class: 'ct-acts', hidden: true });
  const summaryBtn = h('button', { type: 'button', class: 'btn', onClick: () => makeSheet() }, 'Make a sheet of it');
  const why = h('ul', { class: 'ct-why', 'aria-label': 'Why these columns', hidden: true });
  m.body.append(bar, scroller, hint, why, acts);
  m.foot.append(status, h('span', { class: 'grow' }), summaryBtn, h('button', { class: 'btn primary', onClick: () => m.close() }, 'Close'));

  const closeThen = (fn) => { m.close(); return fn(); };
  const pickedList = () => [...ticked].sort((a, b) => a - b);
  const paintActs = () => {
    const n = ticked.size;
    acts.hidden = n === 0;
    clear(acts);
    summaryBtn.title = n ? `A new sheet with the figures of the ${fmtInt(n)} ticked columns` : (search || kind ? 'A new sheet with the figures of the columns in the list' : 'A new sheet with the figures of every column');
    if (!n) return;
    const all_ = n === all;
    acts.append(h('span', { class: 'ct-n', text: `${fmtInt(n)} ticked` }),
      btn(n === 1 ? 'Go to column' : 'Select in the sheet', () => closeThen(() => goTo(pickedList()))),
      btn('Chart', () => closeThen(() => chart(pickedList()))),
      btn('Keep only these', () => closeThen(() => runOp('keep_columns', { cols: pickedList() })), { title: 'df = df[[...]]', disabled: all_ }),
      btn(n === 1 ? 'Delete' : `Delete ${fmtInt(n)}`, () => closeThen(() => runOp('delete_columns', { cols: pickedList() })), { danger: true, disabled: all_, title: all_ ? 'A sheet needs at least one column' : null }),
      h('span', { class: 'grow' }),
      btn('Untick all', () => { ticked.clear(); paintActs(); paintRows(); syncAll(); }));
  };

  // The columns that match the search and the type, in the order of the sheet (for ticking them all, and for the summary).
  async function matching() {
    const out = [];
    for (let at = 0; at < total && at < MAX_TICK; at += 500) {
      const r = await call('columns_table', { sheet: sheetName, sort: 'c', search: search || undefined, kind: kind || undefined, offset: at, limit: 500 });
      for (const x of r.rows) out.push(x.c);
      if (r.rows.length < 500) break;
    }
    return out;
  }
  async function makeSheet() {
    summaryBtn.disabled = true;
    try {
      let cols = ticked.size ? pickedList() : null;
      if (!cols && (search || kind)) {
        if (total > MAX_TICK) { status.textContent = `Narrow the list to ${fmtInt(MAX_TICK)} columns or fewer first, or clear the search for a sheet of all of them.`; return; }
        cols = await matching();
      }
      m.close();
      await runOp('column_summary', cols && cols.length !== all ? { cols } : {});
    } catch (e) { status.textContent = e.message; } finally { summaryBtn.disabled = false; }
  }
  allBox.addEventListener('change', async () => {
    if (!allBox.checked) { ticked.clear(); paintActs(); paintRows(); return; }
    if (total > MAX_TICK) { allBox.checked = false; status.textContent = `${fmtInt(total)} columns are in the list. Search or choose a type to narrow it to ${fmtInt(MAX_TICK)} or fewer, then tick them all.`; return; }
    allBox.disabled = true;
    try { for (const c of await matching()) ticked.add(c); status.textContent = ''; } catch (e) { status.textContent = e.message; }
    allBox.disabled = false; paintActs(); paintRows(); syncAll();
  });
  function syncAll() {
    allBox.checked = ticked.size > 0 && ticked.size >= total;
    allBox.indeterminate = ticked.size > 0 && ticked.size < total;
  }

  // ---- getting the rows
  const reset = () => { gen++; cache.clear(); loading.clear(); for (const t of timers) clearTimeout(t); timers.clear(); error = ''; };
  function ask(b, quiet) {
    if (loading.has(b)) return;
    loading.add(b);
    const my = gen;
    call('columns_table', { sheet: sheetName, sort, desc, search: search || undefined, kind: kind || undefined, offset: b * BLOCK, limit: BLOCK }).then((r) => {
      if (my !== gen) return;
      loading.delete(b);
      cache.set(b, r);
      if (r.total !== total || r.all !== all) { total = r.total; all = r.all; size(); }
      if (!r.ready || !r.sorted) {
        const t = setTimeout(() => { timers.delete(t); if (my === gen) ask(b, true); }, 700);
        timers.add(t);
      }
      paintRows(); paintCount();
    }).catch((e) => { if (my !== gen) return; loading.delete(b); error = e.message; paintCount(); });
  }
  const size = () => { rowsBox.style.height = total * ROW_H + 'px'; scroller.setAttribute('aria-rowcount', total); };

  function rowAt(i) {
    const r = cache.get(Math.floor(i / BLOCK));
    return r ? { row: r.rows[i % BLOCK], ready: r.ready } : null;
  }
  function paintRows() {
    const top = scroller.scrollTop, view = scroller.clientHeight;
    const first = Math.max(0, Math.floor(top / ROW_H) - 4), last = Math.min(total - 1, Math.ceil((top + view) / ROW_H) + 4);
    working = false;
    clear(rowsBox);
    for (let b = Math.floor(first / BLOCK); b <= Math.floor(Math.max(first, last) / BLOCK); b++) if (!cache.has(b)) ask(b);
    for (let i = first; i <= last; i++) {
      const got = rowAt(i);
      const x = got?.row;
      if (got && (!got.ready || !cache.get(Math.floor(i / BLOCK)).sorted)) working = true;
      const r = h('div', { class: 'ct-row ct-grid' + (i === cur ? ' cur' : '') + (x && ticked.has(x.c) ? ' on' : '') + (x ? '' : ' wait'), role: 'row', 'aria-rowindex': i + 2, style: { top: i * ROW_H + 'px' } });
      if (!x) { r.append(h('div', { class: 'ct-c ct-tick' }), h('div', { class: 'ct-c name' }, h('span', { class: 'ct-wait' })), ...COLS.slice(1).map(() => h('div', { class: 'ct-c' }))); rowsBox.append(r); continue; }
      const cb = h('input', { type: 'checkbox', checked: ticked.has(x.c), 'aria-label': 'Tick ' + x.name, tabindex: -1 });
      cb.addEventListener('click', (e) => e.stopPropagation());
      cb.addEventListener('change', () => tick(x.c, cb.checked));
      r.append(h('div', { class: 'ct-c ct-tick' }, cb));
      for (const [key, , num] of COLS) {
        let v = x[key], text, cls = 'ct-c' + (num ? ' num' : '') + (key === 'name' ? ' name' : '');
        if (key === 'name') text = v;
        else if (key === 'type') text = (TYPES[v] || v) + (x.infinite ? `, ${fmtInt(x.infinite)} infinite` : '');
        else if (v == null) { text = !got.ready && SLOW.has(key) && x.type === 'number' ? '…' : '–'; cls += ' nul'; }
        else if (typeof v === 'number') { text = fmtStat(v); if (key === 'blanks' && v === 0) cls += ' nul'; }
        else text = String(v);
        r.append(h('div', { class: cls, title: key === 'name' ? `${v}\nColumn ${x.c + 1}` : text, text }));
      }
      r.addEventListener('click', () => { cur = i; tick(x.c, !ticked.has(x.c)); });
      r.addEventListener('dblclick', () => { ticked.clear(); ticked.add(x.c); closeThen(() => goTo([x.c])); });
      rowsBox.append(r);
    }
  }
  function tick(c, on) {
    if (on) ticked.add(c); else ticked.delete(c);
    paintActs(); paintRows(); syncAll();
  }
  function paintCount() {
    count.textContent = error || (total === all ? `${fmtInt(total)} columns` : `${fmtInt(total)} of ${fmtInt(all)} columns`) + (working ? ', still working out some figures' : '');
    count.classList.toggle('bad', !!error);
  }
  function paintSort() {
    for (const [key, b] of sorters) {
      const on = key === sort;
      b.parentElement.setAttribute('aria-sort', on ? (desc ? 'descending' : 'ascending') : 'none');
      clear(b.lastChild);
      if (on) b.lastChild.append(icon(desc ? 'chevron' : 'prev', 10));
    }
  }
  function sortBy(key) {
    // A third click returns to the order of the sheet. The first click on spike or blanks shows the largest first: that is what one looks for.
    if (sort === key) { if (desc) { sort = 'c'; desc = false; } else desc = true; } else { sort = key; desc = key === 'spike' || key === 'blanks'; }
    requery();
  }
  function requery() {
    reset(); cur = 0; scroller.scrollTop = 0; paintSort(); size(); paintRows(); paintCount();
  }

  const onFind = debounce(() => { search = find.value.trim(); requery(); }, 200);
  find.addEventListener('input', onFind);
  kindSel.addEventListener('change', () => { kind = kindSel.value; requery(); });
  scroller.addEventListener('scroll', () => paintRows(), { passive: true });
  find.addEventListener('keydown', (e) => { if (e.key === 'ArrowDown') { e.preventDefault(); scroller.focus(); } });

  // Keyboard: arrows move along the rows, Space ticks, Enter goes to the column.
  scroller.addEventListener('keydown', (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1, PageDown: Math.max(1, Math.floor(scroller.clientHeight / ROW_H) - 2), PageUp: -Math.max(1, Math.floor(scroller.clientHeight / ROW_H) - 2) }[e.key];
    if (step || e.key === 'Home' || e.key === 'End') {
      e.preventDefault();
      cur = e.key === 'Home' ? 0 : e.key === 'End' ? total - 1 : Math.max(0, Math.min(total - 1, cur + step));
      const y = cur * ROW_H;
      if (y < scroller.scrollTop) scroller.scrollTop = y;
      else if (y + ROW_H + ROW_H > scroller.scrollTop + scroller.clientHeight) scroller.scrollTop = y + ROW_H * 2 - scroller.clientHeight;
      paintRows();
    } else if (e.key === ' ') {
      e.preventDefault();
      const x = rowAt(cur)?.row; if (x) tick(x.c, !ticked.has(x.c));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const x = rowAt(cur)?.row; if (x) { const cols = ticked.size ? pickedList() : [x.c]; closeThen(() => goTo(cols)); }
    }
  });

  // A rule ticks the columns it finds and says why each one is there.
  async function applyRule(rule) {
    if (!rule) return;
    status.textContent = 'Looking\u2026'; clear(why); why.hidden = true;
    try {
      const r = await call('columns_rule', { sheet: sheetName, rule });
      ticked.clear(); for (const c of r.cols) ticked.add(c.c);
      for (const c of r.cols.slice(0, 40)) why.append(h('li', {}, h('b', { text: c.name }), c.why ? ': ' + c.why : ''));
      if (r.cols.length > 40) why.append(h('li', { text: `and ${fmtInt(r.cols.length - 40)} more` }));
      why.hidden = !r.cols.length;
      status.textContent = (r.cols.length ? `${fmtInt(r.cols.length)} column${r.cols.length === 1 ? '' : 's'} found and ticked.` : 'No column matches this rule.') + (r.note ? ' ' + r.note : '');
      paintActs(); paintRows(); syncAll();
    } catch (e) { status.textContent = e.message; }
  }
  ruleSel.addEventListener('change', () => applyRule(ruleSel.value));

  size(); paintSort(); paintActs(); paintCount();
  paintRows();
  if (rule) { ruleSel.value = rule; applyRule(rule); }
  find.focus();
  const prev = m.onClose;
  m.onClose = () => { gen++; onFind.cancel(); for (const t of timers) clearTimeout(t); prev?.(); };
}
