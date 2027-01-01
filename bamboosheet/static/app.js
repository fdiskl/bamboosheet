// Wires the pieces together: toolbar, grid, formula bar, tabs, status bar, code panel.
import { h, add, clear, icon, fmtInt, fmtStat, debounce, isTyping, download, sortWords, filterText, fmtExact, fmtStatus, modKey, isMac } from './util.js';
import { call, mutate, onBusy, whenIdle } from './api.js';
import { ctx, on, applyState, setSheet, sheetInfo, runOp, mutation, uploadFile, refresh, fillColumns } from './ctx.js';
import * as toast from './toast.js';
import { Grid } from './grid.js';
import { FormulaBar } from './formula.js';
import { Notebook } from './notebook.js';
import { openColumnsTable } from './columns-table.js';
import { initSuggestions, openSuggestions, openSimilarValues, suggestionCount } from './suggest.js';
import { openOpDialog, openFileDialog, saveDialog, confirmDialog, modal, hasDialog, openOverview, pasteDialog, largeDialog } from './dialogs.js';
import { openHighlightDialog } from './highlight.js';
import { openChartDialog } from './chart-dialog.js';
import { openImportDialog } from './import-dialog.js';
import { openFormatDialog, setNumberFormat, QUICK } from './formats.js';
import { buildList, hint } from './shortcuts.js';
import { initBig, syncBig, fetchRows, guardRows, diskOnly, figureNote } from './big.js';
import './tips.js';
import { initSearch } from './search.js';
import { tipsOn, setTipsOn } from './helptip.js';
import { ValueBar } from './values.js';
import { goToColumn, popup as listPopup } from './picker.js';
import { showMenu, closeMenu, openPopover, closePopover } from './menus.js';
import { menuItems, byId as commandById, whyNot } from './commands.js';
import { defineAppCommands } from './commands-def.js';
import { openPalette } from './palette.js';
import { openNewFile, canNewFile } from './newfile.js';
import { openExcelDialog } from './excel-dialog.js';

const $ = (id) => document.getElementById(id);
const hasSheets = () => !!ctx.state && ctx.state.sheets.length > 0;
const info = () => sheetInfo();

// ---- grid and formula bar -----------------------------------------------------------------

const grid = new Grid($('grid'), {
  fetchRows: (sheet, start, count, c0, c1) => fetchRows(sheet, start, count, c0, c1),
  diskOnly: () => diskOnly(),
  fetchProfiles: (sheet, cols) => call('profile', { sheet, cols }),
  fetchCell: (sheet, row, col) => call('cell', { sheet, row, col }).then((x) => x.text),
  editFailed: (why) => toast.error(`The cell cannot be edited: ${why} Nothing was changed.`),
  fetchUnique: (sheet, col) => call('unique', { sheet, col, limit: 1000 }),
  moveColumn: (c, to) => runOp('move_column', { col: c, to }).then((st) => st && grid.setSel(0, to, Math.max(0, info().rows - 1), to, 'col')),
  saveView: (sheet, view) => call('view_set', { sheet, view }, true).catch(() => {}),
  selectionChange: (range, ranges) => onSelection(range, ranges),
  dataLoaded: () => { syncBar(); headerHint(); syncRowNums(); },
  editStart: (i) => bar.editStart(i),
  editChange: (t) => bar.editChange(t),
  editEnd: () => { bar.editEnd(); syncBar(); },
  commit: (r, c, text) => commitCell(r, c, text),
  clearSel: (range) => clearRange(range),
  fillDown: (range) => fillDown(range),
  fillTo: (range, target) => fillTo(range, target),
  filterCol: (c) => openOpDialog('filter', { col: c }),
  find: () => openFind(),
  fillByExample: (c, pending) => fillByExample(c, pending),
  multiRange: (what) => needOne(what),
  copyRemote: (range) => copyRemote(range),
  paste: (rows, range) => pasteBlock(rows, range),
  menu: (m) => contextMenu(m),
  popover: (c, el) => openPopover(grid, c, el),
  rename: (c, name) => runOp('rename_column', { col: c, name }),
  addColumn: () => openOpDialog('add_column'),
  addRow: () => addRow(),
});
ctx.grid = grid;
const diskBar = h('div', { class: 'bar', id: 'diskbar', hidden: true });
$('bars').prepend(diskBar);
initBig(grid, diskBar);
if (new URLSearchParams(location.search).has('debug')) { // debugging and browser tests
  window.__grid = grid;
  window.__edit = (id) => openOpDialog(ctx.state.steps.find((x) => x.id === id).op, { step: ctx.state.steps.find((x) => x.id === id) });
}
ctx.openFilter = (c) => openOpDialog('filter', { col: c });
const bar = new FormulaBar($('fbar'), grid);
const values = new ValueBar($('vbar'), { grid, bar });
const goStep = (id) => { if ($('app').classList.contains('panel-hidden')) togglePanel(); notebook.showStep(id); };
values.onStep = goStep;
const dollar = h('button', { type: 'button', class: 'fdollar', 'data-help': 'dollar', 'aria-label': 'Named cells', title: 'Named cells: a number with a name to use in formulas', 'aria-pressed': 'false', onClick: () => { values.open(); } }, '$');
$('fbar').append(dollar);
// Go to a column by typing part of its name, or to a row by its number: Ctrl+G, or a click on the name box
function goToColumnDialog() {
  if (!info() || !info().columns.length) return;
  goToColumn(grid, (c) => { const r = grid.sel.ar; grid.setSel(r, c, r, c, true); grid.focus(); },
    (r, c) => { const col = c ?? grid.sel.ac; grid.setSel(r, col, r, col, true); grid.focus(); });
}
bar.name.style.cursor = 'pointer';
bar.name.dataset.help = 'name_box';
$('shape').dataset.help = 'shape';
bar.name.title = 'Selection. Click to go to a column by name or a row by number (Ctrl+G)';
bar.name.addEventListener('click', goToColumnDialog);
// The columns table: its buttons select the columns in the sheet, then go on from there.
function selectColumns(cols) {
  const last = Math.max(0, grid.rows - 1);
  cols.forEach((c, i) => grid.setSel(0, c, last, c, i === cols.length - 1 ? 'col' : false, i ? 'add' : 'reset'));
  grid.focus();
}
// Values of a text column that are the same thing written differently: the column the cursor is in.
function mergeSimilar(c = grid.sel.ac) {
  const col = info()?.columns[c];
  if (!col) return;
  if (!['text', 'category'].includes(col.kind)) { toast.info('Click a cell of a text column first, then choose Unify similar spellings.', 6000); return; }
  openSimilarValues(c);
}
function showColumns(o = {}) {
  if (!info() || !info().columns.length) return;
  openColumnsTable({
    rule: o.rule,
    goTo: (cols) => { if (cols.length === 1) { const r = grid.sel.ar; grid.setSel(r, cols[0], r, cols[0], true); grid.focus(); } else selectColumns(cols); },
    chart: (cols) => { selectColumns(cols); atEndFirst('Chart', () => openChartDialog()); },
  });
}
$('shape').addEventListener('click', () => showColumns());
const notebook = new Notebook($('panel'));
notebook.editChart = (c) => openChartDialog({ chart: c });
notebook.canEdit = (s) => hasDialog(s.op) || (s.op === 'open' && !!s.params?.path);
notebook.editStep = (s) => (s.op === 'open' ? openImportDialog({ step: s }) : openOpDialog(s.op, { step: s }));

// After an op the grid has the focus and the cursor is where the person will want to type next.
function focusGrid() {
  if (grid.isEditing() || isTyping(document.activeElement) || document.querySelector('.backdrop')) return;
  grid.focus();
}
ctx.afterOp = (body, before, st) => {
  const s = info();
  if (!s || grid.isEditing()) return;
  if (s.name !== before.sheet || !before.labels) { focusGrid(); return; } // another sheet came up: its first cell is selected
  const p = body.params || {};
  if (body.op === 'insert_rows') grid.select(Math.min(Math.max(0, p.at ?? 0), Math.max(0, s.rows - 1)), 0);
  else if (body.op !== 'rename_column') {
    // The first column that was not there before is where typing goes next, never the cell that was selected.
    const had = new Set(before.labels);
    const i = s.columns.findIndex((c) => !had.has(c.label));
    if (i >= 0) { grid.pendingReveal = { r: 0, c: i }; grid.select(0, i); }
  }
  focusGrid();
};

function syncBar() {
  if (!info() || grid.isEditing()) return;
  bar.unbind();
  const { ar, ac } = grid.sel;
  bar.setValue(grid.editText(ar, ac));
  const f = info().columns[ac]?.formula;
  const was = info().columns[ac]?.was_formula;
  if (f) bar.setNote('Formula for the whole column. Press F2 to edit it.');
  else if (was) { // the rows were sorted or filtered after the formula ran: the values stay, the formula is only remembered
    bar.setNote('Calculated before the rows changed: ' + was, { label: 'Calculate again here', run: () => runOp('set_column', { col: ac, formula: was.trim().startsWith('=') ? was.trim() : '=' + was.trim() }).then((st) => st && grid.focus()) });
    bar.input.classList.add('dim');
  }
  else if (!f) {
    const cf = info().columns[ac]?.code_from;
    if (cf) { // the values come from hand-written code: say which step, dimmed, with a way there
      const k = ctx.state.steps.findIndex((x) => x.id === cf.id);
      const first = String(cf.code || '').split('\n').find((l) => l.trim()) || '';
      bar.setNote(`From step ${k + 1}: ${first.trim().slice(0, 90)}`, { label: 'Show the step', run: () => goStep(cf.id) });
      bar.input.classList.add('dim');
    }
  }
  if (!was && !info().columns[ac]?.code_from) bar.input.classList.remove('dim');
  // A text that arrived cut: the bar shows the cut text read-only until the whole of it is in.
  const cut = !f && grid.isCut(ar, ac) && !grid.full.has(ar + ':' + ac);
  bar.setLoading(cut);
  if (cut) {
    const sheet = info().name;
    grid.fullText(ar, ac).then(() => {
      const s = grid.sel;
      if (info()?.name === sheet && s.ar === ar && s.ac === ac) syncBar();
    }).catch((e) => {
      const s = grid.sel;
      if (info()?.name === sheet && s.ar === ar && s.ac === ac && !grid.isEditing()) bar.setNote(`The whole text could not be loaded: ${e.message} It stays read-only.`);
    });
  }
}

// A read-only look at a long text, a list or a dictionary in full, with Copy.
function showFullValue(r, c) {
  const col = info().columns[c];
  const m = modal({ title: 'Full value', sub: `${col.label}, row ${grid.rowDetail(r)}`, width: 640 });
  const pre = h('pre', { class: 'fullvalue', tabindex: 0, 'aria-label': 'Full value' }, 'Loading\u2026');
  const copy = h('button', { class: 'btn primary', disabled: true, onClick: async () => {
    try { await navigator.clipboard.writeText(pre.textContent); toast.info('Copied'); } catch { toast.error('The browser blocked clipboard access.'); }
  } }, 'Copy');
  add(m.body, [pre]);
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Close'), copy);
  (grid.isCut(r, c) ? grid.fullText(r, c) : Promise.resolve(grid.rawValue(r, c))).then((t) => { pre.textContent = t; copy.disabled = false; },
    (e) => { pre.textContent = e.message; });
}

const rowLabel = (r) => grid.rowDetail(r);
// The row that holds the positions: the engine keeps the mark with the sheet.
async function markXRow(r) {
  try {
    await mutate('set_x_row', { sheet: ctx.sheetName, row: r });
    await refresh();
    toast.info(r == null ? 'No row is the x axis now.' : `Row ${grid.rowDetail(r)} is the x axis. Charts of rows use it.`);
  } catch (e) { toast.error(e.message); }
}
// Rows that are measurements across many columns: this many number columns make a row worth drawing across.
const wideSheet = () => !!grid.info && grid.info.columns.filter((c) => c.kind === 'number').length > 20;

let bootedInline = false;
const statsLater = debounce(() => updateStats(), 0);
let statsSeq = 0;

// Actions that need one block of cells say so instead of doing something surprising.
function needOne(what) {
  toast.info(`${what} works on one block of cells at a time. Click one cell, or drag over a block, and try again.`, 6000);
}
const several = () => grid.selRanges().length > 1;

function onSelection(range, ranges) {
  ranges = ranges || [range];
  if (ex && grid.sel.ac !== ex.col) cancelExample();
  const cols = grid.selCols();
  ctx.selection = { ...range, ranges, cols };
  const s = info();
  if (!s || !s.columns.length) { bar.setLabel(''); return; }
  const { r0, r1, c0, c1 } = range;
  const nr = r1 - r0 + 1, nc = c1 - c0 + 1;
  let label;
  if (ranges.length > 1) {
    if (ranges.every((x) => x.r0 === 0 && x.r1 >= s.rows - 1)) label = `${fmtInt(cols.length)} columns`;
    else if (ranges.every((x) => x.c0 === 0 && x.c1 >= s.columns.length - 1)) label = `${fmtInt(ranges.reduce((n, x) => n + x.r1 - x.r0 + 1, 0))} rows`;
    else label = `${ranges.length} areas`;
  }
  else if (nr === s.rows && nc === s.columns.length) label = 'All';
  else if (nr === s.rows && nc === 1) label = `${s.columns[c0].label}, ${fmtInt(s.rows)} rows`;
  else if (nr === s.rows) label = `${fmtInt(nc)} columns`;
  else if (nc === s.columns.length && nc > 1 && nr === 1) label = `Row ${rowLabel(r0)}`;
  else if (nc === s.columns.length && nc > 1) label = `${fmtInt(nr)} rows`;
  else if (nr === 1 && nc === 1) label = `${s.columns[c0].label}, row ${rowLabel(r0)}`;
  else if (nc === 1) label = `${s.columns[c0].label}, ${fmtInt(nr)} rows`;
  else label = `${fmtInt(nr)} rows, ${fmtInt(nc)} columns`;
  bar.setLabel(label);
  syncBar();
  statsLater();
}

// A figure of the bottom bar kept as a single cell above the table (a live formula when it is a whole column).
function keepStat(k, fn, v, anchor) {
  const s = info(), sel = ctx.selection;
  const whole = s && sel && sel.ranges.length === 1 && sel.c0 === sel.c1 && sel.r0 === 0 && sel.r1 >= s.rows - 1;
  const oneColumn = s && sel && sel.ranges.length === 1 && sel.c0 === sel.c1;
  const METHOD = { Sum: 'sum', Average: 'mean', Min: 'min', Max: 'max', Count: 'count' };
  const keepPart = async () => { // a fixed calculation on exact rows: plain pandas, no marker, shown as a code cell
    const label = s.columns[sel.c0].label, a = grid.indexLabel(sel.r0), b = grid.indexLabel(sel.r1);
    const run = grid.hasWholeIndex() && Number(b) - Number(a) === sel.r1 - sel.r0 && Number(a) <= Number(b);
    const take = run ? `.loc[${a}:${b}, ${JSON.stringify(label)}]` : `.iloc[${sel.r0}:${sel.r1 + 1}, ${sel.c0}]`;
    const base = `${METHOD[k]}_${label}`.toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '') || 'value';
    const taken = new Set((ctx.state?.values || []).map((x) => x.name));
    let name = base + '_rows', i = 2; while (taken.has(name)) name = `${base}_rows_${i++}`;
    if (/^\d/.test(name)) name = '_' + name;
    const st = await mutation('code', { code: `${name} = ${s.name}${take}.${METHOD[k]}()` });
    if (st) grid.focus();
  };
  showMenu([
    { label: 'Keep as a cell', sub: whole ? 'a live formula, kept above the table' : 'keeps the code, not a live formula', plain: true, disabled: !fn || !(whole || oneColumn), action: async () => {
      if (!whole) { keepPart(); return; }
      const label = s.columns[sel.c0].label;
      const col = /^[A-Za-z_][A-Za-z0-9_]*$/.test(label) ? label : '[' + label + ']';
      const formula = `=${fn}(${col})`;
      const { nameFor } = await import('./values.js');
      const st = await runOp('set_value', { name: nameFor(formula, new Set((ctx.state?.values || []).map((x) => x.name))), formula });
      if (st) grid.focus();
    } },
    { label: 'Copy', sub: 'the number in full', plain: true, action: () => { navigator.clipboard?.writeText(typeof v === 'number' ? fmtExact(v, 15) : String(v)); toast.info(`${k} copied`); } },
  ], { anchor });
}

// Totals over every selected range.
async function updateStats() {
  const el = $('stats');
  const s = info();
  const sel = ctx.selection;
  if (!s || !sel || (sel.ranges.length === 1 && sel.r0 === sel.r1 && sel.c0 === sel.c1)) { clear(el); return; }
  const my = ++statsSeq;
  try {
    // One call for all ranges: cells that lie in several ranges count once, and the numbers are exact.
    // Rows that are only on disk are not part of the figures: they are of the loaded rows.
    const last = s.rows - 1;
    const ranges = sel.ranges.filter((x) => x.r0 <= last).map((x) => ({ row0: x.r0, row1: Math.min(x.r1, last), col0: x.c0, col1: x.c1 }));
    if (!ranges.length) { clear(el); return; }
    // Fast local path: compute stats directly from loaded grid cells for selections <= 20,000 cells.
    let r = null;
    if (ranges.length === 1) {
      const rg = ranges[0];
      const totalCells = (rg.row1 - rg.row0 + 1) * (rg.col1 - rg.col0 + 1);
      if (totalCells <= 20000) {
        let count = 0, blank = 0, nnum = 0, sum = 0, mn = Infinity, mx = -Infinity, ok = true;
        for (let cc = rg.col0; cc <= rg.col1 && ok; cc++) {
          for (let rr = rg.row0; rr <= rg.row1; rr++) {
            const v = grid.getCell(rr, cc);
            if (v === undefined) { ok = false; break; }
            if (v === null) blank++;
            else {
              count++;
              if (typeof v === 'number' && Number.isFinite(v)) {
                sum += v; if (v < mn) mn = v; if (v > mx) mx = v; nnum++;
              } else if (typeof v === 'boolean') {
                const n = v ? 1 : 0;
                sum += n; if (n < mn) mn = n; if (n > mx) mx = n; nnum++;
              }
            }
          }
        }
        if (ok) r = { count, blank, ...(nnum > 0 ? { sum, mean: sum / nnum, min: mn, max: mx } : {}) };
      }
    }
    if (!r) {
      r = await call('stats', { sheet: s.name, ranges });
      if (my !== statsSeq) return;
    }
    const { sum, min, max, mean, count, blank } = r;
    clear(el);
    // A few useful decimals on screen; the exact number is in the tooltip.
    const FNS = { Sum: 'SUM', Average: 'AVERAGE', Min: 'MIN', Max: 'MAX', Count: 'COUNT' };
    const item = (k, v) => v == null ? null : h('button', { type: 'button', class: 'stat' + (k === 'Min' || k === 'Max' ? ' stat-extra' : ''), 'data-help': 'stats', 'aria-label': `${k} ${typeof v === 'number' ? fmtStatus(v, k === 'Average') : v}. Keep as a cell or copy`, title: typeof v === 'number' ? `${k}: ${fmtExact(v, k === 'Average' ? 9 : 12)}. Click to keep it as a cell` : null,
      onClick: (e) => keepStat(k, FNS[k], v, e.currentTarget) },
      h('span', { class: 'sk', text: k }), h('span', { class: 'sv', text: typeof v === 'number' ? fmtStatus(v, k === 'Average') : String(v) }));
    add(el, [item('Sum', sum), item('Average', mean), item('Min', min), item('Max', max), item('Count', count), blank ? item('Blank', blank) : null]);
    const note = figureNote();
    if (note) el.append(h('span', { class: 'stat-note', text: `(${note})` }));
  } catch { if (my === statsSeq) clear(el); }
}

// ---- editing actions ----------------------------------------------------------------------

function commitCell(r, c, text) {
  if (guardRows(r)) return Promise.resolve(null);
  if (text.trimStart().startsWith('=')) return runOp('set_column', { col: c, formula: text.trim() });
  return runOp('set_cells', { row: r, col: c, values: [[text === '' ? null : text]] });
}

async function clearRange(ranges) {
  if (guardRows(Math.max(...[].concat(ranges).map((x) => x.r1)))) return null;
  for (const { r0, r1, c0, c1 } of [].concat(ranges)) {
    const row = new Array(c1 - c0 + 1).fill(null);
    const values = [];
    for (let r = r0; r <= r1; r++) values.push(row);
    if (!(await runOp('set_cells', { row: r0, col: c0, values }))) return null;
  }
  return true;
}

function fillTo(range, target) {
  if (guardRows(target)) return Promise.resolve(null);
  return runOp('fill', { src0: range.r0, src1: range.r1, row1: target, col0: range.c0, col1: range.c1 }).then((st) => { if (st) grid.select(range.r0, range.c0, target, range.c1); });
}

async function fillDown(ranges) {
  if (guardRows(Math.max(...[].concat(ranges).map((x) => x.r1)))) return null;
  for (const { r0, r1, c0, c1 } of [].concat(ranges)) {
    if (r0 === r1 && r0 === 0) continue;
    const p = r0 === r1 ? { row0: r0 - 1, row1: r0, col0: c0, col1: c1 } : { row0: r0, row1: r1, col0: c0, col1: c1 };
    if (!(await runOp('fill_down', p))) return null;
  }
  return true;
}

async function addRow() {
  const s = info(); if (!s) return;
  if (grid.disk && grid.rows > s.rows) { diskOnly(); return; }
  const n = s.rows;
  const st = await runOp('insert_rows', { at: n, count: 1 });
  if (st) { grid.select(n, 0); grid.focus(); }
}

async function copyRemote({ r0, r1, c0, c1 }) {
  if (several()) { needOne('Copy'); return false; }
  try {
    const r = await call('copy', { sheet: ctx.sheetName, row0: r0, row1: r1, col0: c0, col1: c1 });
    await navigator.clipboard.writeText(r.text);
    toast.info(`Copied ${fmtInt((r1 - r0 + 1) * (c1 - c0 + 1))} cells`);
    return true;
  } catch (e) { toast.error(e.message?.includes('Clipboard') || e.name === 'NotAllowedError' ? 'The browser blocked clipboard access.' : e.message); return false; }
}

async function pasteBlock(rows, range) {
  const s = info(); if (!s || !rows.length) return;
  let { r0, c0, r1, c1 } = range;
  if (guardRows(Math.max(r1, r0 + rows.length - 1))) return;
  const toVal = (x) => (x === '' ? null : x);
  let block, dropped = 0;
  if (rows.length === 1 && rows[0].length === 1 && (r1 > r0 || c1 > c0)) {
    block = []; for (let r = r0; r <= r1; r++) block.push(new Array(c1 - c0 + 1).fill(toVal(rows[0][0])));
  } else {
    const w = Math.max(...rows.map((r) => r.length));
    const avail = s.columns.length - c0;
    const use = Math.min(w, avail);
    block = rows.map((r) => { const o = []; for (let i = 0; i < use; i++) o.push(i < r.length ? toVal(r[i]) : null); return o; });
    dropped = w - use;
  }
  const need = r0 + block.length - s.rows;
  if (need > 0) { const st = await runOp('insert_rows', { at: s.rows, count: need }); if (!st) return; }
  const st = await runOp('set_cells', { row: r0, col: c0, values: block });
  if (!st) return;
  grid.select(r0, c0, r0 + block.length - 1, c0 + block[0].length - 1);
  // after the changes, on its own line: their messages must not take its place
  if (dropped) toast.warn(`${dropped} column${dropped === 1 ? '' : 's'} did not fit and ${dropped === 1 ? 'was' : 'were'} left out.`, 10000);
}

// ---- menus --------------------------------------------------------------------------------

function contextMenu(m) {
  const s = info(); if (!s) return;
  const args = { ...argsNow(), row: m.row, col: m.col };
  showCmdMenu(m.kind === 'col' ? 'col' : m.kind === 'row' ? 'row' : 'cell', args, { x: m.x, y: m.y, onClose: () => grid.focus() });
}

async function exportScript(format, mode) {
  try {
    const r = await call('script', { format });
    if (mode === 'copy') { await navigator.clipboard.writeText(r.text); toast.info('Script copied'); }
    else download(r.filename || (format === 'ipynb' ? 'analysis.ipynb' : 'analysis.py'), r.text, format === 'ipynb' ? 'application/json' : 'text/x-python');
  } catch (e) { toast.error(e.message); }
}

let openingEditor = false;
async function openInEditor() {
  if (openingEditor) return;
  openingEditor = true;
  editorBtn.disabled = true;
  try {
    const r = await mutation('open_editor', {});
    if (!r) return;
    const saved = `${r.kept ? `${r.kept} has changes of your own, so it was not changed. ` : ''}Saved ${r.path}` + (r.data?.length ? ` and ${r.data.length} data file${r.data.length === 1 ? '' : 's'}` : '');
    if (r.problem) toast.error(`${'data' in r ? saved : `The script is ${r.path}`}. ${r.problem}`);
    else toast.info(`${'data' in r ? `${saved} and opened it` : `Opened ${r.path}`} in ${r.editor}. Saved changes sync here automatically when safe.`, 8000);
    watchEditor(true);
    checkEditor();
  } finally { openingEditor = false; editorBtn.disabled = !hasSheets(); }
}

// The script is checked while visible; safe changes load automatically, conflicts stay for review.
const editorBar = $('editorbar');
let editorTimer = null, editorSkipped = null, editorAutoFailed = null, editorAsking = false, editorLoading = false;
function watchEditor(on) {
  clearInterval(editorTimer);
  editorTimer = on ? setInterval(checkEditor, 500) : null;
}
async function checkEditor(manual = false) {
  if (editorAsking || editorLoading || document.hidden) return;
  editorAsking = true;
  if (manual) syncEditorBtn.disabled = true;
  try {
    const r = await call('editor_check');
    if (editorLoading) return;
    if (manual) editorSkipped = null;
    if (!r.name) watchEditor(false); else if (!editorTimer) watchEditor(true);
    syncEditorBtn.hidden = !r.name;
    if (r.changed && !r.newer && (manual || (r.version !== editorSkipped && r.version !== editorAutoFailed))) {
      const st = await loadEditorChanges(r);
      if (!st) { editorAutoFailed = r.version; renderEditorBar(r); }
      return;
    }
    renderEditorBar(r);
    if (manual && !r.changed) toast.info(`No saved changes found in ${r.name}. Save the file in your code editor first.`);
  } catch (e) {
    if (manual) toast.error(e.message);
  } finally { editorAsking = false; if (manual) syncEditorBtn.disabled = false; }
}
async function loadEditorChanges(r) {
  if (editorLoading) return null;
  editorLoading = true;
  syncEditorBtn.disabled = true;
  renderEditorLoading(r);
  let loaded = false;
  try {
    const st = await mutation('editor_reload', {});
    if (st) {
      loaded = true;
      editorSkipped = editorAutoFailed = null;
      renderEditorBar({ changed: false });
      if (!st.notice) toast.info(`Loaded the changes from ${r.name}`);
    }
    return st;
  } finally {
    editorLoading = false;
    syncEditorBtn.disabled = false;
    if (!loaded) renderEditorBar(r);
  }
}
function renderEditorLoading(r) {
  editorBar.dataset.key = 'loading:' + r.version;
  clear(editorBar);
  editorBar.hidden = false;
  editorBar.classList.add('loading');
  editorBar.append(h('span', { class: 'spin' }),
    h('span', { class: 'stale-text', text: `Loading changes from ${r.name}…` }));
}
function renderEditorBar(r) {
  editorBar.classList.remove('loading');
  const key = r.changed && r.version !== editorSkipped ? r.version + r.newer : '';
  if (editorBar.dataset.key === key) return;  // the buttons keep the focus
  editorBar.dataset.key = key;
  clear(editorBar);
  editorBar.hidden = !key;
  if (!key) return;
  editorBar.append(h('span', { class: 'stale-text', text: `${r.name} was changed in the code editor.` + (r.newer ? ' Loading it replaces the changes you made here since. Undo brings them back.' : '') }),
    h('button', { class: 'btn small', type: 'button', onClick: async (e) => {
      const b = e.currentTarget;
      b.disabled = true;
      await loadEditorChanges(r);
      b.disabled = false;
    } }, icon('refresh', 12), ' Load changes'),
    h('button', { class: 'link', type: 'button', onClick: () => { editorSkipped = r.version; renderEditorBar({ changed: false }); grid.focus(); } }, 'Not now'));
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && !bootedInline) checkEditor(); });
window.addEventListener('focus', () => { if (!bootedInline) checkEditor(); });
if (!window.__BOOT) checkEditor();  // the page may be loaded again while a script is open

// ---- toolbar ------------------------------------------------------------------------------

const tb = {};
function tbButton(key, label, iconName, onClick, extra = {}) {
  const plain = (extra.title || label).replace(/\s*\([^()]*\)$/, '');
  const b = h('button', { class: 'tb' + (extra.menu ? ' menu-btn' : '') + (extra.split ? ' split' : '') + (extra.optLabel ? ' opt-label' : ''), type: 'button', title: extra.sc ? `${plain} (${hint(extra.sc)})` : extra.title || label, 'data-sc': extra.sc || null, 'data-tip-name': extra.tipName || null, 'data-help': extra.help || null, 'aria-label': label, 'aria-haspopup': extra.menu ? 'menu' : null,
    onClick: (e) => onClick(e, b) }, iconName ? icon(iconName, 14) : null, h('span', { class: 'tl', text: label }), extra.menu && !extra.bare ? icon('chevron', 10) : null);
  tb[key] = b;
  return b;
}
const sep = () => h('span', { class: 'tsep', role: 'separator' });

function menuOf(items) { return (e, b) => showMenu(items(), { anchor: b }); }
// A menu made from the commands, wherever it opens: the ones that are not common wait behind "More…", which opens the same menu with them.
function showCmdMenu(menu, args, where) {
  const open = (more) => showMenu(menuItems(menu, args, { more, reopen: () => open(true) }), where);
  return open(false);
}
// A menu made from the commands: the ones that are not common wait behind "More...".
function cmdMenu(menu) {
  return (e, b) => { const open = (more) => showMenu(menuItems(menu, argsNow(), { more, reopen: () => open(true) }), { anchor: b }); open(false); };
}
// What a command needs to know of the page now: the sheet and the selection.
function argsNow() {
  const s = info();
  if (!s || !grid.info) return { s: null, cols: [], ranges: [] };
  return { s, cols: grid.selCols(), ranges: grid.selRanges(), ...notebook.stepArgs(notebook.currentStep()) };
}
ctx.argsNow = argsNow;
ctx.setBadge = (k, n) => { const b = tb[k]; if (!b) return; if (n) b.dataset.badge = String(n); else delete b.dataset.badge; };
function openCommandSearch() { openPalette({ args: argsNow }); }

(function buildToolbar() {
  const t = $('toolbar');
  const dlg = (op) => () => openOpDialog(op);
  t.append(
    tbButton('open', 'Open', 'open', () => openFileDialog(), { sc: 'open', title: 'Open a file (Ctrl+O)' }),
    tbButton('open_more', 'Other ways to open', null, cmdMenu('open'), { menu: true, split: true, title: 'Other ways to open: run the same steps on a new file' }),
    tbButton('save', 'Save', 'save', () => atEndFirst('Save', () => saveDialog('data')), { sc: 'save', title: 'Save data (Ctrl+S)' }),
    tbButton('save_more', 'Other ways to save', null, cmdMenu('save'), { menu: true, split: true, title: 'Other ways to save: an Excel workbook with charts and steps' }),
    sep(),
    tbButton('undo', 'Undo', 'undo', () => mutation('undo', {}), { sc: 'undo', title: 'Undo (Ctrl+Z)' }),
    tbButton('redo', 'Redo', 'redo', () => mutation('redo', {}), { sc: 'redo', title: 'Redo (Ctrl+Y)' }),
    sep(),
    tbButton('sort', 'Sort', 'sort', () => openOpDialog('sort'), { sc: 'sort' }),
    tbButton('filter', 'Filter', 'filter', () => openOpDialog('filter', { col: grid.sel.ac }), { sc: 'filter', title: 'Filter rows (Ctrl+Shift+L)' }),
    tbButton('clean', 'Clean', null, cmdMenu('clean'), { menu: true, help: 'menu_clean' }),
    tbButton('reshape', 'Analyze', null, cmdMenu('reshape'), { menu: true, help: 'menu_reshape' }),
    tbButton('chart', 'Chart', 'chart', () => atEndFirst('Chart', () => openChartDialog()), { sc: 'chart' }),
    tbButton('search', 'Search', 'search', () => openCommandSearch(), { sc: 'search', title: 'Search for any command (Ctrl+K)', optLabel: true }),
    h('span', { class: 'tspacer' }),
    tbButton('export', 'Export code', 'code', cmdMenu('export'), { menu: true, optLabel: true }),
    tbButton('help', 'More', 'dots', cmdMenu('more'), { menu: true, bare: true, sc: 'help', title: 'Theme, tips, shortcuts and view settings (?)', tipName: 'Help' }),
    tbButton('panel', 'Code', 'panel', () => togglePanel(), { title: 'Show or hide the code panel', optLabel: true }),
  );
  for (const k of ['open', 'open_more', 'search', 'help', 'panel']) tb[k].classList.add('keep-empty');  // all that a first screen needs
  tb.panel.setAttribute('aria-pressed', 'true');
  tb.help.classList.add('tb-help');
})();

function updateThemeTitle() {}
updateThemeTitle();

// ---- tabs and status ----------------------------------------------------------------------

// A press on another tab leaves the cell editor open until the click: committing on blur would redraw the tabs under the pointer.
$('tabs').addEventListener('mousedown', (e) => { if (grid.isEditing() && e.target.closest('.tab:not(.on):not(.add)')) e.preventDefault(); });

function renderTabs() {
  const el = $('tabs');
  clear(el);
  const st = ctx.state;
  if (st.sheets.length > 6) {   // many sheets: one list with a search box, next to the tabs
    const all = h('button', { class: 'tab all', 'aria-haspopup': 'listbox', title: 'All sheets, with search', onClick: async () => {
      await grid.commitEdit(null); // first: the answer to it redraws the tabs and closes an open list
      const at = el.querySelector('.tab.all');
      listPopup(at, ctx.state.sheets.map((s) => ({ value: s.name, label: s.name })), { aria: 'Search the sheets', placeholder: 'Find a sheet', current: ctx.sheetName,
        pick: (it) => { setSheet(it.value); grid.focus(); }, onClose: () => at.focus() });
    } }, `All sheets (${st.sheets.length})`, icon('chevron', 10));
    el.append(all);
  }
  for (const s of st.sheets) {
    const on = s.name === ctx.sheetName;
    const tab = h('button', { class: 'tab' + (on ? ' on' : ''), role: 'tab', 'aria-selected': on, text: s.name, title: s.name,
      onClick: () => { setSheet(s.name); grid.focus(); },
      onDblclick: () => { setSheet(s.name); openOpDialog('rename_sheet'); },
      onContextmenu: (e) => {
        e.preventDefault(); setSheet(s.name);
        showCmdMenu('tab', { ...argsNow(), sheet: s.name }, { x: e.clientX, y: e.clientY });
      } });
    el.append(tab);
  }
  const plus = h('button', { class: 'tab add', title: 'Add a sheet', 'aria-label': 'Add a sheet', 'aria-haspopup': 'menu', onClick: () => showMenu(menuItems('addsheet', argsNow()), { anchor: plus }) }, icon('plus', 12));
  el.append(plus);
  const active = el.querySelector('.tab.on');
  if (active) active.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function renderEmpty() {
  const e = $('empty');
  clear(e);
  e.append(h('div', { class: 'empty-card' },
    h('h1', { text: 'Nothing open yet' }),
    h('p', { text: 'Open a data file, or start with a blank sheet. Everything you do is written down as pandas code.' }),
    h('div', { class: 'empty-actions' },
      h('button', { class: 'btn primary', onClick: () => openFileDialog() }, 'Open a file'),
      h('button', { class: 'btn', onClick: () => runOp('new_sheet', { name: 'sheet1', rows: 20, cols: 5 }, { sheet: null }) }, 'Start with a blank sheet'),
      ctx.state?.recoverable ? h('button', { class: 'btn', onClick: () => mutation('recover', {}) }, 'Reopen last session') : null,
      h('button', { class: 'btn quiet', onClick: () => mutation('sample', {}) }, 'Try the sample data')),
    h('p', { class: 'small', text: 'Drop a file here, paste a table from Excel (Ctrl+V), or start blank.' })));
}

// After a jump along the steps: what the step changed, from what is already known (no scan of the data)
let lastShape = null, shapeNoteTimer = 0;
function markJump(s, rev) {
  const prev = lastShape;
  lastShape = s ? { name: s.name, rows: s.rows, labels: s.columns.map((c) => c.label), rev } : null;
  if (!s || !prev || prev.name !== s.name || prev.rev === rev || !['goto', 'step_move', 'step_off', 'undo', 'redo'].includes(ctx.lastMutation)) return;
  const fresh = s.columns.map((c, i) => (prev.labels.includes(c.label) ? -1 : i)).filter((i) => i >= 0);
  for (const i of fresh) grid.headEls.get(i)?.classList.add('changed');
  if (fresh.length) setTimeout(() => { for (const el of grid.headEls.values()) el.classList.remove('changed'); }, 1800);
  if (s.rows !== prev.rows) {
    const d = Math.abs(s.rows - prev.rows);
    $('shape').textContent = `${fmtInt(s.rows)} rows (${fmtInt(d)} ${s.rows < prev.rows ? 'fewer' : 'more'}) \u00d7 ${fmtInt(s.columns.length)} columns`;
    $('shape').classList.add('changed');
    clearTimeout(shapeNoteTimer);
    shapeNoteTimer = setTimeout(() => { $('shape').classList.remove('changed'); if (info()?.name === s.name) $('shape').textContent = `${fmtInt(info().rows)} rows \u00d7 ${fmtInt(info().columns.length)} columns`; }, 4000);
  }
}

on('state', ({ state, sheetChanged, fromMutation }) => {
  values.update(state); dollar.setAttribute('aria-pressed', String(!$('vbar').hidden));
  const s = sheetInfo();
  const any = state.sheets.length > 0;
  $('grid').hidden = !any; $('empty').hidden = any;
  $('app').classList.toggle('no-sheet', !any);
  if (!any) renderEmpty();
  closePopover();
  cancelExample();
  if (sheetChanged) { endDiskFind(); findSeq++; findCount.textContent = ''; findCount.classList.remove('none'); }  // a count is about one sheet
  if (!editorTimer && !bootedInline) checkEditor();  // what was just opened may be a script
  if (!hintBar.hidden && hintBar.dataset.sheet !== sheetInfo()?.name) hideHint();
  grid.setSheet(s, state.rev);
  syncRowNums();
  renderTabs();
  renderBars();
  tb.undo.disabled = !state.can_undo; tb.redo.disabled = !state.can_redo;
  for (const k of ['save', 'sort', 'filter', 'clean', 'reshape', 'export']) tb[k].disabled = !any;
  editorBtn.disabled = !any || openingEditor;
  tb.chart.disabled = !any || !s?.columns.length;
  $('shape').textContent = s ? `${fmtInt(s.rows)} rows × ${fmtInt(s.columns.length)} columns` : '';
  $('shape').disabled = !s || !s.columns.length;
  markJump(s, state.rev);
  syncBig(() => {
    const t = info(); if (t && grid.disk && !$('shape').classList.contains('changed')) $('shape').textContent = `${fmtInt(Math.max(t.rows, grid.disk ? grid.disk.total : 0))} rows \u00d7 ${fmtInt(t.columns.length)} columns`;
    statsLater();
  });
  document.title = (state.title ? state.title + ' · ' : '') + 'BambooSheet';
  if (!any) clear($('stats')); else statsLater();
  if (sheetChanged) { onSelection(grid.selRange()); if (fromMutation && any) focusGrid(); }
  else if (s) onSelection(grid.selRange());
});

// ---- tables copied from Excel: the clipboard text becomes a file, which is opened like any other ----------

async function openPastedTable(text) {
  if (!text || !text.trim()) { toast.info('There is nothing to paste. Copy some cells first.'); return false; }
  const st = await uploadFile(new File([text], 'pasted.tsv', { type: 'text/tab-separated-values' }));
  if (st) focusGrid();
  return !!st;
}
async function pasteAsSheet() {
  let text = '';
  try {
    // Firefox and Safari do not know this permission: they would show a prompt of their own that is easy to miss.
    if ((await navigator.permissions.query({ name: 'clipboard-read' })).state !== 'denied') text = await navigator.clipboard.readText();
  } catch { /* the browser may not allow reading: ask for a paste instead */ }
  if (text && text.trim()) { await openPastedTable(text); return; }
  pasteDialog((t) => openPastedTable(t), () => focusGrid());
}
document.addEventListener('paste', (e) => {
  if (hasSheets() || isTyping(e.target) || document.querySelector('.backdrop')) return;
  const text = e.clipboardData?.getData('text/plain');
  if (!text) return;
  e.preventDefault();
  openPastedTable(text);
});

// ---- fill by example (Flash Fill) ---------------------------------------------------------------
// The person types the result in one or two cells of a column and presses Ctrl+E. The engine finds the rule; the empty
// cells show grey values and a bar says in words what the rule is. Enter accepts, Esc cancels.

const exBar = h('div', { class: 'bar ex-bar', id: 'examplebar', hidden: true, role: 'status', 'aria-live': 'polite' });
$('bars').append(exBar);
let ex = null, exSeq = 0;

function cancelExample() {
  if (!ex && exBar.hidden) return;
  ex = null; exSeq++; exBar.hidden = true; clear(exBar);
  grid.setGhost(null);
  document.removeEventListener('keydown', exKeys, true);
}
function exKeys(e) {
  if (!ex || document.querySelector('.backdrop') || (isTyping(e.target) && e.target !== grid.editor)) return;
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancelExample(); grid.focus(); }
  else if (e.key === 'Enter' && ex.cands?.length && !grid.isEditing()) { e.preventDefault(); e.stopPropagation(); acceptExample(); }
}
function exMessage(label, text, tone) {
  clear(exBar); exBar.hidden = false; exBar.classList.toggle('ex-warn', tone === 'warn');
  add(exBar, [h('span', { class: 'bar-label', text: label }), h('span', { class: 'ex-text', text }), h('span', { class: 'grow' }),
    h('button', { class: 'btn small', onClick: () => { cancelExample(); grid.focus(); } }, 'Close (Esc)')]);
}
function showCandidate() {
  const { cands, choice, col, rows } = ex;
  const c = cands[choice];
  const map = new Map(), differ = new Set();
  const w = ex.win;
  if (w) {
    const vals = (i) => cands[i].values;
    (vals(choice) || []).forEach((v, k) => { if (v != null) map.set(w.start + k, String(v)); });
    cands.forEach((_, i) => { if (i !== choice) (vals(i) || []).forEach((v, k) => { if (String(v) !== String(vals(choice)?.[k])) differ.add(w.start + k); }); });
  }
  grid.setGhost({ col, rows: map, differ: ex.ask ? differ : new Set() });
  clear(exBar); exBar.hidden = false; exBar.classList.toggle('ex-warn', ex.ask);
  const pick = cands.length > 1 ? h('span', { class: 'ex-pick', role: 'group', 'aria-label': 'Other rules' }, ...cands.map((_, i) =>
    h('button', { class: 'tbtn txt', 'aria-pressed': String(i === choice), title: cands[i].label, onClick: () => { ex.choice = i; showCandidate(); } }, String(i + 1)))) : null;
  let note;
  if (ex.ask) note = differ.size ? `Rules that fit your examples disagree on the rows marked in the sheet. Type the result you want in one of them and press Ctrl+E again.` : 'Other rules fit too and may fill other rows differently. Another example would settle it.';
  else note = `Accepting fills all ${fmtInt(rows)} rows.`;
  add(exBar, [h('span', { class: 'bar-label', text: 'Fill by example' }), h('span', { class: 'ex-rule', title: c.expr, text: c.label }), pick,
    h('span', { class: 'ex-text', title: note, text: note }), h('span', { class: 'grow' }),
    h('button', { class: 'btn small primary', onClick: () => acceptExample() }, ex.ask ? 'Accept anyway (Enter)' : 'Accept (Enter)'),
    h('button', { class: 'btn small', onClick: () => { cancelExample(); grid.focus(); } }, 'Cancel (Esc)')]);
}
async function acceptExample() {
  if (!ex) return;
  const { col, choice } = ex;
  cancelExample();
  const st = await runOp('by_example', { col, examples: [], choice });
  if (st) grid.focus();
  return st;
}
// The rows in view plus some room, so that the ghosts fill the screen and a short scroll needs no new call.
function exWindow() {
  const { first, last } = grid.visibleRows();
  const start = Math.max(0, first - 30);
  return { start, count: Math.min(500, Math.max(1, last - start + 60)) };
}
let exScroll = 0;
grid.cb.viewMoved = (first, last) => {
  if (!ex?.cands?.length || !ex.win) return;
  if ((first >= ex.win.start || ex.win.start === 0) && last < ex.win.start + ex.win.count) return;
  clearTimeout(exScroll);
  exScroll = setTimeout(async () => {
    if (!ex?.cands?.length) return;
    const my = exSeq, win = exWindow(), col = ex.col;
    try {
      const w = await call('examples', { sheet: ex.sheet, col, ...win });
      if (my !== exSeq || !ex?.cands?.length) return;
      ex.cands = w.candidates; ex.win = win; showCandidate();
    } catch { /* keep what is shown */ }
  }, 120);
};
async function fillByExample(col = grid.sel.ac, pending) {
  const s = info(); if (!s || !s.columns.length) return;
  cancelExample();
  if (pending) await pending;
  await whenIdle(); await new Promise((r) => setTimeout(r, 0)); // what was just typed is in the document before the rules are searched
  const my = ++exSeq;
  exMessage('Fill by example', 'Looking for a pattern…');
  try {
    const sheet = ctx.sheetName;
    const r = await call('examples', { sheet, col });
    if (my !== exSeq) return;
    if (!r.candidates.length) {
      exMessage('Fill by example', `Type the result you want in one or two cells of ${s.columns[col].label}, next to the values it comes from, then press Ctrl+E.`, 'warn');
      document.addEventListener('keydown', exKeys, true); ex = { col, cands: [] };
      return;
    }
    const win = exWindow();
    const w = await call('examples', { sheet, col, ...win });
    if (my !== exSeq) return;
    ex = { col, cands: w.candidates, win, choice: 0, ask: w.ask, rows: s.rows, sheet };
    document.addEventListener('keydown', exKeys, true);
    showCandidate();
  } catch (e) {
    if (my !== exSeq) return;
    exMessage('Fill by example', `${e.message} Ctrl+E tries again.`, 'warn');
    ex = { col, cands: [] }; document.addEventListener('keydown', exKeys, true);
  }
}

// ---- a quiet hint for headers typed into the first row of a blank sheet ---------------------------

const hintBar = h('div', { class: 'bar hint-bar', hidden: true });
$('bars').append(hintBar);
initSuggestions($('bars'));
initSearch();
const HINTED = 'bamboosheet.hinted';
const hinted = () => { try { return new Set(JSON.parse(sessionStorage.getItem(HINTED) || '[]')); } catch { return new Set(); } };
const markHinted = (name) => { try { sessionStorage.setItem(HINTED, JSON.stringify([...hinted(), name])); } catch { /* ignore */ } };
const letters = (i) => { let n = '', k = i + 1; while (k > 0) { n = String.fromCharCode(65 + ((k - 1) % 26)) + n; k = Math.floor((k - 1) / 26); } return n; };

function hideHint() { hintBar.hidden = true; clear(hintBar); }
function headerHint() {
  const s = info();
  const lettered = !!s && s.columns.length > 0 && s.columns.every((c, i) => c.label === letters(i));
  if (!s || !hintBar.hidden && (hintBar.dataset.sheet !== s.name || !lettered)) hideHint(); // used from the menu or renamed: the question is over
  if (!s || !hintBar.hidden || s.rows < 2 || !s.columns.length || hinted().has(s.name)) return;
  if (!s.columns.every((c, i) => c.label === letters(i))) return;
  const first = s.columns.map((_, c) => grid.getCell(0, c));
  if (first.some((v) => v === undefined)) return;
  const filled = first.filter((v) => v !== null);
  const isText = (v) => typeof v === 'string' && v.trim() !== '' && Number.isNaN(Number(v));
  if (filled.length < 1 || !filled.every(isText)) return;
  let below = false;
  for (let r = 1; r < Math.min(s.rows, 200) && !below; r++) for (let c = 0; c < s.columns.length; c++) { const v = grid.getCell(r, c); if (v !== null && v !== undefined) { below = true; break; } }
  if (!below) return;
  markHinted(s.name);
  hintBar.dataset.sheet = s.name; hintBar.hidden = false;
  add(hintBar, [h('span', { class: 'bar-label', text: 'Use the first row as column names?' }), h('span', { class: 'grow' }),
    h('button', { class: 'btn small', onClick: () => { const t = info(); hideHint(); if (t && t.columns.every((c, i) => c.label === letters(i))) runOp('use_row_as_header', { row: 0 }); } }, 'Use'),
    h('button', { class: 'tbtn', title: 'Not now', 'aria-label': 'Dismiss', onClick: () => hideHint() }, icon('close', 11))]);
}

// ---- bars above the grid: find, filters, stale ----------------------------------------------

const findInput = h('input', { type: 'text', class: 'find-input', placeholder: 'Find in this sheet', spellcheck: false, 'aria-label': 'Find' });
const findCount = h('span', { class: 'find-count', 'aria-live': 'polite' });
const findBar = $('findbar');
let findSeq = 0;
findBar.append(h('span', { class: 'bar-label', text: 'Find' }), findInput, findCount,
  h('button', { class: 'tbtn', title: 'Previous match (Shift+Enter)', 'aria-label': 'Previous match', onClick: () => doFind(-1) }, icon('prev', 13)),
  h('button', { class: 'tbtn', title: 'Next match (Enter)', 'aria-label': 'Next match', onClick: () => doFind(1) }, icon('chevron', 13)),
  h('span', { class: 'grow' }),
  h('button', { class: 'tbtn', title: 'Close (Esc)', 'aria-label': 'Close find', onClick: () => closeFind() }, icon('close', 12)));

function openFind() {
  if (!hasSheets()) return;
  findBar.hidden = false;
  findInput.focus(); findInput.select();
}
function closeFind() {
  endDiskFind();
  findBar.hidden = true; findCount.textContent = ''; findSeq++;
  grid.focus();
}
// Finding in a big file: the loaded rows are searched first; when they hold no (further) match, the rest of the file is read from disk,
// with a note and a Stop button, and the match beyond the loaded rows is selected like any other.
let diskFinding = false;
function endDiskFind() { if (diskFinding) { diskFinding = false; call('stop').catch(() => {}); } }
function saySearch(text, { stop = false, none = false } = {}) {
  findCount.textContent = text; findCount.classList.toggle('none', none);
  if (stop) findCount.append(' ', h('button', { type: 'button', class: 'btn small', onClick: (e) => { e.currentTarget.disabled = true; call('stop').catch(() => {}); } }, 'Stop'));
}
async function doFind(dir, typing = false) {
  const text = findInput.value;
  const my = ++findSeq;
  endDiskFind();
  if (!text || !info()) { findCount.textContent = ''; findCount.classList.remove('none'); return; }
  const { ar, ac } = grid.sel;
  const col0 = typing ? ac - 1 : ac, loaded = grid.loadedRows, onDisk = !!grid.disk && ar >= loaded;
  try {
    let r = { total: 0 }, partial = onDisk ? { searched: loaded, rows: grid.rows } : null;
    if (!onDisk) {
      r = await call('find', { sheet: ctx.sheetName, text, row: ar, col: col0, dir });
      if (my !== findSeq) return;
      partial = r.partial || null;
      // a match after the cursor in the loaded rows, or the only place there is to look
      const ahead = !!r.total && (dir > 0 ? (r.row > ar || (r.row === ar && r.col > col0)) : (r.row < ar || (r.row === ar && r.col < col0)));
      if (r.total && (ahead || !partial || partial.from_disk === false)) {
        findCount.classList.remove('none');
        findCount.textContent = `${fmtInt(r.index)} of ${fmtInt(r.total)}${partial ? ` in the first ${fmtInt(partial.searched)} rows` : ''}`;
        grid.select(r.row, r.col);
        return;
      }
      if (!partial) { findCount.textContent = 'No matches'; findCount.classList.add('none'); return; }
      if (partial.from_disk === false) { // not a text file: the rest cannot be read for a search
        saySearch(partial.kind === 'excel'
          ? `No match in the first ${fmtInt(partial.searched)} rows. "Load all" to search the rest.`
          : `No match in the first ${fmtInt(partial.searched)} of ${fmtInt(partial.rows)} rows. The rest of this file cannot be searched; "Load all" reads it.`, { none: true });
        return;
      }
    }
    // nothing further in the loaded rows: read the rest of the file
    saySearch(!onDisk && !r.total ? `No match in the first ${fmtInt(partial.searched)} rows. Searching the rest...` : 'Searching the rest of the file...', { stop: true });
    diskFinding = true;
    const body = { sheet: ctx.sheetName, text, dir };
    if (onDisk) { body.from_row = ar; body.col = ac; }
    const d = await call('disk_find', body);
    if (my !== findSeq) return;
    diskFinding = false;
    if (d.found) {
      findCount.classList.remove('none');
      findCount.textContent = `Found in row ${fmtInt(d.row + 1)}, below the loaded rows`;
      grid.select(d.row, d.col);
      return;
    }
    if (d.stopped) { saySearch(`Stopped. No match in the first ${fmtInt(partial.searched)} rows, and none in the part of the file that was read.`, { none: !r.total }); return; }
    if (onDisk) r = await call('find', { sheet: ctx.sheetName, text, row: dir > 0 ? -1 : loaded, col: 0, dir });   // round to the other end
    if (my !== findSeq) return;
    if (r.total) { // nothing beyond the cursor in the file either: round to the match at the other end
      saySearch('No further match in the file. Back to the loaded rows.');
      grid.select(r.row, r.col);
      return;
    }
    if (onDisk) { // no match in the loaded rows: round to the other end of the file itself
      const w = await call('disk_find', { sheet: ctx.sheetName, text, dir });
      if (my !== findSeq) return;
      if (w.found) { saySearch(`No further match in the file. Back to row ${fmtInt(w.row + 1)}.`); grid.select(w.row, w.col); return; }
    }
    saySearch(d.stopped ? `Stopped. No match in the first ${fmtInt(partial.searched)} rows, and none in the part of the file that was read.`
      : d.done ? 'No match in the whole file' : 'No match in the rows read so far', { none: true });
  } catch (e) { if (my === findSeq) { diskFinding = false; findCount.textContent = e.message; findCount.classList.add('none'); } }
}
findInput.addEventListener('input', debounce(() => doFind(1, true), 180));
findInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); doFind(e.shiftKey ? -1 : 1); }
  else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeFind(); }
});

const filterBar = $('filterbar'), staleBar = $('stalebar');
// While the marker is not at the end: where new steps go, and the way back
const tlBar = h('div', { class: 'bar tl-bar', hidden: true, role: 'status', 'aria-live': 'polite' });
$('bars').append(tlBar);
function renderTimelineBar() {
  const st = ctx.state, away = !!st && st.at_end === false;
  tlBar.hidden = !away;
  clear(tlBar);
  if (!away) return;
  const n = st.steps.length;
  add(tlBar, [h('span', { class: 'bar-label', text: `You are at step ${st.cursor} of ${n}. New steps are inserted here.` }), h('span', { class: 'grow' }),
    h('button', { class: 'btn small', onClick: () => notebook.goto(n) }, 'Go to the end')]);
}
const noRows = h('div', { class: 'norows', hidden: true });
$('gridbox').append(noRows);
function renderBars() {
  renderTimelineBar();
  const s = info();
  const filters = s?.filters || [];
  clear(filterBar);
  filterBar.hidden = !filters.length;
  if (filters.length) {
    const chips = h('div', { class: 'chips' });
    for (const f of filters) {
      const step = state_step(f.id);
      chips.append(h('span', { class: 'chip' },
        h('button', { class: 'chip-text', title: 'Click to change this filter', onClick: () => editFilter(f, step) }, filterText(f, step, info())),
        h('button', { class: 'chip-x', title: 'Remove this filter', 'aria-label': 'Remove filter ' + f.label, onClick: () => mutation('step_delete', { id: f.id }).then(() => grid.focus()) }, icon('close', 10))));
    }
    filterBar.append(h('span', { class: 'bar-label', text: 'Filtered:' }), chips);
    if (filters.length > 1) filterBar.append(h('button', { class: 'link', onClick: () => clearFilters(filters) }, 'Clear all'));
  }
  // Nothing left after a filter: say so, with the way back
  noRows.hidden = !(s && s.rows === 0 && filters.length);
  if (!noRows.hidden) {
    clear(noRows);
    noRows.append(h('div', { class: 'norows-card' }, h('strong', { text: 'No rows match the filter' }),
      h('button', { class: 'btn small primary', onClick: () => (filters.length > 1 ? clearFilters(filters) : mutation('step_delete', { id: filters[0].id }).then(() => grid.focus())) }, filters.length > 1 ? 'Remove filters' : 'Remove filter')));
  }
  clear(staleBar);
  staleBar.hidden = !s?.stale;
  staleBar.classList.toggle('stale', !!s?.stale);
  if (s?.stale) {
    staleBar.append(h('span', { class: 'stale-text', text: 'Source data changed.' }),
      h('button', { class: 'btn small', onClick: (e) => { e.currentTarget.disabled = true; mutation('refresh', { sheet: s.name }); } }, icon('refresh', 12), ' Refresh'));
  }
}
const state_step = (id) => ctx.state.steps.find((x) => x.id === id) || null;
function editFilter(f, step) {
  if (step && step.params) openOpDialog('filter', { step });
  else toast.info('This filter was written as code. Change it in the code panel.', 6000);
}
async function clearFilters(filters) {
  for (const f of [...filters].reverse()) if (!(await mutation('step_delete', { id: f.id }))) return;
  grid.focus();
}

// ---- code panel: width and visibility -----------------------------------------------------

const PKEY = 'bamboosheet.panel';
let panelPrefs = { w: 400, hidden: null };  // null: not chosen yet, closed below 1100 px
try { Object.assign(panelPrefs, JSON.parse(localStorage.getItem(PKEY) || '{}')); } catch { /* defaults */ }
const narrow = matchMedia('(max-width: 899px)');
let narrowOpen = false;

function applyPanel() {
  const app = $('app');
  const hidden = narrow.matches ? !narrowOpen : (panelPrefs.hidden ?? window.innerWidth < 1100);
  app.classList.toggle('panel-hidden', hidden);
  app.classList.toggle('narrow', narrow.matches);
  app.style.setProperty('--panel-w', Math.round(panelPrefs.w) + 'px');
  tb.panel.setAttribute('aria-pressed', String(!hidden));
}
function togglePanel() {
  if (narrow.matches) narrowOpen = !narrowOpen; else panelPrefs.hidden = !(panelPrefs.hidden ?? window.innerWidth < 1100);
  save(); applyPanel();
}
function save() { try { localStorage.setItem(PKEY, JSON.stringify(panelPrefs)); } catch { /* ignore */ } }
narrow.addEventListener('change', () => { narrowOpen = false; applyPanel(); });
$('split').addEventListener('mousedown', (e) => {
  e.preventDefault();
  const x0 = e.clientX, w0 = panelPrefs.w;
  $('app').classList.add('dragging');
  const mm = (ev) => { panelPrefs.w = Math.max(280, Math.min(window.innerWidth * 0.7, w0 + x0 - ev.clientX)); applyPanel(); };
  const mu = () => { document.removeEventListener('mousemove', mm); document.removeEventListener('mouseup', mu); $('app').classList.remove('dragging'); save(); };
  document.addEventListener('mousemove', mm); document.addEventListener('mouseup', mu);
});
$('split').addEventListener('keydown', (e) => {
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { panelPrefs.w = Math.max(280, panelPrefs.w + (e.key === 'ArrowLeft' ? 24 : -24)); applyPanel(); save(); }
});
const wrapBtn = h('button', { class: 'tbtn txt', 'aria-pressed': 'false', title: 'Break long lines at spaces instead of scrolling sideways', onClick: () => setWrap(wrapBtn.getAttribute('aria-pressed') !== 'true') }, 'Wrap lines');
function setWrap(on, remember = true) {
  wrapBtn.setAttribute('aria-pressed', String(on));
  $('panel').classList.toggle('wrap', on);
  if (remember) try { localStorage.setItem('bamboosheet.wrap', on ? '1' : '0'); } catch { /* ignore */ }
}
// A small menu for what is rarely changed. The panel is closed with the Code button, so there is no second close button here.
const panelMenuBtn = h('button', { class: 'tbtn', title: 'Settings of the code panel', 'aria-label': 'Panel settings', 'aria-haspopup': 'menu',
  onClick: () => showMenu([{ label: 'Wrap long lines', checkbox: true, checked: wrapBtn.getAttribute('aria-pressed') === 'true', action: () => setWrap(wrapBtn.getAttribute('aria-pressed') !== 'true') }], { anchor: panelMenuBtn }) }, icon('dots', 14));
const editorBtn = h('button', { class: 'tbtn txt to-editor', type: 'button', title: 'Save the script next to your data and open it in your code editor', onClick: () => openInEditor() }, 'Continue in code editor');
const syncEditorBtn = h('button', { class: 'tbtn txt', type: 'button', title: 'Check the saved script in your code editor and load changes when safe', hidden: true,
  onClick: () => checkEditor(true) }, 'Sync from editor');
const panelHead = h('div', { class: 'panel-head' }, h('span', { class: 'panel-title', text: 'Code' }), h('span', { class: 'tspacer' }), syncEditorBtn, editorBtn, panelMenuBtn);
$('panel').prepend(panelHead);
try { if (localStorage.getItem('bamboosheet.wrap') !== '0') setWrap(true, false); } catch { setWrap(true, false); }
applyPanel();

// Alt+Left and Alt+Right move the marker of the steps (before the grid sees the key: they would only move the cell)
document.addEventListener('keydown', (e) => {
  if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight') && !isTyping(e.target) && !document.querySelector('.backdrop') && hasSheets()) {
    e.preventDefault(); e.stopPropagation(); notebook.moveMarker(e.key === 'ArrowLeft' ? -1 : 1);
  }
}, true);

// ---- global shortcuts ---------------------------------------------------------------------

document.addEventListener('keydown', (e) => {
  if (document.querySelector('.backdrop') || !hasSheets() || e.ctrlKey || e.metaKey) return;
  if (e.altKey && e.shiftKey && e.code === 'KeyS') { e.preventDefault(); openOpDialog('sort'); }
  else if (e.altKey && e.shiftKey && e.code === 'KeyC') { e.preventDefault(); atEndFirst('Chart', () => openChartDialog()); }
  else if (e.altKey && e.shiftKey && e.code === 'KeyF') { e.preventDefault(); openOpDialog('add_column'); }
  else if (e.altKey && !e.shiftKey && e.key === 'End' && !isTyping(e.target)) { e.preventDefault(); notebook.goto(notebook.state?.steps.length ?? 0); }
});

// Ctrl+S and Ctrl+O never reach the browser. From a box one types in, or over a dialog, they are taken here, before the box
// itself can stop the key. What was typed for a cell goes in first; when it is refused, nothing is opened.
window.addEventListener('keydown', async (e) => {
  const k = e.key.toLowerCase(), t = e.target, dialog = document.querySelector('.backdrop');
  if (!modKey(e) || e.shiftKey || e.altKey || (k !== 's' && k !== 'o') || !(dialog || isTyping(t))) return;
  e.preventDefault();
  if (dialog) return;
  e.stopPropagation();
  if (grid.isEditing()) {
    const done = grid.commitEdit(null);
    if (done && !(await done)) return;
  } else if (bar.bound?.edited() && (t === bar.input || t.classList.contains('vinput'))) { // a single cell above the table
    const b = bar.bound;
    await b.commit(t.value);
    if (b.edited()) return;
  }
  if (document.querySelector('.backdrop')) return;
  if (k === 'o') openFileDialog();
  else if (hasSheets()) atEndFirst('Save', () => saveDialog('data'));
}, true);

document.addEventListener('keydown', (e) => {
  if (e.key === '`' && e.ctrlKey) {
    e.preventDefault();
    if (document.activeElement === notebook.input) grid.focus();
    else { if ($('app').classList.contains('panel-hidden')) togglePanel(); notebook.focusInput(); }
    return;
  }
  if (modKey(e) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'k') { // search for any command
    const open = document.querySelector('.palette');
    if (open) { e.preventDefault(); [...open.querySelectorAll('.modal-head .tbtn')].at(-1)?.click(); return; }
    if (!document.querySelector('.backdrop')) { e.preventDefault(); openCommandSearch(); return; }
  }
  if (e.key === 'F6' && !document.querySelector('.backdrop')) {
    e.preventDefault();
    const zones = [() => document.querySelector('#toolbar .tb:not(:disabled)'), () => document.querySelector('.finput'), () => grid.focus(), () => notebook.focusInput()];
    const cur = document.activeElement;
    let at = cur?.closest('#toolbar') ? 0 : cur?.closest('#fbar') ? 1 : cur?.closest('#panel') ? 3 : 2;
    at = (at + (e.shiftKey ? zones.length - 1 : 1)) % zones.length;
    const r = zones[at](); r?.focus?.();
    return;
  }
  if (!document.querySelector('.backdrop') && modKey(e) && !e.altKey && e.key.toLowerCase() === 'f' && !e.shiftKey) { e.preventDefault(); openFind(); return; }
  if (!document.querySelector('.backdrop') && modKey(e) && e.shiftKey && !e.altKey && QUICK[e.code] && hasSheets() && !isTyping(e.target)) { // as in Excel
    e.preventDefault(); setNumberFormat(grid.selCols(), QUICK[e.code]); return;
  }
  if (!document.querySelector('.backdrop') && modKey(e) && e.shiftKey && e.key.toLowerCase() === 'l') { e.preventDefault(); if (hasSheets()) openOpDialog('filter', { col: grid.sel.ac }); return; }
  if (e.defaultPrevented || isTyping(e.target) || document.querySelector('.backdrop')) return;
  if (modKey(e) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'g' && !document.querySelector('.backdrop') && hasSheets()) { e.preventDefault(); goToColumnDialog(); return; }
  if (e.key === 'F1' || (e.key === '?' && !e.ctrlKey && !e.metaKey)) { e.preventDefault(); shortcutsDialog(); return; }
  if (!modKey(e)) return;
  const k = e.key.toLowerCase();
  if (k === 'z' && !e.shiftKey) { e.preventDefault(); if (ctx.state?.can_undo) mutation('undo', {}); }
  else if (k === 'y' || (k === 'z' && e.shiftKey)) { e.preventDefault(); if (ctx.state?.can_redo) mutation('redo', {}); }
  else if (k === 'o') { e.preventDefault(); openFileDialog(); }
  else if (k === 's') { e.preventDefault(); if (hasSheets()) atEndFirst('Save', () => saveDialog('data')); }
});

// Leaving with work that was not saved: the browser asks first. Nothing changed, nothing asked.
window.addEventListener('beforeunload', (e) => { if (ctx.state?.unsaved) { e.preventDefault(); e.returnValue = ''; } });

window.addEventListener('error', (e) => toast.error('Unexpected error: ' + e.message));
window.addEventListener('unhandledrejection', (e) => toast.error('Unexpected error: ' + (e.reason?.message || e.reason)));


// ---- show types, busy line, shortcuts, drop a file ------------------------------------------

const typesBtn = h('button', { class: 'sbtn', 'data-help': 'show_types', 'aria-pressed': 'false', title: 'Show the data type of each column', onClick: () => setTypes(typesBtn.getAttribute('aria-pressed') !== 'true') }, 'Show types');
function setTypes(on) {
  typesBtn.setAttribute('aria-pressed', String(on));
  try { localStorage.setItem('bamboosheet.types', on ? '1' : '0'); } catch { /* ignore */ }
  grid.setShowTypes(on);
}
try { if (localStorage.getItem('bamboosheet.types') === '1') setTypes(true); } catch { /* ignore */ }

// Row numbers: 1, 2, 3 like a spreadsheet, or the labels of the pandas index. Only offered when the index is whole numbers.
const ROWNUMS = 'bamboosheet.rownums';
function toggleRowNumbers() {
  const next = grid.showsPositions() ? 'index' : 'pos';
  try { localStorage.setItem(ROWNUMS, next); } catch { /* ignore */ }
  syncRowNums();
}
const rowBtn = h('button', { class: 'sbtn', 'data-help': 'row_numbers', title: 'Row numbers: switch between 1, 2, 3 and the pandas index', onClick: () => toggleRowNumbers() });
let lastRowLabel = '';
function syncRowNums() {
  let mode; try { mode = localStorage.getItem(ROWNUMS); } catch { /* ignore */ }
  if (mode !== 'pos' && mode !== 'index') mode = ctx.state?.has_inputs ? 'index' : 'pos'; // data passed in from Python: its own index, until the person chooses
  grid.setRowMode(mode);
  const offer = grid.hasWholeIndex();
  rowBtn.hidden = !offer;
  if (offer) rowBtn.textContent = 'Row numbers: ' + (grid.showsPositions() ? '1, 2, 3' : 'pandas index');
  const key = rowBtn.textContent + (offer ? '1' : '0');
  if (key !== lastRowLabel) { lastRowLabel = key; if (info()) onSelection(grid.selRange(), grid.selRanges()); }
}

const busyLine = h('div', { class: 'busy-line', role: 'status', hidden: true },
  h('span', { class: 'spin' }), h('span', { text: 'Still working…' }),
  h('button', { class: 'btn small', onClick: async (e) => { const btn = e.currentTarget; btn.disabled = true; try { await call('stop'); } catch (err) { toast.error(err.message); } btn.disabled = false; } }, icon('stop', 11), ' Stop'));
document.body.append(busyLine);
onBusy((on) => { busyLine.hidden = !on || editorLoading; });

function shortcutsDialog() {
  const m = modal({ title: 'Keyboard shortcuts', width: 560 });
  const search = h('input', { type: 'text', class: 'keys-search', placeholder: 'Search: an action or a key, such as "go to" or "ctrl g"', 'aria-label': 'Search the shortcuts', spellcheck: false });
  const list = h('div', { class: 'keys-list', 'aria-live': 'polite' });
  const paint = () => buildList(search.value, list);
  search.addEventListener('input', paint);
  const esc = (e) => { if (e.key === 'Escape' && search.value && m.el.isConnected) { e.preventDefault(); e.stopPropagation(); search.value = ''; paint(); } };
  window.addEventListener('keydown', esc, true);
  const prev = m.onClose; m.onClose = () => { window.removeEventListener('keydown', esc, true); prev?.(); };
  m.body.append(search, list);
  m.foot.append(h('button', { class: 'btn primary', onClick: () => m.close() }, 'Close'));
  paint(); search.focus();
}

let dragDepth = 0;
const dropVeil = h('div', { class: 'drop-veil', hidden: true }, h('div', { text: 'Drop a file to open it' }));
document.body.append(dropVeil);
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
document.addEventListener('dragenter', (e) => { if (hasFiles(e)) { dragDepth++; dropVeil.hidden = false; } });
document.addEventListener('dragleave', (e) => { if (hasFiles(e) && --dragDepth <= 0) { dragDepth = 0; dropVeil.hidden = true; } });
document.addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
document.addEventListener('drop', async (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault(); dragDepth = 0; dropVeil.hidden = true;
  for (const f of e.dataTransfer.files) await uploadFile(f, (x) => (x.body?.large ? largeDialog(x, x.body.path, false) : openImportDialog({ path: x.body.path, reason: x.message })));
});

// Chart and Save work on the sheet as it is at the marker: when the marker is not at the end, that is said first.
function atEndFirst(what, action) {
  const nb = notebook;
  if (!nb.state || nb.atEnd) { action(); return; }
  const n = nb.state.steps.length;
  const m = modal({ title: what === 'Save' ? 'Save the sheet as it is now?' : 'Add a chart here?', width: 460 });
  m.body.append(h('p', { class: 'plain', text: `The marker is after step ${nb.cursor} of ${n}, so the ${n - nb.cursor} step${n - nb.cursor === 1 ? '' : 's'} after it are not applied.` + (what === 'Save' ? ' The file would hold the sheet as it looks here.' : ' The chart would use the sheet as it looks here, and be placed here.') }));
  m.foot.append(h('button', { class: 'btn', onClick: () => { m.close(); action(); } }, what + ' here'),
    h('button', { class: 'btn primary', onClick: async () => { m.close(); const st = await nb.goto(n); if (st && !st.stopped) action(); } }, 'Go to the end and continue'));
  m.foot.lastChild.focus();
}

// ---- the commands: one list for the menus and the search ---------------------------------------------------------

defineAppCommands({
  ctx, grid, info, openOpDialog, runOp, mutation, call, toast,
  openFileDialog, saveDialog, atEndFirst, openChartDialog, openSuggestions, suggestionCount, mergeSimilar, fillByExample, showColumns,
  openOverview, exportScript, openInEditor, shortcutsDialog, openPopover, openFormatDialog, openHighlightDialog, setNumberFormat, copyRemote, clearRange, fillDown,
  showFullValue, markXRow, wideSheet, confirmDialog, pasteAsSheet, openFind, goToColumnDialog, notebook, togglePanel, openImportDialog,
  panelHidden: () => $('app').classList.contains('panel-hidden'),
  openPalette: openCommandSearch,
  theme: () => window.pandasTheme?.get() || 'system',
  setTheme: (k) => { window.pandasTheme?.set(k); updateThemeTitle(); },
  tipsOn,
  toggleTips: () => { setTipsOn(!tipsOn()); toast.info(tipsOn() ? 'Tips are on.' : 'Tips are off. The ? in a window still explains it.'); },
  typesOn: () => typesBtn.getAttribute('aria-pressed') === 'true',
  toggleTypes: () => setTypes(typesBtn.getAttribute('aria-pressed') !== 'true'),
  toggleRowNumbers,
  wrapOn: () => wrapBtn.getAttribute('aria-pressed') === 'true',
  toggleWrap: () => setWrap(wrapBtn.getAttribute('aria-pressed') !== 'true'),
  focusCode: () => { if ($('app').classList.contains('panel-hidden')) togglePanel(); notebook.focusInput(); },
  newFile: (step) => openNewFile({ step, goStep }),
  canNewFile: () => canNewFile(),
  excelDialog: (o) => openExcelDialog(o),
  formulaColumn: (f, a) => formulaColumn(f, a),
});
ctx.commands = { menuItems, commandById, whyNot, showMenu: showCmdMenu };

async function formulaColumn(f, a) {
  const m = await openOpDialog('add_column', { formula: `=${f.name}()`, said: `The formula ${f.name}(${f.args || ''}) is typed in: ${f.help || ''}. Give the column a name and fill in the brackets.` });
  const input = m?.el?.querySelector('input[aria-label^="Formula"]');
  if (input) { input.focus(); const at = input.value.length - 1; input.setSelectionRange(at, at); }
}

// ---- start --------------------------------------------------------------------------------

(async () => {
  try {
    if (window.__BOOT && window.__BOOT.state) {
      bootedInline = true;
      const boot = window.__BOOT;
      window.__BOOT = null;
      ctx.functions = (boot.functions && boot.functions.functions) || [];
      applyState(fillColumns(boot.state), false);
      grid.focus();
      return;
    }
    const [st, fns] = await Promise.all([call('state'), call('functions').catch(() => ({ functions: [] }))]);
    ctx.functions = fns.functions || [];
    applyState(st, false);
    grid.focus();
  } catch (e) { toast.error(e.message); }
})();
