// Small DOM helpers. Everything that comes from data goes through textContent, never innerHTML.
const SVGNS = 'http://www.w3.org/2000/svg';
const PROPS = new Set(['value', 'checked', 'disabled', 'selected', 'readOnly', 'tabIndex', 'htmlFor', 'spellcheck']);

// Keyboard names: the platform shows its own. "Ctrl+Shift+L" reads "Ctrl+Shift+L" everywhere in the code and
// is turned into "\u21e7\u2318L" on a Mac, in one place, for every label, tooltip, hint and message.
export const isMac = /^(Mac|iP)/i.test((typeof navigator !== 'undefined' && (navigator.userAgentData?.platform || navigator.platform)) || '');
const MODS = /\b((?:(?:Ctrl|Shift|Alt)\+)+)(Enter|Space|Arrows|Arrow|Home|End|Tab|Esc|Backspace|Delete|Up|Down|Left|Right|click|F\d+|[A-Za-z0-9]\b|[`?])/g;
const SYMBOL = { Ctrl: '\u2318', Alt: '\u2325', Shift: '\u21e7' };
export function keys(text) {
  if (!isMac || typeof text !== 'string' || !text.includes('+')) return text;
  return text.replace(MODS, (_, mods, key) => {
    const set = new Set(mods.split('+').filter(Boolean));
    const sym = ['Alt', 'Shift', 'Ctrl'].filter((m) => set.has(m)).map((m) => SYMBOL[m]).join('');
    return key === 'click' ? sym + '-click' : sym + (key.length === 1 ? key.toUpperCase() : key);
  }).replace(/\bCtrl\b/g, '\u2318');
}
// The "command" key of the platform: Ctrl, or Command on a Mac (where Ctrl+click is the right button).
export const modKey = (e) => (isMac ? e.metaKey : e.ctrlKey || e.metaKey);

export function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = keys(v);
    else if (k === 'style' && typeof v === 'object') Object.assign(e.style, v);
    else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2).toLowerCase(), v);
    else if (PROPS.has(k)) e[k] = v;
    else e.setAttribute(k, v === true ? '' : (k === 'title' || k === 'placeholder' || k.startsWith('aria-') ? keys(String(v)) : String(v)));
  }
  add(e, kids);
  return e;
}

export function add(e, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false) continue;
    e.append(k instanceof Node ? k : document.createTextNode(keys(String(k))));
  }
  return e;
}

export function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); return e; }

export function svg(tag, attrs, ...kids) {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) e.setAttribute(k, String(v));
  for (const k of kids.flat()) if (k) e.append(k);
  return e;
}

const ICONS = {
  open: 'M1.5 4.5h4l1.5 1.5h7.5v7h-13z',
  save: 'M2.5 2.5h9l2 2v9h-11z M5 2.5v4h5v-4 M5 13.5v-4h6v4',
  undo: 'M6 4L2.5 7.5 6 11 M2.5 7.5H10a3.5 3.5 0 010 7H7',
  redo: 'M10 4l3.5 3.5L10 11 M13.5 7.5H6a3.5 3.5 0 000 7h3',
  sort: 'M4 3v10 M1.5 10.5L4 13l2.5-2.5 M9 4h5 M9 7.5h3.5 M9 11h2',
  chart: 'M2.5 13.5h11 M4.5 12V8 M8 12V4 M11.5 12V6.5',
  chevron: 'M4 6l4 4 4-4',
  dots: 'M3.2 8h.01 M8 8h.01 M12.8 8h.01',
  plus: 'M8 3v10 M3 8h10',
  close: 'M4 4l8 8 M12 4l-8 8',
  filter: 'M2 3h12l-4.5 5.5v4l-3 1.5v-5.5z',
  code: 'M5.5 4L2 8l3.5 4 M10.5 4L14 8l-3.5 4',
  trash: 'M3 4.5h10 M6 4.5V3h4v1.5 M4.5 4.5l.7 9h5.6l.7-9',
  download: 'M8 2.5v8 M4.5 7.5L8 11l3.5-3.5 M3 13.5h10',
  up: 'M8 13V3 M4 7l4-4 4 4',
  folder: 'M1.5 4.5h4l1.5 1.5h7.5v7h-13z',
  file: 'M4 1.5h5.5l3 3v10H4z M9.5 1.5v3h3',
  panel: 'M2 3h12v10H2z M10 3v10',
  copy: 'M5.5 5.5h7v8h-7z M3.5 10.5v-8h7',
  stop: 'M4 4h8v8H4z',
  check: 'M3 8.5l3.5 3.5L13 4.5',
  theme: 'M8 2.5a5.5 5.5 0 100 11 5.5 5.5 0 000-11z M8 2.5v11 M8 5h2 M8 8h3 M8 11h2',
  search: 'M7 2.5a4.5 4.5 0 100 9 4.5 4.5 0 000-9z M10.3 10.3l3.7 3.7',
  find: 'M7 2.5a4.5 4.5 0 100 9 4.5 4.5 0 000-9z M10.3 10.3l3.7 3.7',
  prev: 'M4 10l4-4 4 4',
  edit: 'M2.5 13.5l.7-3L11 2.7l2.3 2.3-7.8 7.8z M9.5 4.2l2.3 2.3',
  lock: 'M4 7.5h8v6H4z M5.5 7.5V5a2.5 2.5 0 015 0v2.5',
  unlock: 'M4 7.5h8v6H4z M5.5 7.5V5a2.5 2.5 0 014.8-1',
  refresh: 'M13 8a5 5 0 11-1.5-3.6 M13 2.5v3h-3',
};

export function icon(name, size = 14) {
  return svg('svg', { class: 'icon', width: size, height: size, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor',
    'stroke-width': name === 'dots' ? 2.6 : 1.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' },
  svg('path', { d: ICONS[name] || '' }));
}

export const fmtInt = (n) => Number(n).toLocaleString('en-US');

export function fmtNum(v) {
  if (v == null) return '';
  if (typeof v !== 'number') return String(v);
  if (Number.isInteger(v)) return Math.abs(v) < 1e15 ? String(v) : v.toExponential(6);
  const s = Number(v.toPrecision(10));
  return String(s);
}

export function fmtStat(v) {
  if (v == null) return '–';
  if (typeof v !== 'number') return String(v);
  if (Number.isInteger(v)) return fmtInt(v);
  const a = Math.abs(v);
  return v.toLocaleString('en-US', { maximumFractionDigits: a >= 1000 ? 1 : a >= 10 ? 2 : 4 });
}

export function debounce(fn, ms) {
  let t;
  const d = (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  d.cancel = () => clearTimeout(t);
  d.flush = (...a) => { clearTimeout(t); fn(...a); };
  return d;
}

export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

export function isTyping(el) {
  if (!el) return false;
  const t = el.tagName;
  return t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT' || el.isContentEditable;
}

// Identifier-safe name in a formula: bare when possible, otherwise [name].
export function formulaName(label) {
  return /^[A-Za-z_][A-Za-z0-9_]*$/.test(label) ? label : '[' + label + ']';
}

export function download(filename, text, type = 'text/plain') {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = h('a', { href: url, download: filename });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function downloadUrl(filename, url) {
  const a = h('a', { href: url, download: filename });
  document.body.append(a); a.click(); a.remove();
}

// Words that fit the column: numbers, dates, text.
export function sortWords(kind) {
  if (kind === 'number') return ['Sort smallest first', 'Sort largest first'];
  if (kind === 'date') return ['Sort oldest first', 'Sort newest first'];
  if (kind === 'bool') return ['Sort False first', 'Sort True first'];
  return ['Sort A to Z', 'Sort Z to A'];
}
export function sortOptions(kind) {
  if (kind === 'number') return [[true, 'Smallest first'], [false, 'Largest first']];
  if (kind === 'date') return [[true, 'Oldest first'], [false, 'Newest first']];
  if (kind === 'bool') return [[true, 'False first'], [false, 'True first']];
  return [[true, 'A to Z'], [false, 'Z to A']];
}

// Decimals needed by a list of numbers (float noise removed, at most 6), for columns of previews.
export function decimalsOf(values) {
  let d = 0;
  for (const v of values) {
    if (typeof v !== 'number' || !Number.isFinite(v) || Number.isInteger(v)) continue;
    const s = Number(v.toPrecision(10)).toString();
    if (s.includes('e')) { d = 6; continue; }
    const i = s.indexOf('.');
    if (i >= 0) d = Math.max(d, s.length - i - 1);
  }
  return Math.min(d, 6);
}

const OPWORDS = { eq: 'is', ne: 'is not', gt: '>', ge: '≥', lt: '<', le: '≤', contains: 'contains', not_contains: 'does not contain', starts: 'starts with', ends: 'ends with',
  in: 'is', not_in: 'is not', blank: 'is blank', not_blank: 'is not blank' };
// "region is North or South", "price > 10": the chips say what the filter keeps, in the column's own words.
export function filterText(f, step, s) {
  const conds = step?.params?.conditions;
  const plain = f.label.replace(/^Filter /, '');
  // The steps keep columns by position at the time of the step; only the engine knows where the column is now (f.col). Without it, the words written when the filter was made.
  if (!conds || !conds.length || !s || f.col == null || !s.columns[f.col] || conds.some((c) => c.formula != null)) return plain;
  const show = (x) => (x === null ? '(blank)' : x === '' ? '(empty)' : String(x));
  const one = (c) => {
    const name = s.columns[f.col].label;
    if (c.op === 'between') return `${name} is between ${show(c.value?.[0])} and ${show(c.value?.[1])}`;
    if (c.op === 'blank' || c.op === 'not_blank') return `${name} ${OPWORDS[c.op]}`;
    if (c.op === 'in' || c.op === 'not_in') {
      const vals = (Array.isArray(c.value) ? c.value : String(c.value).split(',')).map(show);
      return `${name} ${OPWORDS[c.op]} ${vals.length > 3 ? vals.slice(0, 3).join(', ') + ` and ${vals.length - 3} more` : vals.join(vals.length > 2 ? ', ' : ' or ')}`;
    }
    return `${name} ${OPWORDS[c.op] || c.op} ${show(c.value)}`;
  };
  return conds.map(one).join(step.params.match === 'any' ? ' or ' : ' and ');
}

// Totals in the status bar: every digit that is meaningful for a double, no rounding to a few decimals.
export function fmtExact(v, digits = 12) {
  if (typeof v !== 'number') return String(v);
  if (!Number.isFinite(v)) return String(v);
  return Number(v.toPrecision(digits)).toLocaleString('en-US', { maximumFractionDigits: 10 });
}

// For the status bar: whole numbers as they are, others with a few useful decimals (the tooltip has the exact value).
export function fmtStatus(v, average = false) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return String(v);
  const x = Number(v.toPrecision(12));
  if (Number.isInteger(x)) return x.toLocaleString('en-US');
  const a = Math.abs(x);
  const max = !average ? 4 : a >= 1 ? 2 : a >= 0.01 ? 3 : 4;
  return x.toLocaleString('en-US', { minimumFractionDigits: average ? Math.min(2, max) : 0, maximumFractionDigits: max });
}
