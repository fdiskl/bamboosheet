// Chart dialog: Data first, with a good chart at once; the rest is optional and shown only when it fits the kind.
// Left: options in two groups (Data, Labels and style), and what is rarely needed in More options. Right: the live picture and its code.
import { h, svg, clear, debounce, icon, downloadUrl } from './util.js';
import { bigSelect, bigChecks, MANY } from './picker.js';
import { ctx, sheetInfo, mutation, call } from './ctx.js';
import * as toast from './toast.js';
import { modal, errorBox } from './dialogs.js';
import { openExportDialog } from './export-dialog.js';
import { diskNow, loadAll } from './big.js';
import { hint } from './shortcuts.js';
import { showMenu } from './menus.js';
import { HELP } from './help.js';
import { codeBlock, copyPicture, pictureAs, pageTheme } from './notebook.js';
import { moreOptions, flash } from './more.js';

// What the choice of a group is called, where "colour" would say too little: a box plot has one box for each value, a histogram one shape for each.
const GROUP_LABEL = { box: 'One box per', hist: 'One histogram per' };
export const KINDS = [['line', 'Line'], ['bar', 'Bar'], ['barh', 'Horizontal bar'], ['area', 'Area'], ['scatter', 'Scatter'], ['hist', 'Histogram'], ['box', 'Box plot'], ['pie', 'Pie'], ['heatmap', 'Heatmap']];

// What each kind offers. Everything not listed here is hidden for that kind.
const USE = {
  line: { x: 'X axis', y: 'Y values', group: 1, agg: 1, by: 1, labels: 1, errors: 1, trend: 'moving', y2: 1, names: 1, gaps: 1, totals: 1, ref: 1, axes: 1, logx: 1, marker: 1, linestyle: 1, rot: 1, legend: 1, panels: 1, fit: 1 },
  area: { x: 'X axis', y: 'Y values', group: 1, agg: 1, by: 1, totals: 1, gaps: 1, stacked: 1, names: 1, ref: 1, axes: 1, alpha: 1, rot: 1, legend: 1, panels: 1, fit: 1 },
  bar: { x: 'Categories', y: 'Values', group: 1, agg: 1, by: 1, y2: 1, totals: 1, top: 1, sort: 1, stacked: 'bars', order: 1, names: 1, labels: 1, errors: 1, ref: 1, axes: 1, barw: 1, alpha: 1, rot: 1, legend: 1, panels: 1, points: 1 },
  barh: { x: 'Categories', y: 'Values', group: 1, agg: 1, by: 1, totals: 1, top: 1, sort: 1, stacked: 'bars', order: 1, names: 1, labels: 1, errors: 1, ref: 1, axes: 1, barw: 1, alpha: 1, legend: 1, panels: 1, points: 1 },
  scatter: { x: 'X axis', y: 'Y values', group: 1, errors: 1, trend: 'linear', y2: 1, labelcol: 1, names: 1, ref: 1, axes: 1, logx: 1, alpha: 1, rot: 1, legend: 1, panels: 1, fit: 1, density: 1 },
  hist: { y: 'Column', group: 1, bins: 1, labels: 1, axes: 1, alpha: 1, rot: 1, legend: 1, panels: 1, density: 1 },
  box: { y: 'Columns', group: 1, order: 1, names: 1, axes: 1, rot: 1, legend: 1, panels: 1, points: 1, fit: 1 },
  pie: { x: 'Slice labels', y: 'Values', ysingle: 1, agg: 1, by: 1, totals: 1, top: 1, sort: 1, order: 1, labels: 1, legend: 1 },
  heatmap: { y: 'Columns (none ticked: all number columns)', yopt: 1 },
};
// A heatmap of the values themselves, and one row drawn across many columns, offer other settings than their kind.
const HEAT_MATRIX = { x: 'Row labels (optional)', y: 'Columns', yopt: 1 };
const LINE_ROW = { x: 'Row labels (optional, used for several rows)', y: 'Columns across', axes: 1, logx: 1, marker: 1, linestyle: 1, rot: 1, legend: 1, fit: 1 };
const AGGS = [[null, 'Nothing (every row)'], ['sum', 'Sum'], ['mean', 'Average'], ['median', 'Median'], ['count', 'Count'], ['min', 'Minimum'], ['max', 'Maximum']];
const BY = [[null, 'Each date'], ['day', 'Day'], ['week', 'Week'], ['month', 'Month'], ['quarter', 'Quarter'], ['year', 'Year'], ['weekday', 'Weekday']];
const ERRORS = [[null, 'None'], ['sem', 'Standard error'], ['std', 'Standard deviation'], ['ci95', '95% confidence'], ['minmax', 'Lowest to highest'], ['percent', 'Percent of the value'], ['column', 'From a column']];
const LABEL_FORMATS = [['auto', 'Automatic'], ['0', '1'], ['0.0', '1.0'], ['0.00', '1.00'], ['1,234', '1,234'], ['percent', 'Percent']];
const NUMBER_FORMATS = [['auto', 'Automatic'], ['1,234', '1,234'], ['1.2k', '1.2k'], ['percent', 'Percent'], ['$', '$ amount']];
const STACKS = [[false, 'Side by side'], [true, 'Stacked'], ['percent', 'Stacked to 100%']];
const SORTS = [[null, 'As in the data'], ['value_desc', 'Largest first'], ['value_asc', 'Smallest first'], ['label', 'By name']];
const GRIDS = [[null, 'Automatic'], ['y', 'Horizontal lines'], ['x', 'Vertical lines'], ['both', 'Both'], ['none', 'None']];
const LEGENDS = [['auto', 'Automatic'], ['right', 'Right'], ['top', 'Top'], ['bottom', 'Bottom'], ['inside', 'Inside the chart'], ['none', 'Hidden']];
const PALETTES = [['default', 'Standard'], ['blue', 'Blues'], ['grey', 'Greys'], ['pandas', 'pandas']];
const STYLES = [['solid', 'Solid'], ['dashed', 'Dashed'], ['dotted', 'Dotted']];
const ROTS = [[null, 'Automatic'], [0, 'Straight'], [45, 'Slanted'], [90, 'Upright']];
const SCALES = [['linear', 'Linear'], ['log', 'Logarithmic'], ['symlog', 'Logarithmic with negative values']];
const ALIGNS = [['center', 'Centred'], ['left', 'Left']];
const PANELS = [['none', 'One picture'], ['columns', 'One panel for each value column'], ['by', 'One panel for each value of a column']];
const SHARES = [[null, 'Automatic'], ['both', 'Both axes'], ['x', 'The X axis'], ['y', 'The Y axis'], ['none', 'None: each panel has its own']];

const PICT = {
  line: () => [svg('polyline', { points: '3,19 13,10 23,15 37,4', fill: 'none' })],
  bar: () => [[4, 12], [13, 6], [22, 14], [31, 9]].map(([x, y]) => svg('rect', { x, y, width: 6, height: 21 - y, class: 'f' })),
  barh: () => [[3, 30], [9, 20], [15, 34], [21, 12]].map(([y, w]) => svg('rect', { x: 3, y, width: w, height: 4, class: 'f' })),
  area: () => [svg('path', { d: 'M3 20 L3 14 L13 8 L23 13 L37 4 L37 20 Z', class: 'f' })],
  scatter: () => [[6, 16], [11, 11], [16, 14], [21, 7], [26, 10], [32, 4], [8, 8]].map(([cx, cy]) => svg('circle', { cx, cy, r: 1.8, class: 'f' })),
  hist: () => [[3, 15], [9, 9], [15, 3], [21, 6], [27, 12], [33, 17]].map(([x, y]) => svg('rect', { x, y, width: 6, height: 21 - y, class: 'f' })),
  box: () => [svg('path', { d: 'M12 3v4 M12 15v4 M8 3h8 M8 19h8 M8 7h8v8H8z M8 11h8 M28 6v3 M28 17v3 M24 6h8 M24 20h8 M24 9h8v8h-8z M24 13h8', fill: 'none' })],
  pie: () => [svg('circle', { cx: 20, cy: 11, r: 9, fill: 'none' }), svg('path', { d: 'M20 11 L20 2 A9 9 0 0 1 28.6 14 Z', class: 'f' })],
  heatmap: () => [0, 1, 2].flatMap((r) => [0, 1, 2].map((c) => svg('rect', { x: 8 + c * 8, y: 1 + r * 7, width: 7, height: 6, class: 'f', opacity: [0.25, 0.9, 0.5, 0.7, 0.3, 1, 0.45, 0.8, 0.2][r * 3 + c] }))),
};
function pictogram(kind) {
  return svg('svg', { class: 'pict', width: 40, height: 22, viewBox: '0 0 40 22', 'aria-hidden': 'true' }, ...PICT[kind]());
}

// Kinds whose panels can still be split by a group (the engine draws the same colours in every panel).
const GROUP_PANELS = ['line', 'area', 'bar', 'barh'];
const isNum = (cols, c) => cols[c]?.kind === 'number';
const isDate = (cols, c) => cols[c]?.kind === 'date';

// A sensible period for a date column from the span of its data.
function smartBy(c) {
  const p = ctx.grid?.profile(c);
  const a = Date.parse(p?.min), b = Date.parse(p?.max);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 'month';
  const days = (b - a) / 864e5;
  return days >= 1460 ? 'year' : days >= 150 ? 'month' : days >= 21 ? 'week' : 'day';
}

// Switching type keeps what still makes sense and picks columns for the rest, so there is always a picture.
// The columns the person selected when the dialog opened. Switching type never replaces them.
let locked = new Set();

// A sentence when the chosen type cannot use the selected columns; null when it can.
function cannot(kind, v, sheet) {
  const cols = sheet.columns;
  if (kind === 'scatter' && v.x != null && locked.has(v.x) && !isNum(cols, v.x)) return `A scatter chart needs numbers on the X axis, and ${cols[v.x].label} is not a number column. Try Line or Bar.`;
  return null;
}

function fit(kind, v, sheet) {
  const cols = sheet.columns;
  const all = cols.map((_, i) => i);
  const nums = all.filter((c) => cols[c].kind === 'number');
  const dates = all.filter((c) => cols[c].kind === 'date');
  const uniq = (c) => ctx.grid?.profile(c)?.unique;
  const cats = all.filter((c) => ['category', 'bool'].includes(cols[c].kind) || (cols[c].kind === 'text' && !(uniq(c) > 60)));
  const o = { ...v, y: [...v.y] };
  const keepY = () => { o.y = o.y.filter((c) => isNum(cols, c)); };
  const firstNumNot = (not) => nums.find((c) => !not.includes(c));
  switch (kind) {
    case 'line': case 'area':
      if (!(o.x != null && (['date', 'number'].includes(cols[o.x]?.kind) || timeLike(o.x) || (locked.has(o.x) && cols[o.x].kind !== 'bool')))) o.x = dates[0] ?? firstNumNot(o.y) ?? null;
      keepY(); if (!o.y.length) { const n = firstNumNot([o.x]); if (n != null) o.y = [n]; }
      if (!o.y.length) o.agg = 'count'; else if (o.agg === 'count' && nums.length) o.agg = null;
      break;
    case 'bar': case 'barh':
      if (o.x == null || !(cats.includes(o.x) || locked.has(o.x))) o.x = cats[0] ?? dates[0] ?? all.find((c) => cols[c].kind !== 'number') ?? 0;
      keepY();
      // Something is combined only when the x values repeat; if each occurs once there is nothing to add up.
      if (!o.y.length) { const n = firstNumNot([o.x]); if (n != null) { o.y = [n]; o.agg = o.agg && o.agg !== 'count' ? o.agg : repeats(o.x) ? 'sum' : null; } else o.agg = 'count'; }
      else if (!o.agg || o.agg === 'count') o.agg = repeats(o.x) ? 'sum' : null;
      if (o.top == null && uniq(o.x) > 60) o.top = 20;
      break;
    case 'scatter':
      if (!isNum(cols, o.x)) o.x = nums[0] ?? null;
      keepY(); o.y = o.y.filter((c) => c !== o.x);
      if (!o.y.length) { const n = firstNumNot([o.x]); o.y = n != null ? [n] : nums.slice(0, 1); }
      o.agg = null;
      break;
    case 'hist': keepY(); o.y = o.y.length ? o.y.slice(0, 1) : nums.slice(0, 1); o.agg = null; break;
    case 'box': keepY(); if (!o.y.length) o.y = nums.slice(0, 3); o.agg = null; break;
    case 'pie':
      if (o.x == null || !(cats.includes(o.x) || locked.has(o.x))) o.x = cats[0] ?? all.find((c) => cols[c].kind !== 'number') ?? 0;
      keepY(); o.y = o.y.slice(0, 1);
      if (o.y.length) { if (!o.agg || o.agg === 'count') o.agg = repeats(o.x) ? 'sum' : null; } else o.agg = 'count';
      if (o.top == null && uniq(o.x) > 12) o.top = 8;
      break;
    case 'heatmap': o.matrix = nums.length > 50; if (o.matrix) { o.y = []; o.x = null; } else { keepY(); if (o.y.length < 2) o.y = []; } break; // none ticked: all number columns
    default: break;
  }
  if (kind !== 'line') o.rowMode = false;
  if (kind !== 'heatmap') o.matrix = false;
  if (kind !== 'bar' && kind !== 'barh' && kind !== 'pie') o.top = null;
  // A date axis: bars and slices by period; a line keeps every date unless a period was chosen.
  if (!USE[kind]?.x || !isDate(cols, o.x)) o.x_by = null;
  else if (kind === 'bar' || kind === 'barh' || kind === 'pie') o.x_by = o.x_by ?? smartBy(o.x);
  if (o.x_by && !o.agg && USE[kind]?.agg) o.agg = 'sum';
  // Settings that do not fit the new kind are dropped, so they cannot come back as a surprise.
  const u = USE[kind] || {};
  if (!u.errors) { o.errors = null; o.error_cols = []; }
  if (!u.labels) o.labels = false;
  if (!u.points) o.points = false;
  if (!u.density) o.density = false;
  if (!u.fit) o.fit = null;
  if (!u.y2) { o.y2 = []; o.scale_y2 = 'linear'; }
  if (!u.gaps) o.gaps = 'connect';
  if (!u.order) { o.order = []; o.orderOn = false; }
  if (!u.labelcol) o.label_col = null;
  if (u.stacked !== 'bars') { if (o.stacked === 'percent') o.stacked = true; }
  if (kind !== 'barh' || !o.stacked) o.diverging = false;
  if (!u.totals) o.skip_totals = false;
  if (!u.panels) o.panelMode = 'none';
  // A straight line through a scatter is not a moving average on a line: a trend that is not of this kind is dropped, not converted.
  if (!u.trend || (o.trend && o.trend !== u.trend)) { o.trend = null; o.trend_window = null; }
  if (kind === 'scatter' && o.errors && !['percent', 'column'].includes(o.errors)) o.errors = null;
  o.kind = kind;
  return o;
}

// A column whose loaded rows only go up (a time axis), judged from the rows the grid already holds.
function rises(c) {
  const g = ctx.grid; if (!g) return false;
  let prev = -Infinity, n = 0;
  for (let r = 0; r < 400; r++) {
    const v = g.getCell(r, c);
    if (v === undefined) break;
    if (v === null) continue;
    if (typeof v !== 'number' || !(v > prev)) return false;
    prev = v; n++;
  }
  return n >= 3;
}

// A text column that holds times ("2026-07-31 15:00:48.05"): at least 80% of what is in it looks like a date or a time.
const TIME_RE = [
  /^\d{4}-\d{1,2}-\d{1,2}([ T]\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?)?(Z|[+-]\d{2}:?\d{2})?$/,
  /^\d{4}\/\d{1,2}\/\d{1,2}([ T]\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?)?$/,
  /^\d{1,2}[./]\d{1,2}[./]\d{2,4}([ T]\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?)?$/,
  /^\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?$/,
];
export const looksTime = (v) => typeof v === 'string' && TIME_RE.some((re) => re.test(v.trim()));
// Counts over the loaded rows of a column: how many look like a time, how many are blank, how many are anything else. null when rows are missing.
function timeCounts(c, limit = 5000) {
  const g = ctx.grid; if (!g || !g.info) return null;
  const n = Math.min(g.info.rows, limit);
  let time = 0, blank = 0, other = 0, seen = 0;
  for (let r = 0; r < n; r++) {
    const v = g.getCell(r, c);
    if (v === undefined) { if (g.info.rows <= limit) return null; continue; }
    seen++;
    if (v === null || v === '') blank++; else if (looksTime(v)) time++; else other++;
  }
  return { time, blank, other, seen, whole: g.info.rows <= limit };
}
export function timeLike(c) {
  const col = ctx.grid?.info?.columns[c];
  if (!col || col.kind !== 'text') return false;
  const p = ctx.grid.profile(c);
  if (p && typeof p.time_like === 'boolean') return p.time_like;
  const t = timeCounts(c, 400);
  if (!t) return false;
  const nb = t.time + t.other;
  return nb >= 3 && t.time / nb >= 0.8;
}
// Do the values of an x column repeat? Only then is there something to combine.
function repeats(c) {
  const p = ctx.grid?.profile(c);
  if (p && p.unique != null && p.count != null) return p.unique < p.count;
  const g = ctx.grid; if (!g) return true;
  const seen = new Set();
  for (let r = 0; r < Math.min(400, g.info.rows); r++) {
    const v = g.getCell(r, c); if (v === undefined || v === null) continue;
    const k = typeof v === 'object' ? v.text : v;
    if (seen.has(k)) return true; seen.add(k);
  }
  return false;
}

// How many rows there are for each value of a column (about): 1 when every value occurs once.
function rowsPerValue(c) {
  const p = ctx.grid?.profile(c);
  if (p && p.unique > 0 && p.count != null) return p.count / p.unique;
  const g = ctx.grid; if (!g) return 1;
  const seen = new Set(); let n = 0;
  for (let r = 0; r < Math.min(400, g.info.rows); r++) {
    const x = g.getCell(r, c); if (x === undefined || x === null) continue;
    n++; seen.add(typeof x === 'object' ? x.text : x);
  }
  return seen.size ? n / seen.size : 1;
}

function selectedCols(sheet) {
  const cols = sheet.columns;
  const sel = ctx.selection || { c0: 0, c1: 0 };
  return (sel.cols && sel.cols.length ? sel.cols : Array.from({ length: sel.c1 - sel.c0 + 1 }, (_, n) => sel.c0 + n)).filter((c) => cols[c]).slice(0, 8);
}

function guess(sheet) {
  const cols = sheet.columns;
  const idx = selectedCols(sheet);
  const pick = (list, kind) => list.filter((c) => (Array.isArray(kind) ? kind.includes(cols[c].kind) : cols[c].kind === kind));
  const all = cols.map((_, i) => i);
  const cat = ['text', 'category', 'bool'];
  const tryPick = (list) => {
    const nums = pick(list, 'number'), dates = pick(list, 'date').concat(list.filter((c) => timeLike(c))), cats = pick(list, cat).filter((c) => !dates.includes(c));
    if (dates.length && nums.length) return { kind: 'line', x: dates[0], y: nums.slice(0, 3) };
    if (cats.length && nums.length) {
      const rep = repeats(cats[0]), u = ctx.grid?.profile(cats[0])?.unique;
      return { kind: 'bar', x: cats[0], y: [nums[0]], agg: rep ? 'sum' : null, top: u > 60 ? 20 : null };
    }
    if (nums.length >= 2) return { kind: 'scatter', x: nums[0], y: [nums[1]] };
    return null;
  };
  if (idx.length === 1) {
    const c = idx[0], k = cols[c].kind;
    if (k === 'number') {
      // one number column next to a date column, or a first column that only rises (time_s): follow it as a line
      const x = all.find((n) => n !== c && (cols[n].kind === 'date' || timeLike(n))) ?? (c !== 0 && cols[0].kind === 'number' && rises(0) ? 0 : null);
      return x != null ? { kind: 'line', x, y: [c] } : { kind: 'hist', y: [c] };
    }
    if (k === 'date' || timeLike(c)) return { kind: 'line', x: c, y: [], agg: 'count' }; // events over time: a line, not bars
    const u = ctx.grid?.profile(c)?.unique;
    return { kind: 'bar', x: c, y: [], agg: 'count', top: u > 60 ? 20 : null };
  }
  let g = idx.length > 1 && tryPick(idx);
  if (!g && idx.length > 1) { // the selection fits no chart of numbers: count what it holds rather than use other columns
    const c = idx.find((i) => cat.includes(cols[i].kind));
    if (c != null) { const u = ctx.grid?.profile(c)?.unique; g = { kind: 'bar', x: c, y: [], agg: 'count', top: u > 60 ? 20 : null }; }
  }
  g = g || tryPick(all);
  if (g) return g;
  const n = pick(all, 'number');
  if (n.length) return { kind: 'hist', y: [n[0]] };
  return { kind: 'bar', x: 0, y: [], agg: 'count' };
}

const openGroups = { labels: false, style: false, kinds: false };
const MAIN_KINDS = ['line', 'bar', 'barh', 'area', 'scatter', 'pie'];

// Rows chosen on the sheet: whole rows, or cells in up to 20 rows across many columns. Then the chart is of the rows.
function rowSelection(sheet) {
  const sel = ctx.selection, g = ctx.grid;
  if (!sel || !sel.ranges || !g) return null;
  const cols = sheet.columns, last = cols.length - 1;
  const numbers = cols.filter((c) => c.kind === 'number').length;
  if (numbers < 20) return null;
  const rows = new Set();
  for (const x of sel.ranges) for (let r = x.r0; r <= x.r1 && rows.size <= 5000; r++) rows.add(r);
  const whole = sel.ranges.every((x) => x.c0 === 0 && x.c1 >= last);
  const wide = sel.cols && sel.cols.length >= Math.min(20, cols.length);
  const all = Math.max(sheet.rows ?? 0, g.rows);
  if (!rows.size || (all > 20 && rows.size >= all)) return null; // everything selected: not a chart of rows
  if (!whole && !(wide && rows.size <= 20)) return null;
  return [...rows].sort((a, b) => a - b);
}

export function openChartDialog(opts = {}) {
  const editing = opts.chart || null;
  const sheet = editing ? ctx.state.sheets.find((s) => s.name === editing.params.sheet) || sheetInfo() : sheetInfo();
  if (!sheet || !sheet.columns.length) return;
  const cols = sheet.columns;
  const rowsOpt = !editing && !opts.preset ? opts.rows || rowSelection(sheet) : null;
  const numberCols = sheet.columns.map((c, i) => (c.kind === 'number' ? i : -1)).filter((i) => i >= 0);
  const g = editing ? editing.params : rowsOpt ? { kind: 'line', row: rowsOpt, y: numberCols, x_row: ctx.grid?.xRow() ?? null } : opts.preset || guess(sheet);
  const m = modal({ title: editing ? 'Edit chart' : 'Chart', width: 1080, className: 'wide', help: () => 'chart_' + v.kind });
  const text = (x) => (x == null ? '' : String(x));
  const legendOf = (l) => (l === false ? 'none' : l === true || l == null ? 'auto' : l);
  const v = {
    kind: g.kind, x: g.x ?? null, x_by: g.x_by ?? null, y: g.y ?? [], group: g.group ?? null, agg: g.agg ?? null, top: g.top ?? null, stacked: g.stacked ?? false, bins: g.bins ?? null,
    order: g.order ?? [], orderOn: !!(g.order && g.order.length), orderCol: null, diverging: !!g.diverging, label_col: g.label_col ?? null, series_names: { ...(g.series_names || {}) },
    labels: !!g.labels, label_format: g.label_format ?? 'auto',
    errors: g.errors ?? null, error_value: g.error_value ?? 5, error_cols: g.error_cols ?? [],
    title: text(g.title), title_hide: g.title === '', subtitle: text(g.subtitle), subtitle_hide: false, xlabel: text(g.xlabel), xlabel_hide: g.xlabel === '', ylabel: text(g.ylabel), ylabel_hide: g.ylabel === '',
    title_align: g.title_align ?? 'center', font_size: g.font_size ?? null, width: g.width ?? null, height: g.height ?? null,
    colors: (g.colors || []).join(', '), palette: g.palette ?? 'default',
    xmin: text(g.xmin), xmax: text(g.xmax), ymin: text(g.ymin), ymax: text(g.ymax), scale_x: g.scale_x ?? (g.log_x ? 'log' : 'linear'), scale_y: g.scale_y ?? (g.log_y ? 'log' : 'linear'), scale_color: g.scale_color ?? 'linear',
    sort: g.sort ?? null, grid: g.grid ?? null, legend: legendOf(g.legend), trend: g.trend ?? null, trend_window: g.trend_window ?? null,
    ref_line: g.ref_line == null ? '' : String(g.ref_line), ref_label: text(g.ref_label),
    marker: !!g.marker, line_width: g.line_width ?? null, line_style: g.line_style ?? 'solid', bar_width: g.bar_width ?? null, alpha: g.alpha ?? null,
    x_rotation: g.x_rotation ?? null, number_format: g.number_format ?? 'auto',
    matrix: !!g.matrix, rowMode: g.row != null, rows: g.row == null ? [] : [].concat(g.row),
    points: !!g.points, density: !!g.density, fit: g.fit ?? null, share: g.share ?? null, sample: null,
    panelMode: g.panels === 'columns' ? 'columns' : g.panels != null && g.panels !== false ? 'by' : 'none', panelCol: typeof g.panels === 'number' ? g.panels : null,
    y2: g.y2 ?? [], scale_y2: g.scale_y2 ?? 'linear', gaps: g.gaps ?? 'connect', skip_totals: !!g.skip_totals,
    fromFile: !!g.from_file, xRow: g.x_row ?? null, part: g.part ?? null, parts: [], rowNames: {}, axisX: '', axisY: '', detected: null, axisWhy: '', axisSure: true, axisName: '', holdY: false, heat: g.kind === 'heatmap' && g.row != null,
  };
  if (g.row != null && g.kind === 'heatmap') v.kind = 'line';
  const startsAsRows = !editing && !opts.preset && !!rowsOpt;
  const loadedN = ctx.grid ? ctx.grid.loadedRows : sheet.rows;
  if (v.rowMode && v.rows.some((r) => r >= loadedN)) v.fromFile = true;   // a row that is only on disk is read from the file
  let axisPending = startsAsRows;
  // Only columns the person picked on purpose are locked: several columns, or a whole column; one cell says nothing.
  const sel0 = ctx.selection, picked = selectedCols(sheet);
  const deliberate = picked.length > 1 || (!!sel0 && sel0.r0 === 0 && sel0.r1 >= (sheet.rows ?? 1) - 1 && sheet.rows > 1);
  locked = new Set(editing || opts.preset || rowsOpt || !deliberate ? [] : picked);
  if (!editing && !opts.preset && !rowsOpt) Object.assign(v, fit(v.kind, v, sheet));
  const facts = { gaps: false, totals: false };   // what the engine's sentence says about the data
  const use0 = () => useOf();
  const useOf = (k = v.kind) => (k === 'heatmap' && v.matrix ? HEAT_MATRIX : k === 'line' && v.rowMode ? LINE_ROW : USE[k]);

  // A logarithmic X axis only where x holds numbers: a number column, or the positions of a row.
  const canLogX = () => !!useOf().logx && (v.rowMode ? v.xRow != null : isNum(cols, v.x));
  const heatNow = () => v.kind === 'heatmap' || (v.rowMode && v.heat && drawnRows().length >= 2);
  const scaleKey = () => (heatNow() ? 'scale_color' : 'scale_y');
  const toggleScale = (key) => { v[key] = v[key] === 'linear' ? 'log' : 'linear'; rebuildOptions(); changed.flush(); };
  const opts_ = h('div', { class: 'chart-opts' });
  const img = h('img', { class: 'chart-prev', alt: 'Chart preview' });
  const msg = h('div', { class: 'chart-msg' });
  const progress = h('div', { class: 'chart-progress', hidden: true, role: 'status' });
  const stage = h('div', { class: 'chart-stage' }, img, msg);
  const says = h('div', { class: 'chart-says', 'aria-live': 'polite' });
  const logHint = h('div', { class: 'chart-says log-hint', 'aria-live': 'polite' });
  const sampleLine = h('div', { class: 'chart-says log-hint', 'aria-live': 'polite' });
  const dateHint = h('div', { class: 'chart-says log-hint date-hint', 'aria-live': 'polite' });
  const partialBox = h('div', { class: 'chart-says log-hint partial', 'aria-live': 'polite' });
  const codeBox = h('div', { class: 'chart-code' });
  const err = errorBox();
  // The quick buttons give a white picture; size, ratio and background are in the Export window.
  const saved = async () => {
    if (!img.src) return null;
    try { return await pictureAs('white', img.src, (extra) => call('chart_preview', { params: params(), ...extra })); } catch (e) { toast.error(e.message); return null; }
  };
  const darkNote = h('div', { class: 'chart-hint dark-note', text: 'Saved and copied pictures have a white background.' });
  const exportIt = () => {
    let p; try { p = params(); } catch (e) { toast.error(e.message); return; }
    openExportDialog({ params: p, label: p.title || 'chart', nowRatio: (v.width || 8) / (v.height || 4.5),
      useSize: ({ width, height }) => { v.width = width; v.height = height; rebuildOptions(); changed(); } });
  };
  const tools = h('div', { class: 'chart-tools' },
    h('span', { class: 'chart-hint', text: 'Click the title or an axis label on the picture to type there.' }),
    h('span', { class: 'grow' }),
    (() => { // one button: the pictures are the same as the ones of a chart in the steps panel
      const btn = h('button', { class: 'btn small', type: 'button', 'aria-haspopup': 'menu', onClick: () => showMenu([
        { label: 'Export picture...', sub: 'size, ratio, background', action: () => exportIt() },
        { sep: true },
        { label: 'Download PNG', action: async () => { const s = await saved(); if (s) downloadUrl('chart.png', s); } },
        { label: 'Copy picture', action: async () => { const s = await saved(); if (s) copyPicture(s); } },
      ], { anchor: btn }) }, icon('download', 12), ' Picture', icon('chevron', 10));
      return btn;
    })());
  m.body.classList.add('chart-body');
  const quick = h('div', { class: 'quick', role: 'group', 'aria-label': 'Quick settings' });
  m.body.append(opts_, h('div', { class: 'chart-right' }, stage, says, logHint, dateHint, sampleLine, partialBox, progress, darkNote, quick, tools, h('div', { class: 'pv-title', text: 'Code' }), codeBox, err));

  // ---- small controls. Every control carries data-key so the focus survives a rebuild.
  const tipOf = (label) => (HELP['chart:' + label] ? 'chart:' + label : null);
  const field = (label, el, help) => h('div', { class: 'field', 'data-help': tipOf(label) }, h('label', { class: 'flabel', text: label }), el, help ? h('div', { class: 'fhelp', text: help }) : null);
  const row = (...els) => h('div', { class: 'frow' }, ...els);
  const tag = (el, key) => { el.dataset.key = key; return el; };

  const choice = (key, options, { rebuild, label, after } = {}) => {
    const el = h('select', { 'aria-label': label || key });
    options.forEach(([, text_], i) => el.append(h('option', { value: String(i), text: text_ })));
    el.selectedIndex = Math.max(0, options.findIndex((o) => o[0] === v[key]));
    el.addEventListener('change', () => { v[key] = options[el.selectedIndex][0]; after?.(); if (rebuild) rebuildOptions(key); changed(); });
    return tag(el, key);
  };
  const colChoice = (key, list, { optional, none = '(none)', after } = {}) => {
    if (list.length > MANY) { // a very wide sheet: a searched list
      if (!optional && v[key] == null && list.length) v[key] = list[0];
      const items = list.map((i) => ({ value: i, label: cols[i].label }));
      if (v[key] != null && !list.includes(v[key])) items.unshift({ value: v[key], label: cols[v[key]]?.label ?? '?' });
      const big = bigSelect({ items, value: v[key], none: optional ? none : undefined, label: key });
      big.addEventListener('change', () => { v[key] = big.value === '' ? null : +big.value; after?.(); rebuildOptions(key); changed(); });
      return tag(big, key);
    }
    const el = h('select', { 'aria-label': key });
    if (optional) el.append(h('option', { value: '', text: none }));
    for (const i of list) el.append(h('option', { value: String(i), text: cols[i].label, 'data-kind': cols[i].kind }));
    if (v[key] != null && !list.includes(v[key])) el.append(h('option', { value: String(v[key]), text: cols[v[key]]?.label ?? '?' }));
    if (!optional && v[key] == null && list.length) v[key] = list[0];
    el.value = v[key] == null ? '' : String(v[key]);
    el.addEventListener('change', () => { v[key] = el.value === '' ? null : +el.value; after?.(); rebuildOptions(key); changed(); });
    return tag(el, key);
  };
  const input = (key, placeholder, { numeric, rebuild, cls } = {}) => {
    const el = h('input', { type: 'text', value: v[key] ?? '', placeholder, spellcheck: false, 'aria-label': key, class: cls || null });
    if (numeric) el.inputMode = 'decimal';
    el.addEventListener('input', () => {
      if (numeric === 'int') v[key] = el.value.trim() === '' ? null : Math.max(1, parseInt(el.value, 10) || 1);
      else if (numeric) { const n = parseFloat(el.value); v[key] = el.value.trim() === '' ? null : Number.isFinite(n) ? n : v[key]; }
      else v[key] = el.value;
      if (rebuild) rebuildOptions(); changed();
    });
    return tag(el, key);
  };
  const check = (key, label, { rebuild, after } = {}) => {
    const el = h('input', { type: 'checkbox', checked: !!v[key] });
    el.addEventListener('change', () => { v[key] = el.checked; after?.(); if (rebuild) rebuildOptions(key); changed(); });
    tag(el, key);
    return h('label', { class: 'check', 'data-help': tipOf(label) }, el, h('span', { text: label }));
  };
  // A text at full width. The small x in the field switches the text off ("none"); typing brings it back.
  const textOrHide = (key, label, placeholder) => {
    const inp = input(key, placeholder);
    const x = h('button', { type: 'button', class: 'field-x', title: `Leave out the ${label.toLowerCase()}`, 'aria-label': `Leave out the ${label.toLowerCase()}` }, icon('close', 10));
    const paint = () => { inp.placeholder = v[key + '_hide'] ? 'None. Type to add one' : placeholder; inp.classList.toggle('off', v[key + '_hide']); x.hidden = v[key + '_hide'] || (v[key] === '' && placeholder === 'None'); };
    inp.addEventListener('input', () => { v[key + '_hide'] = false; paint(); });
    x.addEventListener('click', () => { v[key] = ''; inp.value = ''; v[key + '_hide'] = true; paint(); changed(); inp.focus(); });
    paint();
    return h('div', { class: 'field' }, h('label', { class: 'flabel', text: label }), h('div', { class: 'field-wrap' }, inp, x));
  };

  function group(id, title, kids) {
    const body = kids.filter(Boolean);
    const d = h('details', { class: 'cgroup', open: id === 'data' || openGroups[id] }, h('summary', { text: title }), h('div', { class: 'cgroup-body' }, ...body));
    d.dataset.group = id;
    d.addEventListener('toggle', () => { if (id !== 'data') openGroups[id] = d.open; });
    return d;
  }

  const numericCols = () => cols.map((_, i) => i).filter((i) => isNum(cols, i));
  const allCols = () => cols.map((_, i) => i);
  const catCols = () => cols.map((_, i) => i).filter((i) => cols[i].kind !== 'number');
  // A split can also be by a number that holds only a few different values (a year, a class 0/1, a rating)
  const splitCols = () => cols.map((_, i) => i).filter((i) => cols[i].kind !== 'number' || i === v.group || (ctx.grid?.profile(i)?.unique ?? 99) <= 12);
  const xCols = (kind) => (kind === 'scatter' ? numericCols() : kind === 'line' || kind === 'area' ? allCols().filter((i) => cols[i].kind !== 'bool') : allCols());
  const valueCols = () => (v.agg === 'count' ? allCols() : numericCols());

  // The order of the categories (or of the groups, when there is a split) by hand: a short list that moves up and down.
  const orderCache = new Map();
  const orderColumn = () => {
    const c = v.group != null && useOf().group && (v.panelMode === 'none' || GROUP_PANELS.includes(v.kind)) ? v.group : useOf().x ? v.x : null;
    return c != null && !(isDate(cols, c) && !(c === v.group)) && !(c === v.x && v.x_by) ? c : null;
  };
  function orderField() {
    const slot = h('div', { class: 'slot' });
    const c = orderColumn();
    if (c == null) return slot;
    const on = h('input', { type: 'checkbox', checked: v.orderOn });
    const box = h('div', { class: 'order-box' });
    const paint = (items) => {
      clear(box);
      if (!items) return;
      if (items.tooMany) { box.append(h('div', { class: 'fhelp', text: `${items.tooMany.toLocaleString('en-US')} different values: too many to put in order by hand. "Show top" or "Order" above do it.` })); return; }
      const move = (i, d) => { const j = i + d; if (j < 0 || j >= v.order.length) return; [v.order[i], v.order[j]] = [v.order[j], v.order[i]]; paint(items); changed(); };
      let drag = -1;
      v.order.forEach((val, i) => {
        const item = items.byValue.get(val);
        const li = h('div', { class: 'order-item', draggable: 'true', title: 'Drag to move' },
          h('span', { class: 'order-text', text: item ? item.text : String(val) }),
          h('button', { type: 'button', class: 'order-btn', 'aria-label': `Move ${item ? item.text : val} up`, disabled: i === 0, onClick: () => move(i, -1) }, icon('chevron', 10)),
          h('button', { type: 'button', class: 'order-btn down', 'aria-label': `Move ${item ? item.text : val} down`, disabled: i === v.order.length - 1, onClick: () => move(i, 1) }, icon('chevron', 10)));
        li.addEventListener('dragstart', (e) => { drag = i; e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', String(i)); } catch { /* old browsers */ } });
        li.addEventListener('dragover', (e) => { if (drag >= 0) e.preventDefault(); });
        li.addEventListener('drop', (e) => { e.preventDefault(); if (drag < 0 || drag === i) return; const [x] = v.order.splice(drag, 1); v.order.splice(i, 0, x); drag = -1; paint(items); changed(); });
        box.append(li);
      });
    };
    const load = async () => {
      let items = orderCache.get(c);
      if (!items) {
        const r = await call('unique', { sheet: sheet.name, col: c, limit: 40 });
        const list = (r.values || []).filter((x) => x.value === null || typeof x.value !== 'object');
        items = r.distinct > 40 ? { tooMany: r.distinct } : { byValue: new Map(list.map((x) => [x.value, { text: x.text }])), values: list.map((x) => x.value), seen: firstSeen(c, list.map((x) => x.value)) };
        orderCache.set(c, items);
      }
      if (items.tooMany) { paint(items); return; }
      let seeded = false;
      if (v.orderCol == null && v.order.length) {
        // Editing a chart that already had a saved order: preserve it and append any newly seen values.
        const saved = v.order.filter((x) => items.byValue.has(x));
        const extra = items.seen.filter((x) => !saved.includes(x));
        v.orderCol = c;
        v.order = saved.length ? [...saved, ...extra] : [...items.seen];
      } else if (v.orderCol !== c || !v.order.length) {
        v.orderCol = c; v.order = [...items.seen]; seeded = true;
      }
      paint(items);
      if (seeded) changed();
    };
    on.addEventListener('change', () => {
      v.orderOn = on.checked;
      if (on.checked) { v.sort = null; v.orderCol = null; }
      else { v.order = []; v.orderCol = null; clear(box); }
      rebuildOptions('orderOn'); changed();
    });
    tag(on, 'orderOn');
    slot.append(h('div', { class: 'field' }, h('label', { class: 'check' }, on, h('span', { text: v.group != null && c === v.group ? 'Put the groups in order by hand' : 'Put the values in order by hand' })), box));
    if (v.orderOn) load().catch((e) => toast.error(e.message));
    return slot;
  }
  // The values in the order they first appear in the rows that are loaded; the others after them.
  function firstSeen(c, values) {
    const g = ctx.grid, key = (x) => (typeof x === 'object' && x ? x.text : x), want = new Set(values), out = [];
    if (g) for (let r = 0; r < Math.min(g.info?.rows ?? 0, 5000) && out.length < want.size; r++) {
      const x = g.getCell(r, c); if (x === undefined || x === null) continue;
      const k = key(x); if (want.has(k) && !out.includes(k)) out.push(k);
    }
    return out.concat(values.filter((x) => !out.includes(x)));
  }
  // Names for the series in the legend: the column's own name is shown until something is typed.
  function namesField() {
    const wrap = h('div', { class: 'sub' }, h('label', { class: 'flabel', text: v.y.length === 1 ? 'Name of the series' : 'Names in the legend' }));
    for (const c of v.y) {
      const label = cols[c]?.label ?? String(c);
      const el = h('input', { type: 'text', value: v.series_names[label] ?? '', placeholder: label, spellcheck: false, 'aria-label': 'Name of ' + label });
      el.addEventListener('input', () => { v.series_names[label] = el.value; changed(); });
      wrap.append(el);
    }
    return wrap;
  }

  // A choice the new kind cannot use is left out; the person is told which, never left to find out from the picture.
  function sayDropped(before, kind) {
    const gone = [];
    const was = (k) => (Array.isArray(before[k]) ? before[k].length > 0 : !!before[k]);
    const is = (k) => (Array.isArray(v[k]) ? v[k].length > 0 : !!v[k]);
    if (before.group != null && v.panelMode !== 'none' && !GROUP_PANELS.includes(kind)) { v.group = null; gone.push('the split by ' + (cols[before.group]?.label ?? 'a column')); }
    else if (before.group != null && !USE[kind]?.group) gone.push('the split by ' + (cols[before.group]?.label ?? 'a column'));
    for (const [k, label] of [['errors', 'error bars'], ['trend', 'the trend line'], ['y2', 'the second axis'], ['points', 'the dots'], ['labels', 'the numbers on the chart'], ['stacked', 'stacking'], ['density', 'the hexagons'], ['skip_totals', 'leaving out totals'], ['label_col', 'the point labels'], ['order', 'the order of the values']]) {
      if (was(k) && !is(k)) gone.push(label);
    }
    if (before.panelMode !== 'none' && v.panelMode === 'none') gone.push('the panels');
    if (gone.length) toast.info(`A ${KINDS.find((x) => x[0] === kind)?.[1].toLowerCase()} has no place for ${gone.join(', ')}; ${gone.length > 1 ? 'they are' : 'it is'} left out.`, 7000);
  }

  // The second axis: one more column against its own scale. Drawn again whenever the Values change, so it never offers a column that is already drawn.
  let y2Slot = null;
  function paintY2() {
    if (!y2Slot) return;
    clear(y2Slot);
    if (v.y2.some((c) => v.y.includes(c))) {
      toast.info(`${cols[v.y2.find((c) => v.y.includes(c))]?.label ?? 'That column'} is now drawn on the left axis, so it left the second axis.`);
      v.y2 = v.y2.filter((c) => !v.y.includes(c));
    }
    if (!v.y2.length) v.scale_y2 = 'linear';
    if (v.x == null || !v.y.length) return;
    const free = numericCols().filter((i) => !v.y.includes(i));
    let sec;
    if (free.length > MANY) {   // thousands of columns: the searched list
      sec = bigSelect({ items: free.map((i) => ({ value: i, label: cols[i].label })), value: v.y2[0], none: '(none)', label: 'Second axis (right)' });
      if (v.y2.length && !free.includes(v.y2[0])) sec.value = '';
    } else {
      sec = h('select', { 'aria-label': 'Second axis (right)' }, h('option', { value: '', text: '(none)' }),
        ...free.map((i) => h('option', { value: String(i), text: cols[i].label, 'data-kind': cols[i].kind })));
      sec.value = v.y2.length ? String(v.y2[0]) : '';
    }
    sec.addEventListener('change', () => { v.y2 = sec.value === '' ? [] : [+sec.value]; if (!v.y2.length) v.scale_y2 = 'linear'; paintY2(); changed(); });
    y2Slot.append(field('Second axis (right)', sec, v.y2.length ? null : 'Draw one more column against its own scale on the right.'));
    if (v.y2.length) y2Slot.append(field('Right axis scale', choice('scale_y2', SCALES, { label: 'Right axis scale' })));
  }

  function buildOptions() {
    clear(opts_);
    const use = useOf();
    const kindBox = h('div', { class: 'kinds', role: 'radiogroup', 'aria-label': 'Chart type' });
    const extraKinds = KINDS.filter(([k]) => !MAIN_KINDS.includes(k));
    const inExtra = extraKinds.some(([k]) => k === v.kind);
    const showExtra = openGroups.kinds || inExtra;
    for (const [k, label] of KINDS) {
      if (!showExtra && !MAIN_KINDS.includes(k)) continue;
      kindBox.append(h('button', { type: 'button', class: 'kind-btn' + (k === v.kind ? ' on' : ''), role: 'radio', 'aria-checked': String(k === v.kind), title: label, 'data-help': 'chart_' + k,
        onClick: () => { const why = cannot(k, v, sheet); if (why) { toast.info(why, 7000); return; } const before = { ...v }; Object.assign(v, fit(k, v, sheet)); sayDropped(before, k); rebuildOptions(); changed.flush(); m.el.querySelector('.help-q')?.refresh?.(); } }, pictogram(k), h('span', { text: label })));
    }
    const data = [kindBox];
    const moreItems = []; // Panels, Combine rows by, Second axis, One row across columns: they wait in More options
    if (!inExtra) data.push(h('button', { type: 'button', class: 'link more-types', 'data-key': 'more-types', 'aria-expanded': String(showExtra), onClick: () => { openGroups.kinds = !showExtra; rebuildOptions('more-types'); } },
      showExtra ? 'Fewer types' : 'More types: ' + extraKinds.map(([, l]) => l.toLowerCase()).join(', ')));
    if (v.kind === 'heatmap') data.push(check('matrix', 'Show the values as a picture', { rebuild: true, after: () => { if (v.matrix) { v.y = []; v.x = null; } } }));
    if (v.kind === 'line' && (numberCols.length >= 20 || v.rowMode)) moreItems.push(check('rowMode', 'One row across columns', { rebuild: true, after: () => {
      if (!v.rowMode) return;
      v.group = null; v.agg = null; v.errors = null; v.trend = null; v.x = null;
      if (!v.rows.length) v.rows = [Math.max(0, Math.min(ctx.grid?.sel?.ar ?? 0, (sheet.rows ?? 1) - 1))];
      if (v.y.length < 2) v.y = numericCols();
      v.xRow = ctx.grid?.xRow() ?? null; loadAxis(true);
    } }));
    if (v.kind === 'line' && v.rowMode) data.push(...axisFields());
    if (use.x && !(v.rowMode && v.xRow != null)) {
      data.push(field(use.x, colChoice('x', xCols(v.kind), { optional: !['pie', 'bar', 'barh'].includes(v.kind), none: '(row number)', after: () => {
        if (!isDate(cols, v.x)) v.x_by = null; else if (['bar', 'barh', 'pie'].includes(v.kind)) v.x_by = smartBy(v.x);
      } })));
      if (use.by && isDate(cols, v.x)) {
        data.push(field('Group dates by', choice('x_by', BY, { rebuild: true, after: () => { if (v.x_by && !v.agg) v.agg = 'sum'; } })));
      }
    }
    if (use.y) {
      if (!use.ysingle && (v.kind === 'line' || v.kind === 'heatmap') && numericCols().length > 2 && v.y.length !== 1) data.push(rangeField());
      if (use.ysingle && valueCols().length > MANY) {
        const none = v.agg === 'count' || v.agg == null ? '(count rows)' : undefined;
        const big = bigSelect({ items: valueCols().map((i) => ({ value: i, label: cols[i].label })), value: v.y[0], none, label: 'Values' });
        big.addEventListener('change', () => { v.y = big.value === '' ? [] : [+big.value]; paintY2(); changed(); });
        data.push(field(use.y, big));
      } else if (use.ysingle) {
        const el = h('select', { 'aria-label': 'Values' });
        if (v.agg === 'count' || v.agg == null) el.append(h('option', { value: '', text: '(count rows)' }));
        for (const i of valueCols()) el.append(h('option', { value: String(i), text: cols[i].label, 'data-kind': cols[i].kind }));
        el.value = v.y[0] == null ? '' : String(v.y[0]);
        el.addEventListener('change', () => { v.y = el.value === '' ? [] : [+el.value]; paintY2(); changed(); });
        data.push(field(use.y, el));
      } else if (valueCols().length > MANY) {
        const sel = new Set(v.y);
        const bc = bigChecks({ items: valueCols().map((i) => ({ value: i, label: cols[i].label, kind: cols[i].kind })), selected: sel, label: use.y, onChange: () => { v.y = [...sel].sort((a, b) => a - b); paintY2(); changed(); } });
        data.push(field(use.y, bc.el));
      } else {
        const list = h('div', { class: 'check-list short', role: 'group', 'aria-label': use.y });
        const shown = valueCols();
        for (const i of shown) {
          const cb = h('input', { type: 'checkbox', checked: v.y.includes(i) });
          cb.addEventListener('change', () => { v.y = cb.checked ? [...v.y, i].sort((a, b) => a - b) : v.y.filter((x) => x !== i); paintY2(); changed(); });
          list.append(h('label', { class: 'check' }, cb, h('span', { text: cols[i].label }), h('span', { class: 'kind', text: cols[i].kind })));
        }
        if (!shown.length) list.append(h('div', { class: 'pv-hint', text: 'This sheet has no numeric columns.' }));
        data.push(field(use.y, list));
      }
    }
    if (use.group && (v.panelMode === 'none' || GROUP_PANELS.includes(v.kind))) {
      data.push(field(GROUP_LABEL[v.kind] || 'Colour by', colChoice('group', splitCols(), { optional: true }), v.panelMode !== 'none' ? 'Every panel uses the same colours.' : null));
    }
    if (use.panels) {
      const modes = PANELS.filter(([k]) => k === 'none' || (k === 'columns' ? valueCols().length >= 2 : catCols().length > 0));
      moreItems.push(field('Panels', choice('panelMode', modes, { rebuild: true, label: 'Panels', after: () => {
        if (v.panelMode !== 'none' && v.group != null && !GROUP_PANELS.includes(v.kind)) {
          toast.info(`${cols[v.group]?.label ?? 'The split'} is not used: panels of a ${KINDS.find((k) => k[0] === v.kind)?.[1].toLowerCase()} cannot be split by a group as well. Choose a line, area or bar chart to have both.`, 8000);
          v.group = null;
        }
        if (v.panelMode === 'by' && v.panelCol == null) v.panelCol = catCols().find((c) => cols[c].kind !== 'text' || !(ctx.grid?.profile(c)?.unique > 24)) ?? catCols()[0] ?? null;
      } }), v.panelMode === 'none' ? 'Several small pictures in one, side by side.' : null));
      if (v.panelMode === 'by') moreItems.push(field('Make a panel for each value of', colChoice('panelCol', catCols())));
      if (v.panelMode !== 'none') moreItems.push(field('Panels share', choice('share', SHARES, { label: 'Panels share' })));
    }
    if (use.agg) {
      const el = h('select', { 'aria-label': 'Combine rows' });
      AGGS.forEach(([, label]) => el.append(h('option', { text: label })));
      el.selectedIndex = Math.max(0, AGGS.findIndex((a) => a[0] === v.agg));
      el.addEventListener('change', () => {
        v.agg = AGGS[el.selectedIndex][0];
        if (v.agg === 'count') v.y = []; else v.y = v.y.filter((c) => isNum(cols, c));
        if (!v.agg && !['bar', 'barh', 'pie'].includes(v.kind)) v.x_by = null;
        rebuildOptions('agg'); changed();
      });
      moreItems.push(field('Combine rows by', tag(el, 'agg')));
    }
    if (use.y2 && !v.rowMode) { y2Slot = h('div', { class: 'slot' }); paintY2(); moreItems.push(y2Slot); } else y2Slot = null;
    if (use.gaps && isDate(cols, v.x) && !v.rowMode && (facts.gaps || v.gaps === 'break')) data.push(field('Dates with no rows', choice('gaps', [['connect', 'Connect the points'], ['break', 'Leave a gap']], { label: 'Dates with no rows' })));
    if (use.totals && v.x != null && (facts.totals || v.skip_totals)) data.push(check('skip_totals', 'Leave out a row or column that is a total'));
    const small = [];
    if (use.top) small.push(field('Show top', input('top', 'All', { numeric: 'int' })));
    if (use.bins) small.push(field('Number of bins', input('bins', 'Automatic', { numeric: 'int' })));
    if (use.sort && !(use.order && v.orderOn)) small.push(field('Order', choice('sort', SORTS)));
    if (small.length) data.push(row(...small));
    if (use.stacked === 'bars') {
      data.push(field('Several series', choice('stacked', STACKS, { label: 'Several series', rebuild: true, after: () => { if (!v.stacked) v.diverging = false; } })));
      if (v.kind === 'barh' && v.stacked) data.push(check('diverging', 'Centre the scale: negative values to the left'));
    } else if (use.stacked) data.push(check('stacked', 'Stack the series'));
    if (use.density && v.kind === 'hist') data.push(check('density', 'Compare the shapes: every group gets the same area (density)'));
    if (use.order) data.push(orderField());
    if (use.points) data.push(check('points', 'Show every value as a dot', { rebuild: true, after: () => {
      // the dots are the rows behind each bar, so the bar has to be a mean, median, lowest or highest of them
      if (v.points && v.kind !== 'box' && !['mean', 'median', 'min', 'max'].includes(v.agg)) { v.agg = 'mean'; if (v.y.length === 0) v.y = numericCols().slice(0, 1); }
    } }));
    if (moreItems.length) {
      const mo = moreOptions({ id: 'dialog.chart.data', children: moreItems });
      const nSet = (v.panelMode !== 'none' ? 1 : 0) + (v.y2.length ? 1 : 0) + (v.rowMode ? 1 : 0) + (v.agg && !['sum', 'count'].includes(v.agg) ? 1 : 0);
      mo.setCount(nSet);
      if (nSet) mo.reveal();
      data.push(mo.el);
    }
    opts_.append(group('data', 'Data', data));

    if (v.kind === 'heatmap') {
      opts_.append(h('p', { class: 'fhelp', text: v.matrix ? 'Each cell is a value. Leave the columns empty to show all the number columns.' : 'A heatmap shows how the numeric columns of the sheet move together.' }));
    }
    if (v.kind === 'heatmap') {
      clear(quick);
      quick.append(h('button', { type: 'button', class: 'btn small', 'aria-pressed': String(v.scale_color !== 'linear'), title: `Logarithmic colours (${hint('log-y')})`, 'data-help': 'chart:Log colours', onClick: () => toggleScale('scale_color') }, 'Log colours'));
      opts_.append(h('div', { class: 'cgroup-plain' }, field('Colours', choice('scale_color', [['linear', 'Linear'], ['log', 'Logarithmic'], ['symlog', 'Logarithmic with negative values']], { rebuild: true }))));
    }
    if (v.kind !== 'heatmap') {
      // One click for the settings people want most.
      clear(quick);
      // The ones used most are buttons; the rest are under "More" so that the row stays one calm line at any width.
      const rest = [];
      const q = (label, on, fn, title, more) => {
        if (more) { rest.push({ label, checked: !!on, action: fn, sub: null, title, help: tipOf(label) }); return; }
        quick.append(h('button', { type: 'button', class: 'btn small', 'aria-pressed': String(!!on), title: title || null, 'data-help': tipOf(label), onClick: fn }, label));
      };
      if (use.labels) q('Numbers on chart', v.labels, () => { v.labels = !v.labels; openGroups.labels = true; rebuildOptions('labels'); changed(); });
      if (use.errors) q('Error bars', v.errors, () => toggleErrors(), null, true);
      q('Title', v.title.trim() !== '' && !v.title_hide, () => { openGroups.labels = true; rebuildOptions('title'); });
      if (use.trend) q('Trend line', v.trend, () => { v.trend = v.trend ? null : use.trend; openGroups.labels = true; rebuildOptions('trend'); changed(); });
      if (use.fit && !heatNow()) q('Fit to most values', v.fit, () => { v.fit = v.fit ? null : 'most'; if (v.fit) { v.holdY = false; v.ymin = ''; v.ymax = ''; } rebuildOptions('fit'); changed(); }, 'The value axis from the 1st to the 99th percentile of the numbers, with some room: a few extreme values do not flatten the rest', true);
      if (heatNow()) q('Log colours', v.scale_color !== 'linear', () => toggleScale('scale_color'), `Logarithmic colours (${hint('log-y')})`);
      else if (use.axes) {
        q('Log Y', v.scale_y !== 'linear', () => toggleScale('scale_y'), `Logarithmic Y axis (${hint('log-y')})`, true);
        if (canLogX()) q('Log X', v.scale_x !== 'linear', () => toggleScale('scale_x'), `Logarithmic X axis (${hint('log-x')})`, true);
      }
      if (rest.length) {
        const on = rest.filter((r) => r.checked).length;
        const btn = h('button', { type: 'button', class: 'btn small more' + (on ? ' on' : ''), 'aria-haspopup': 'menu', title: rest.map((r) => r.label).join(', '), 'aria-label': on ? `More, ${on} on` : 'More',
          onClick: () => showMenu(rest, { anchor: btn }) }, 'More', icon('chevron', 10));
        quick.append(btn);
      }

      const labelsG = [];
      if (use.labels) {
        // Switched on and off with the "Numbers on chart" button above; the format only matters once it is on.
        if (v.labels) labelsG.push(h('div', { class: 'sub' }, field('Numbers on chart: format', choice('label_format', LABEL_FORMATS))));
      }
      if (use.errors && v.errors) {   // switched on in More under the picture; the kind and its size are chosen here
        const allowed = v.kind === 'scatter' ? ERRORS.filter((e) => e[0] == null || ['percent', 'column'].includes(e[0])) : ERRORS;
        const body = [field('Error bars', choice('errors', allowed, { rebuild: true, after: () => ensureErrorSetup() }))];
        if (v.errors === 'percent') body.push(field('Percent', input('error_value', '5', { numeric: true })));
        if (v.errors === 'column') {
          const ys = v.y.length ? v.y : [null];
          ys.forEach((y, i) => body.push(field(y == null ? 'Error size' : `Error size for ${cols[y]?.label}`, errorColumnChoice(i))));
        }
        if (v.errors && ['sem', 'std', 'ci95', 'minmax'].includes(v.errors) && !['mean', 'median'].includes(v.agg)) {
          body.push(h('div', { class: 'fhelp', text: 'These need the average of the rows behind each bar. Set "Combine rows by" to Average.' }));
        }
        labelsG.push(h('div', { class: 'sub' }, ...body));
      }
      if (use.labelcol) labelsG.push(field('Write beside each point', colChoice('label_col', allCols(), { optional: true, none: '(nothing)' }), v.label_col != null ? 'Up to 50 points get a label.' : null));
      labelsG.push(textOrHide('title', 'Title', 'Automatic'));
      const rareG = [];   // what most pictures do without: under More options of this group
      rareG.push(textOrHide('subtitle', 'Subtitle', 'None'));
      if (use.x || use.y) { labelsG.push(textOrHide('xlabel', 'X label', 'Automatic')); labelsG.push(textOrHide('ylabel', 'Y label', 'Automatic')); }
      if (use.trend) {
        const body = [field('Trend line', choice('trend', [[null, 'None'], [use.trend, use.trend === 'linear' ? 'Straight line (shows the formula and R²)' : 'Moving average']], { rebuild: true }))];
        if (v.trend === 'moving') body.push(field('Window (points)', input('trend_window', 'Automatic', { numeric: 'int' })));
        labelsG.push(h('div', { class: 'sub' }, ...body));
      }
      if (use.names && v.y.length && v.y.length <= 8 && !v.rowMode) rareG.push(namesField());
      if (use.ref) rareG.push(row(field('Reference line at', input('ref_line', 'A number, mean or median')), field('Its label', input('ref_label', 'Optional'))));

      const style = [];
      style.push(row(field('Colours', choice('palette', PALETTES)), field('Legend', choice('legend', LEGENDS))));
      rareG.push(field('Own colours', input('colors', '#257de0, #f47230, ...'), 'Optional. Separate with commas.'));
      if (use.axes) {
        rareG.push(field('Grid', choice('grid', GRIDS)));
        rareG.push(field('Value axis numbers', choice('number_format', NUMBER_FORMATS)));
        rareG.push(row(field('X from', input('xmin', 'Auto')), field('X to', input('xmax', 'Auto'))));
        rareG.push(row(field('Y from', input('ymin', 'Auto')), field('Y to', input('ymax', 'Auto'))));
        rareG.push(canLogX() ? row(field('Y axis scale', choice('scale_y', SCALES, { rebuild: true, label: 'Y axis scale' })), field('X axis scale', choice('scale_x', SCALES, { rebuild: true, label: 'X axis scale' })))
          : field('Y axis scale', choice('scale_y', SCALES, { rebuild: true, label: 'Y axis scale' })));
        if (use.rot) rareG.push(field('Turn the X labels', choice('x_rotation', ROTS)));
      }
      const more = [];
      if (use.marker) more.push(check('marker', 'Mark each point'));
      if (use.linestyle) rareG.push(row(field('Line', choice('line_style', STYLES)), field('Line width', input('line_width', 'Auto', { numeric: true }))));
      if (use.barw) more.push(field('Bar width (0 to 1)', input('bar_width', 'Auto', { numeric: true })));
      if (use.alpha) more.push(field('Opacity (0 to 1)', input('alpha', 'Auto', { numeric: true })));
      if (more.length) rareG.push(row(...more));
      rareG.push(row(field('Title position', choice('title_align', ALIGNS)), field('Font size', input('font_size', 'Auto', { numeric: 'int' }))));
      rareG.push(row(field('Width (inches)', input('width', 'Auto', { numeric: true })), field('Height (inches)', input('height', 'Auto', { numeric: true }))));
      const rare = moreOptions({ id: 'dialog.chart.style', children: rareG });
      const differs = ['subtitle', 'colors', 'xmin', 'xmax', 'ymin', 'ymax', 'ref_line', 'line_width', 'bar_width', 'alpha', 'font_size', 'width', 'height'].filter((k) => String(v[k] ?? '').trim() !== '').length
        + (v.number_format && v.number_format !== 'auto' ? 1 : 0) + (v.scale_y !== 'linear' ? 1 : 0) + (v.scale_x && v.scale_x !== 'linear' ? 1 : 0) + (v.grid ? 1 : 0) + (v.marker ? 1 : 0)
        + (v.x_rotation != null ? 1 : 0) + (v.line_style && v.line_style !== 'solid' ? 1 : 0) + (v.title_align && v.title_align !== 'center' ? 1 : 0);
      const nNames = Object.keys(v.series_names || {}).length;
      rare.setCount(differs + nNames);
      if (differs + nNames) rare.reveal();
      opts_.append(group('labels', 'Labels and style', [...labelsG, ...style, rare.el]));
    }
  }

  // From column / to column: many columns in two choices, never one entry per column.
  function rangeField() {
    const nums = numericCols();
    const items = nums.map((i) => ({ value: i, label: cols[i].label }));
    const pick = (label, val) => {
      if (nums.length > MANY) return bigSelect({ items, value: val, label });
      const el = h('select', { 'aria-label': label });
      for (const it of items) el.append(h('option', { value: String(it.value), text: it.label }));
      el.value = String(val);
      return el;
    };
    const from = pick('From column', v.y.length ? Math.min(...v.y) : nums[0]);
    const to = pick('To column', v.y.length ? Math.max(...v.y) : nums[nums.length - 1]);
    const apply = h('button', { type: 'button', class: 'btn small', onClick: () => {
      const a = Math.min(+from.value, +to.value), b = Math.max(+from.value, +to.value);
      v.y = nums.filter((i) => i >= a && i <= b);
      rebuildOptions(); changed();
    } }, 'Use range');
    const count = h('div', { class: 'fhelp', text: v.y.length ? `${v.y.length.toLocaleString('en-US')} ${v.y.length === 1 ? 'column' : 'columns'} chosen.` : 'None chosen yet.' });
    return h('div', { class: 'field range-pick' }, h('label', { class: 'flabel', text: 'From column / to column' }), row(from, to, apply), count);
  }

  // The rows of "one row across columns", named as the grid names them.
  function rowsField() {
    const wrap = h('div', { class: 'field row-pick' }, h('label', { class: 'flabel', text: 'Rows to draw' }));
    const chips = h('div', { class: 'big-chips' });
    const inp = h('input', { type: 'text', inputMode: 'numeric', placeholder: 'Add a row number', spellcheck: false, 'aria-label': 'Add a row' });
    const note = h('div', { class: 'fhelp' });
    const g = ctx.grid;
    const draw = () => {
      clear(chips);
      const shown = drawnRows();
      for (const r of shown.slice(0, 12)) chips.append(h('span', { class: 'vchip', title: rowTitle(r, true) }, h('span', { class: 'vtext', text: rowTitle(r) }),
        h('button', { type: 'button', class: 'vx', 'aria-label': 'Remove ' + rowTitle(r, true), onClick: () => { v.rows = v.rows.filter((x) => x !== r); rebuildOptions(); changed(); } }, icon('close', 9))));
      if (shown.length > 12) chips.append(h('span', { class: 'fhelp', text: `and ${(shown.length - 12).toLocaleString('en-US')} more rows` }));
    };
    const add = () => {
      const t = inp.value.trim(); if (!t) return;
      const n = g ? g.rows : sheet.rows ?? 0;
      let r = -1;
      if (g && !g.showsPositions()) for (let i = 0; i < Math.min(n, 20000); i++) if (g.indexLabel(i) === t) { r = i; break; }
      if (r < 0 && /^\d+$/.test(t)) r = +t - 1;
      if (r < 0 || r >= n) { note.textContent = `There is no row ${t}. The sheet has ${n.toLocaleString('en-US')} rows.`; return; }
      note.textContent = '';
      if (!v.rows.includes(r)) v.rows.push(r);
      inp.value = ''; draw(); loadAxis(false); changed();
    };
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); add(); } });
    inp.addEventListener('change', add);
    draw();
    wrap.append(chips, inp, note);
    return wrap;
  }

  // ---- a row as the x axis ------------------------------------------------------------------------------
  const drawnRows = () => v.rows.filter((r) => r !== v.xRow);
  // A row the engine was not asked about (it is only on disk): called by its first text cell.
  const gridName = (r) => {
    const g = ctx.grid; if (!g) return '';
    for (let c = 0, seen = 0; c < cols.length && seen < 3; c++) {
      if (cols[c].kind !== 'text') continue;
      seen++;
      const x = g.getCell(r, c);
      if (typeof x === 'string' && x.trim()) return x.trim();
    }
    return '';
  };
  const rowNo = (r) => (ctx.grid ? ctx.grid.rowDetail(r) : String(r + 1));
  // A row is called by what it says in its first cells (a time, Tare); without that by its number. The date is left off when the rows share it.
  const rowTitle = (r, full = false) => {
    let t = v.rowNames[r] ?? gridName(r);
    if (/^row \d+$/i.test(t || '')) t = ''; // the engine's own numbering is not the grid's
    if (!t) return `Row ${rowNo(r)}`;
    if (full) return `Row ${rowNo(r)}: ${t}`;
    const m = /^(\d{4}-\d\d-\d\d)[ T](.+)$/.exec(t);
    if (!m) return t;
    const same = Object.values(v.rowNames).filter((x) => typeof x === 'string' && x.startsWith(m[1])).length;
    return same >= Object.values(v.rowNames).filter((x) => looksTime(x)).length ? m[2] : t;
  };
  const partColumns = (label) => {
    const pt = v.parts.find((x) => x.label === label);
    return pt ? numericCols().filter((c) => c >= pt.first && c <= pt.last) : null;
  };
  let axisSeq = 0;
  // Asks the engine which row holds the positions, which parts the columns fall into and what to call the rows.
  async function loadAxis(first) {
    const my = ++axisSeq;
    try {
      const asked = [...new Set([...v.rows, ...(v.xRow != null ? [v.xRow] : [])])];
      const r = await call('row_axis', asked.length ? { sheet: sheet.name, rows: asked } : { sheet: sheet.name });
      if (my !== axisSeq) return;
      v.parts = r.parts || []; v.rowNames = r.labels || {}; v.detected = r.x_row ?? null; v.axisWhy = r.why || ''; v.axisSure = !!r.sure; v.axisName = r.name || ''; v.axisX = r.xlabel || ''; v.axisY = r.ylabel || '';
      if (first) {
        if (v.xRow == null) v.xRow = r.x_row ?? null;
        if (v.part == null && v.parts.length) v.part = r.part ?? v.parts.reduce((a, b) => (b.count > a.count ? b : a)).label;
        const cols_ = v.part != null ? partColumns(v.part) : null;
        if (cols_ && cols_.length) v.y = cols_;
      }
    } catch { /* an engine that does not know the call: the columns and rows stay as chosen */ }
    if (my !== axisSeq) return;
    axisPending = false;
    if (v.holdY) holdRange(true);
    rebuildOptions(); changed();
  }
  const rowChoices = () => {
    const seen = new Set(), out = [];
    for (const r of [v.xRow, v.detected, ctx.grid?.xRow(), ...v.rows]) if (r != null && !seen.has(r)) { seen.add(r); out.push(r); }
    return out;
  };
  // Keeps the y range of the whole sheet while walking through the rows, so that the picture does not jump.
  function holdRange(on) {
    if (!on) { v.ymin = ''; v.ymax = ''; return; }
    const g = ctx.grid; let lo = Infinity, hi = -Infinity;
    for (let r = 0; r < (sheet.rows ?? 0); r++) {
      if (r === v.xRow) continue;
      for (const c of v.y) { const x = g.getCell(r, c); if (typeof x === 'number' && Number.isFinite(x)) { if (x < lo) lo = x; if (x > hi) hi = x; } }
    }
    if (lo <= hi) { const pad = (hi - lo) * 0.04; v.ymin = String(+(lo - pad).toPrecision(4)); v.ymax = String(+(hi + pad).toPrecision(4)); }
  }
  // Does the row hold a time in one of its first text cells? Unknown (not loaded) counts as yes.
  function isTimed(r) {
    const g = ctx.grid; let unknown = false;
    for (let c = 0, seen = 0; c < cols.length && seen < 3; c++) {
      if (cols[c].kind !== 'text') continue;
      seen++;
      const x = g.getCell(r, c);
      if (x === undefined) unknown = true; else if (looksTime(x)) return true;
    }
    return unknown;
  }
  function step(dir) {
    const n = ctx.grid ? ctx.grid.rows : sheet.rows ?? 0;
    // A row with a time goes to the next row with a time; the head rows (Tare, the x axis) are not stepped onto.
    const next = v.rows.map((r) => {
      if (r === v.xRow) return r;
      const timed = isTimed(r);
      let q = r + dir;
      while (q >= 0 && q < n && (q === v.xRow || (timed && !isTimed(q)))) q += dir;
      return q;
    });
    if (!next.length || next.some((q) => q < 0 || q >= n)) return false;
    v.rows = next; loadAxis(false); rebuildOptions(); changed();
    return true;
  }
  function axisFields() {
    const out = [];
    const g = ctx.grid;
    const opts2 = [['', 'Column names']].concat(rowChoices().map((r) => [String(r), rowTitle(r, true)]));
    const sel = h('select', { 'aria-label': 'X axis from' }, ...opts2.map(([val, text_]) => h('option', { value: val, text: text_ })));
    sel.value = v.xRow == null ? '' : String(v.xRow);
    sel.addEventListener('change', () => { v.xRow = sel.value === '' ? null : +sel.value; rebuildOptions('xaxis'); changed(); });
    tag(sel, 'xaxis');
    const why = v.xRow == null ? (v.rows.length ? 'The columns are drawn in their order. Right-click a row and choose Use as x axis to draw against its numbers.' : '')
      : v.xRow === (g?.xRow() ?? null) ? 'This row is marked as the x axis of the sheet.' : (v.axisSure ? '' : 'This is a guess. ') + (v.axisWhy || '');
    out.push(field('X axis', sel, why));
    if (v.parts.length > 1) {
      const ps = h('select', { 'aria-label': 'Part' }, ...v.parts.map((x) => h('option', { value: x.label, text: `${x.label} (${x.count.toLocaleString('en-US')})` })));
      ps.value = v.part ?? '';
      ps.addEventListener('change', () => { v.part = ps.value; const c = partColumns(v.part); if (c && c.length) v.y = c; rebuildOptions('part'); changed(); });
      out.push(field('Part', tag(ps, 'part'), 'Columns named alike belong together.'));
    }
    out.push(rowsField());
    const rows = drawnRows();
    const cur = rows.length ? (rows.length === 1 ? rowTitle(rows[0]) : `${rows.length.toLocaleString('en-US')} rows`) : 'No row';
    const prev = h('button', { type: 'button', class: 'btn small', 'aria-label': 'Earlier row', title: 'Earlier row (Left arrow)', onClick: () => step(-1) }, icon('prev', 12), ' Earlier');
    const next = h('button', { type: 'button', class: 'btn small', 'aria-label': 'Later row', title: 'Later row (Right arrow)', onClick: () => step(1) }, 'Later ', icon('chevron', 12));
    const hold = h('input', { type: 'checkbox', checked: v.holdY });
    hold.addEventListener('change', () => { v.holdY = hold.checked; if (v.holdY) v.fit = null; holdRange(v.holdY); rebuildOptions(); changed(); });
    out.push(h('div', { class: 'field stepper' }, h('label', { class: 'flabel', text: 'Walk through the rows' }),
      h('div', { class: 'step-row' }, prev, h('span', { class: 'step-now', title: cur, text: cur }), next),
      h('div', { class: 'step-row hold' }, h('label', { class: 'check' }, hold, h('span', { text: 'Hold the y range' }))),
      h('div', { class: 'fhelp', text: 'The arrow keys step as well.' })));
    if (rows.length >= 2) {
      const heat = h('input', { type: 'checkbox', checked: v.heat });
      heat.addEventListener('change', () => { v.heat = heat.checked; rebuildOptions(); changed(); });
      out.push(h('div', { class: 'field' }, h('label', { class: 'check' }, heat, h('span', { text: 'As a heatmap: position across, row down, colour for the value' }))));
      if (v.heat) out.push(field('Colours', choice('scale_color', SCALES, { rebuild: true })));
      if (rows.length > 200 && !v.heat) out.push(h('div', { class: 'field' }, h('div', { class: 'fhelp', text: 'More than 200 rows: only every few rows are drawn, and the sentence under the picture says which. A heatmap shows them all.' })));
      else if (rows.length > 12 && !v.heat) out.push(h('div', { class: 'field' }, h('div', { class: 'fhelp', text: 'More than 12 rows: the colours run along the rows and a colour bar takes the place of the legend.' })));
    }
    return out;
  }
  const stepKeys = (e) => {
    if (!m.el.isConnected || !v.rowMode || v.kind !== 'line' || e.altKey || e.ctrlKey || e.metaKey) return;
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) return;
    const t = e.target;
    if (t && (['INPUT', 'SELECT', 'TEXTAREA'].includes(t.tagName) && t.type !== 'checkbox') || t?.isContentEditable) return;
    if ([...document.querySelectorAll('.backdrop')].pop() !== m.el.parentElement) return;
    e.preventDefault(); e.stopPropagation();
    step(e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 1);
  };
  document.addEventListener('keydown', stepKeys, true);
  // L: logarithmic Y axis on and off; Shift+L the X axis. Not while typing, and only in this window.
  const logKeys = (e) => {
    if (!m.el.isConnected || e.altKey || e.ctrlKey || e.metaKey || e.key.toLowerCase() !== 'l') return;
    const t = e.target;
    if (t && (['INPUT', 'SELECT', 'TEXTAREA'].includes(t.tagName) && t.type !== 'checkbox') || t?.isContentEditable) return;
    if ([...document.querySelectorAll('.backdrop')].pop() !== m.el.parentElement) return;
    const use = useOf();
    if (heatNow()) { if (e.shiftKey) return; e.preventDefault(); toggleScale('scale_color'); return; }
    if (e.shiftKey) { if (!canLogX()) return; e.preventDefault(); toggleScale('scale_x'); return; }
    if (!use.axes) return;
    e.preventDefault(); toggleScale('scale_y');
  };
  document.addEventListener('keydown', logKeys, true);

  function errorColumnChoice(i) {
    const list = numericCols();
    if (list.length > MANY) {
      const big = bigSelect({ items: list.map((c) => ({ value: c, label: cols[c].label })), value: v.error_cols[i], none: '(choose a column)', label: 'Error size column' });
      big.addEventListener('change', () => { v.error_cols[i] = big.value === '' ? null : +big.value; changed(); });
      return big;
    }
    const el = h('select', { 'aria-label': 'Error size column' });
    el.append(h('option', { value: '', text: '(choose a column)' }));
    for (const c of list) el.append(h('option', { value: String(c), text: cols[c].label, 'data-kind': cols[c].kind }));
    el.value = v.error_cols[i] == null ? '' : String(v.error_cols[i]);
    el.addEventListener('change', () => { v.error_cols[i] = el.value === '' ? null : +el.value; changed(); });
    return el;
  }

  // Error bars from the spread need the mean of the rows behind each bar: set that up so the picture works at once.
  function ensureErrorSetup() {
    if (['sem', 'std', 'ci95'].includes(v.errors) && v.agg !== 'mean') v.agg = 'mean';
    if (v.errors === 'minmax' && !['mean', 'median'].includes(v.agg)) v.agg = 'mean';
    if (v.errors === 'column' && v.error_cols.length === 0) v.error_cols = v.y.map(() => null);
  }
  function toggleErrors() {
    if (v.errors) v.errors = null;
    else { v.errors = v.kind === 'scatter' ? 'percent' : 'sem'; ensureErrorSetup(); }
    openGroups.labels = true;
    rebuildOptions('errors'); changed();
  }

  function rebuildOptions(focusKey) {
    const top = opts_.scrollTop;
    buildOptions();
    opts_.scrollTop = top;
    if (focusKey) {
      const el = opts_.querySelector(`[data-key="${focusKey}"]`);
      if (el) { const d = el.closest('details'); if (d) d.open = true; el.focus({ preventScroll: false }); }
    }
  }

  const nn = (s) => (s && s.trim() ? s.trim() : null);
  const hasText = (k) => (v[k + '_hide'] ? '' : nn(v[k]));
  const num = (s) => { const n = parseFloat(s); return s !== '' && Number.isFinite(n) ? n : null; };
  const limit = (s) => (s.trim() === '' ? undefined : (Number.isFinite(Number(s)) ? Number(s) : s.trim()));

  const params = () => {
    const use = useOf();
    const p = {
      kind: v.kind, sheet: sheet.name,
      x: use.x ? v.x : null, y: use.y ? v.y : [], group: use.group && (v.panelMode === 'none' || GROUP_PANELS.includes(v.kind)) ? v.group : null,
      agg: use.agg ? v.agg : null, top: use.top ? v.top : null, stacked: use.stacked && v.stacked ? (use.stacked === 'bars' ? v.stacked : true) : false,
      bins: use.bins ? v.bins : null, title: hasText('title'), xlabel: (use.x || use.y) ? hasText('xlabel') : null, ylabel: (use.x || use.y) ? hasText('ylabel') : null,
      log_y: !!(use.axes && v.scale_y === 'log'), legend: v.legend,
    };
    const set = (k, val) => { if (val !== undefined && val !== null && val !== '') p[k] = val; };
    if (v.fromFile) p.from_file = true;
    if (v.kind === 'heatmap' && v.matrix) p.matrix = true;
    if (use.points && v.points) p.points = true;
    if (use.density && v.density) p.density = true;
    if (use.fit && v.fit) p.fit = v.fit;
    if (use.y2 && v.y2.length && v.y.length && v.x != null && !v.rowMode) { p.y2 = v.y2; if (v.scale_y2 !== 'linear') p.scale_y2 = v.scale_y2; }
    if (use.gaps && v.gaps === 'break' && isDate(cols, v.x) && !v.rowMode) p.gaps = 'break';
    if (use.totals && v.skip_totals && v.x != null) p.skip_totals = true;
    if (use.panels && v.panelMode === 'columns') p.panels = 'columns';
    else if (use.panels && v.panelMode === 'by' && v.panelCol != null) p.panels = v.panelCol;
    if (p.panels !== undefined && v.share) p.share = v.share;
    if (use.x && v.x != null && ['line', 'area'].includes(v.kind) && cols[v.x]?.kind === 'text' && timeLike(v.x)) p.x_time = true;
    if (v.kind === 'line' && v.rowMode) {
      p.row = drawnRows(); p.group = null; p.agg = null;
      if (v.xRow != null) p.x_row = v.xRow;
      if (v.part != null && v.parts.length > 1) p.part = v.part;
      if (v.heat && p.row.length >= 2) { p.kind = 'heatmap'; delete p.scale_y; delete p.scale_x; delete p.log_y; delete p.fit; }
      // The names of the axes come from the engine (the units from the note lines), unless the person typed their own.
      if (p.xlabel == null && v.xRow != null && v.axisX) p.xlabel = v.axisX;
      if (p.ylabel == null && v.axisY) p.ylabel = v.axisY;
    }
    if (use.by && use.x && isDate(cols, v.x) && v.x_by) p.x_by = v.x_by;
    if (use.labels && v.labels) { p.labels = true; if (v.label_format !== 'auto') p.label_format = v.label_format; }
    if (use.errors && v.errors) {
      p.errors = v.errors;
      if (v.errors === 'percent') p.error_value = v.error_value ?? 5;
      if (v.errors === 'column') p.error_cols = v.error_cols.filter((c) => c != null);
    }
    if (!v.subtitle_hide) set('subtitle', nn(v.subtitle));
    if (v.title_align !== 'center') p.title_align = v.title_align;
    set('font_size', v.font_size); set('width', v.width); set('height', v.height);
    if (v.palette !== 'default') p.palette = v.palette;
    const colors = v.colors.split(',').map((c) => c.trim()).filter((c) => /^#[0-9a-f]{3,8}$/i.test(c));
    if (colors.length) p.colors = colors;
    if (use.axes) {
      set('xmin', limit(v.xmin)); set('xmax', limit(v.xmax)); set('ymin', limit(v.ymin)); set('ymax', limit(v.ymax));
      if (v.scale_y !== 'linear') p.scale_y = v.scale_y;
      if (canLogX() && v.scale_x !== 'linear') { p.scale_x = v.scale_x; if (v.scale_x === 'log') p.log_x = true; }
      if (v.grid) p.grid = v.grid;
      if (v.number_format !== 'auto') p.number_format = v.number_format;
      if (use.rot && v.x_rotation != null) p.x_rotation = v.x_rotation;
    }
    if (p.kind === 'heatmap' && v.scale_color !== 'linear') p.scale_color = v.scale_color;
    if (use.sort && v.sort && !(use.order && v.orderOn && v.order.length)) p.sort = v.sort;
    if (use.order && v.orderOn && v.order.length && (v.orderCol == null || v.orderCol === orderColumn())) p.order = v.order;
    if (use.stacked === 'bars' && v.kind === 'barh' && v.stacked && v.diverging) p.diverging = true;
    if (use.labelcol && v.label_col != null) p.label_col = v.label_col;
    if (use.names && v.y.length && v.y.length <= 8 && !v.rowMode) {
      const names = {};
      for (const c of v.y) { const t = (v.series_names[cols[c]?.label] || '').trim(); if (t) names[cols[c].label] = t; }
      if (Object.keys(names).length) p.series_names = names;
    }
    if (use.trend && v.trend) { p.trend = v.trend; if (v.trend === 'moving') set('trend_window', v.trend_window); }
    if (use.ref && v.ref_line.trim() !== '') { p.ref_line = ['mean', 'median'].includes(v.ref_line.trim().toLowerCase()) ? v.ref_line.trim().toLowerCase() : num(v.ref_line) ?? undefined; set('ref_label', nn(v.ref_label)); }
    if (use.marker && v.marker) p.marker = true;
    if (use.linestyle) { set('line_width', v.line_width); if (v.line_style !== 'solid') p.line_style = v.line_style; }
    if (use.barw) set('bar_width', v.bar_width);
    if (use.alpha) set('alpha', v.alpha);
    return p;
  };

  // The frame has the shape of the picture (from 1:2 to 3:1), so that a tall picture of panels is not cut off or made tiny.
  const shapeStage = () => {
    if (!img.naturalWidth || !img.naturalHeight) return;
    const ratio = Math.min(3, Math.max(0.5, img.naturalWidth / img.naturalHeight));
    stage.style.aspectRatio = String(+ratio.toFixed(3));
  };
  let seq = 0, broken = false;
  // Settings that cannot make a chart yet: said at once, nothing is sent
  const missing = (p) => {
    const use = useOf(p.kind);
    if (p.row && (p.y.length < 2 || !p.row.length)) return !p.row.length ? 'Choose the row to draw.' : 'Choose two or more columns to draw the row across.';
    if (use.y && !use.yopt && !p.y.length && !(use.agg && p.agg === 'count')) return 'Choose the column to plot as Y, or set the summary to count.';
    if (p.group && use.x && p.x == null) return 'Choose a column for the x axis to go with the group.';
    return null;
  };
  // A logarithmic scale that cannot show the values: the engine says so, and the one for negative values is a click away.
  const negativeFix = (text) => {
    if (!/symlog|symmetric log/i.test(text)) return null;
    const key = heatNow() ? 'scale_color' : v.scale_y === 'log' ? 'scale_y' : v.scale_x === 'log' ? 'scale_x' : null;
    return key ? h('button', { type: 'button', class: 'btn small', onClick: () => { v[key] = 'symlog'; rebuildOptions(); changed.flush(); } }, 'Use the one for negative values') : null;
  };
  const showBad = (text) => {
    broken = true;
    msg.textContent = text; stage.classList.add('bad'); err.textContent = text;
    clear(says); clear(logHint); clear(dateHint); paintSample();
    const fix = negativeFix(text);
    if (fix) { msg.append(h('div', { class: 'msg-fix' }, fix)); }
    addBtn.disabled = true; addBtn.title = text;
  };
  const preview = async () => {
    const my = ++seq;
    if (axisPending) { stage.classList.add('busy'); msg.textContent = ''; return; }
    if (v.rowMode && v.rows.some((r) => r >= loadedN)) v.fromFile = true;   // stepped past the loaded rows: they come from the file
    let p; try { p = params(); } catch (e) { showBad(e.message); return; }
    const why = missing(p);
    if (why) { stage.classList.remove('busy'); showBad(why); return; }
    stage.classList.add('busy');
    paintPartial();
    if (v.fromFile) startProgress();
    try {
      const r = await call('chart_preview', pageTheme() === 'dark' ? { params: p, theme: 'dark' } : { params: p });
      if (my !== seq) return;
      broken = false; addBtn.disabled = false; addBtn.title = '';
      img.src = r.image; img.style.display = ''; img.decode?.().then(shapeStage, () => {}); msg.textContent = ''; stage.classList.remove('bad');
      clear(codeBox); codeBox.append(codeBlock(r.code)); err.textContent = '';
      says.textContent = typeof r.drawn === 'string' ? r.drawn : '';
      // "Dates with no rows" and "Leave out a total" are asked about only when the sentence under the picture says the data has them
      const was = `${facts.gaps}${facts.totals}`;
      facts.gaps = /dates come every/i.test(says.textContent);
      facts.totals = /look(s)? like (a total|totals)/i.test(says.textContent);
      if (was !== `${facts.gaps}${facts.totals}` && (use0().gaps || use0().totals)) rebuildOptions();
      v.sample = r.sample ?? null;
      paintLogHint(r.log_hint); paintSample(); paintDateHint();
    } catch (e) {
      if (my !== seq) return;
      if (e.message === 'Stopped.' && v.fromFile && !(v.rowMode && v.rows.some((r) => r >= loadedN))) { v.fromFile = false; paintPartial(); toast.info('Stopped. The picture shows the loaded rows.'); preview(); return; }
      showBad(e.message);
    } finally { if (my === seq) { stage.classList.remove('busy'); stopProgress(); } }
  };
  // A sheet of which only the first rows are loaded: say so, and offer to read the whole file for this chart.
  function paintPartial() {
    clear(partialBox);
    const g = ctx.grid;
    const xl = diskNow();
    if (xl && xl.kind === 'excel' && xl.sheet === sheet.name) {   // an Excel file is not read from disk: only the loaded rows can be drawn
      const n = (x) => Number(x).toLocaleString('en-US');
      partialBox.append(h('span', { text: `Only the first ${n(xl.loaded)}${xl.rows ? ` of about ${n(xl.rows)}` : ''} rows are loaded, and the chart shows these. ` }),
        h('button', { type: 'button', class: 'btn small', onClick: () => { loadAll(); } }, 'Load all rows'));
      return;
    }
    if (!g || !g.disk || g.disk.sheet !== sheet.name) return;
    const needs = v.rowMode && v.rows.some((r) => r >= g.loadedRows);
    if (v.fromFile) {
      partialBox.append(h('span', { text: `All ${g.rows.toLocaleString('en-US')} rows are read from the file for this chart. ` }));
      if (!needs) partialBox.append(h('button', { type: 'button', class: 'btn small', onClick: () => { v.fromFile = false; paintPartial(); changed.flush(); } }, 'Use the loaded rows only'));
    } else {
      partialBox.append(h('span', { text: `Only the first ${g.loadedRows.toLocaleString('en-US')} of ${g.rows.toLocaleString('en-US')} rows. ` }),
        h('button', { type: 'button', class: 'btn small', onClick: () => { v.fromFile = true; paintPartial(); changed.flush(); } }, 'Read all rows for this chart'));
    }
  }
  // Reading the file takes time: after a second the page says so, counts, and lets it be stopped.
  let progTimer = 0, progTick = 0;
  function startProgress() {
    stopProgress();
    const t0 = Date.now();
    progTimer = setTimeout(() => {
      const paint = () => { clear(progress); progress.hidden = false; partialBox.hidden = true;
        progress.append(h('span', { text: `Reading the file\u2026 ${Math.round((Date.now() - t0) / 1000)} s` }),
          h('button', { type: 'button', class: 'btn small', onClick: async (e) => { e.currentTarget.disabled = true; try { await call('stop'); } catch { /* it may have finished */ } } }, 'Stop')); };
      paint(); progTick = setInterval(paint, 1000);
    }, 1000);
  }
  function stopProgress() { clearTimeout(progTimer); clearInterval(progTick); progress.hidden = true; partialBox.hidden = false; clear(progress); }

  // A scatter chart that shows a sample of its points can show all of them counted in hexagons instead (and back).
  function paintSample() {
    clear(sampleLine);
    const n = (x) => Number(x).toLocaleString('en-US');
    if (v.kind !== 'scatter' || !useOf().density) return;
    if (v.density) {
      sampleLine.append(h('span', { text: 'Hexagons count the points. ' }),
        h('button', { type: 'button', class: 'btn small', onClick: () => { v.density = false; rebuildOptions(); changed.flush(); } }, 'Draw the points instead'));
    } else if (v.sample?.offer === 'density') {
      sampleLine.append(h('span', { text: `Only ${n(v.sample.shown)} of ${n(v.sample.of)} points are drawn. ` }),
        h('button', { type: 'button', class: 'btn small', 'data-help': 'chart:Count all of them in hexagons', onClick: () => { v.density = true; v.sample = null; rebuildOptions(); changed.flush(); } }, 'Count all of them in hexagons'));
    }
  }

  // A line of dates that come many times each, drawn as it is, goes up and down between the rows of one day. The honest drawing stays; one click adds them up.
  function paintDateHint() {
    clear(dateHint);
    if (!['line', 'area'].includes(v.kind) || v.rowMode || v.x == null || !isDate(cols, v.x) || v.x_by || v.agg) return;
    if (rowsPerValue(v.x) < 1.5) return;
    const by = smartBy(v.x), word = { day: 'day', week: 'week', month: 'month', quarter: 'quarter', year: 'year' }[by] || 'month';
    const what = v.y.length ? 'total' : 'count';
    dateHint.append(h('span', { text: 'Several rows share a date, so the line goes up and down. ' }),
      h('button', { type: 'button', class: 'btn small', onClick: () => { v.x_by = by; v.agg = v.y.length ? 'sum' : 'count'; rebuildOptions(); changed.flush(); } }, `Show the ${what} per ${word}`));
  }

  // The values span several powers of ten on a linear axis: a quiet line with the way to a logarithmic one.
  function paintLogHint(axes) {
    clear(logHint);
    const list = (Array.isArray(axes) ? axes : []).filter((a) => (a === 'y' ? v.scale_y === 'linear' : a === 'x' ? canLogX() && v.scale_x === 'linear' : false));
    if (!list.length) return;
    logHint.append(h('span', { text: 'Values span several powers of ten. ' }));
    for (const a of list) logHint.append(h('button', { type: 'button', class: 'btn small', onClick: () => { v['scale_' + a] = 'log'; rebuildOptions(); changed.flush(); } },
      list.length > 1 ? `Use a logarithmic ${a.toUpperCase()} axis` : 'Use a logarithmic axis'));
  }
  const changed = debounce(preview, 250);
  // the page changes theme: the picture is drawn again, and the old one stays until the new one is there
  const themeWatch = new MutationObserver(() => preview());
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  let exportTimer = 0;
  const prevClose = m.onClose; m.onClose = () => { seq++; changed.cancel(); stopProgress(); clearTimeout(exportTimer); themeWatch.disconnect(); document.removeEventListener('keydown', stepKeys, true); document.removeEventListener('keydown', logKeys, true); prevClose?.(); };

  function scaleMenu(key, e) {
    showMenu(SCALES.map(([val, label]) => ({ label, checked: v[key] === val, action: () => { v[key] = val; rebuildOptions(); changed.flush(); } })), { x: e.clientX, y: e.clientY });
  }

  // Click the title or an axis label on the picture to type there.
  img.addEventListener('click', (e) => {
    const r = img.getBoundingClientRect();
    const fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
    // Near the numbers of an axis: its scale. Near the text of the axis, the title or the label: type there.
    if (!heatNow() && useOf().axes) {
      if (fy > 0.82 && fy <= 0.92 && canLogX()) { scaleMenu('scale_x', e); return; }
      if (fx >= 0.045 && fx < 0.12 && fy > 0.13 && fy < 0.85) { scaleMenu('scale_y', e); return; }
    }
    const key = fy < 0.13 ? 'title' : fy > 0.92 ? 'xlabel' : fx < 0.045 ? 'ylabel' : null;
    if (!key) return;
    const target = opts_.querySelector(`[data-key="${key}"]`);
    if (!target) return;
    const d = target.closest('details'); if (d) d.open = true;
    target.focus(); target.select();
  });
  img.style.cursor = 'pointer';

  const addBtn = h('button', { class: 'btn primary', onClick: async () => {
    addBtn.disabled = true; err.textContent = '';
    const onError = (e) => { err.textContent = e.message; };
    const st = editing ? await mutation('chart_update', { id: editing.id, params: params() }, { onError }) : await mutation('chart_add', { params: params() }, { onError });
    addBtn.disabled = broken;
    if (st) m.close();
  } }, editing ? 'Update chart' : 'Add chart');
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), addBtn);
  buildOptions();
  if (opts.reveal) revealSetting(opts.reveal);
  if (opts.picture) exportTimer = setTimeout(() => { if (m.el.isConnected) exportIt(); }, 600);
  if (v.rowMode && v.kind === 'line') loadAxis(startsAsRows);
  if (!axisPending) preview();

  // Where the search brought a person: the setting is unfolded, marked for a moment and said. The rare ones of the quick row are in its More menu.
  function revealSetting(key) {
    const IN_MENU = { log_y: 'Log Y', log_x: 'Log X', errors: 'Error bars', fit: 'Fit to most values' };
    if (IN_MENU[key]) {
      const btn = quick.querySelector('.more');
      if (!btn) return;
      btn.click();
      const item = [...document.querySelectorAll('body > .menu .mi')].find((b) => b.textContent.includes(IN_MENU[key]));
      if (item) { flash(item, `${IN_MENU[key]}, in the More menu under the picture`); item.focus({ preventScroll: true }); }
      return;
    }
    const el = opts_.querySelector(`[data-key="${key}"]`);
    if (!el) { toast.info(key === 'rowMode' ? 'One row across columns is offered for sheets with many number columns.' : 'This chart kind has no such setting.', 6000); return; }
    for (let d = el.closest('details'); d; d = d.parentElement?.closest('details')) d.open = true;
    const wrap = el.closest('.field') || el;
    flash(wrap, `${wrap.querySelector('.flabel')?.textContent || key}, in ${el.closest('.more-options') ? 'More options' : 'Labels and style'}`);
    el.focus({ preventScroll: true });
  }
}
