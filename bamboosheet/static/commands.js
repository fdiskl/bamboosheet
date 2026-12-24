// The one registry of commands. The menus are built from it and so is the search (Ctrl+K), so a command that is in a menu can always be found.
//
//   { id, name, words, where?, menu?, common?, run(args), about?, help?, sc?, sub?, danger?, sep?, show?, needs?, checked?, fills? }
//
//   name     what the menu shows (a function of args when it depends on the selection: "Hide 3 columns")
//   words    everyday words and the names in Excel, separated by commas: what a person types to look for it
//   menu     the menu(s) it is in: 'clean', 'reshape', 'col', ... (see WHERE). A command without a menu is found by search only.
//   common   false: kept under "More..." in its menu. Search finds it either way.
//   needs    (args) => a sentence when it cannot be done now ("Needs a second sheet"), else falsy
//   show     (args) => false: the menu leaves it out (search still lists it, with `needs`)
//   fills    the name of a filler in FILL: how the words of a search ("sort by price") fill in the window
//   run      (args) => opens the window or does it. args = { s, cols, ranges, opts, ... }; opts is what the filler made.
import { ctx } from './ctx.js';
import { HELP } from './help.js';
import { codeNames } from './prefs.js';
import { SYNONYMS, NOT_HERE } from './synonyms.js';

// Where a menu is, in words.
export const WHERE = {
  toolbar: 'Toolbar', open: 'Open button: the small arrow', save: 'Save button: the small arrow', clean: 'Clean menu', reshape: 'Analyze menu', export: 'Export code menu', theme: 'Theme menu', help: 'Help menu (?)', more: 'The ... menu at the right',
  col: 'Column menu: right-click a heading', row: 'Row menu: right-click a row number', cell: 'Cell menu: right-click a cell', view: 'Bar at the bottom', steps: 'Steps panel',
  tab: 'Sheet tab: right-click', addsheet: 'Sheet tabs: the + button', step: 'A step: the ... button', sheet: 'Sheet', function: 'Formula in Add column', format: 'Column menu: Number format',
  chart: 'Chart button: the kind', rule: 'Columns table: Select by rule',
};

const reg = new Map();
const providers = [];
let seq = 0;
export function define(list) {
  for (const c of list) {
    if (reg.has(c.id)) throw new Error('Two commands with the id ' + c.id);
    reg.set(c.id, { common: true, ...c, order: seq++ });
  }
}
// Commands that are made fresh each time (the functions of the formula language, the kinds of chart): a function that gives a list.
export function provide(fn) { providers.push(fn); }

export const resolve = (v, a) => (typeof v === 'function' ? v(a) : v);
export const allCommands = () => [...reg.values(), ...providers.flatMap((f) => f())];
export const byId = (id) => reg.get(id) || allCommands().find((c) => c.id === id) || null;
const inMenu = (c, menu) => (Array.isArray(c.menu) ? c.menu.includes(menu) : c.menu === menu);

export function whyNot(c, args) {
  if (c.sheet !== false && !args?.s) return 'Open a file first.';
  const n = resolve(c.needs, args);
  return n || '';
}

// The items of a menu, in the shape showMenu wants. With `more` false the commands that are not common wait behind one entry "More...".
export function menuItems(menu, args = {}, { more = false, reopen } = {}) {
  const mine = [...reg.values()].filter((c) => inMenu(c, menu) && (!c.show || c.show(args)));
  // `at: {menu: place}` puts a command where the menu wants it; `section` starts a part with a heading
  const place = (c) => c.at?.[menu] ?? 1e6 + c.order;
  mine.sort((a, b) => place(a) - place(b));
  const out = [];
  let section = null;
  const add = (c) => {
    const sec = c.section?.[menu];
    if (sec !== undefined && sec !== section) { section = sec; if (out.length) out.push({ sep: true }); if (sec) out.push({ heading: sec }); }
    else if (c.sep && out.length && !out.at(-1).sep) out.push({ sep: true });
    const why = whyNot(c, args);
    const sub = resolve(c.sub, args);
    // a pandas name is shown only when the person asked for code names; the tip of the entry has it either way
    out.push({ label: resolve(c.name, args), help: c.help, sc: c.sc, sub: c.plain || codeNames() ? sub : undefined, code: c.plain ? undefined : sub, plain: c.plain, danger: c.danger, disabled: !!why, why: why || undefined,
      checked: c.checked ? c.checked(args) : undefined, checkbox: c.checkbox, action: () => c.run(args) });
  };
  for (const c of mine) if (c.common !== false || more) add(c);
  const rest = mine.filter((c) => c.common === false);
  if (!more && rest.length && reopen) out.push({ sep: true }, { label: 'More…', help: 'menu_more', sub: `${rest.length} more`, plain: true, action: reopen });
  return out;
}

// ---- finding the columns a person mentions --------------------------------------------------------------------------------

const STOP = new Set('a an the of to my i me want how do can please in on for by with and from per each all is it this that are one as at some any need make get use'.split(' '));
// lower case, no accents (hinzufügen = hinzufugen), no stray dashes and dots
const norm = (s) => String(s).toLowerCase().replace(/ß/g, 'ss').normalize('NFD').replace(/\p{M}/gu, '').replace(/[_\-.…]+/g, ' ').replace(/\s+/g, ' ').trim();
const tokens = (q) => (String(q).match(/[<>]=?|!=|=|[\p{L}\p{N}%$]+(?:[._\-'][\p{L}\p{N}%$]+)*/gu) || []).map((raw) => ({ raw, low: norm(raw) }));
const stem = (w) => (w.length > 3 && w.endsWith('s') ? w.slice(0, -1) : w);

const FN_WORDS = { average: 'mean', avg: 'mean', mean: 'mean', total: 'sum', sum: 'sum', count: 'count', max: 'max', maximum: 'max', highest: 'max', largest: 'max', biggest: 'max',
  min: 'min', minimum: 'min', lowest: 'min', smallest: 'min', median: 'median', unique: 'nunique', distinct: 'nunique' };
const PERIODS = { day: 'day', daily: 'day', week: 'week', weekly: 'week', month: 'month', monthly: 'month', quarter: 'quarter', quarterly: 'quarter', year: 'year', yearly: 'year', annual: 'year', weekday: 'weekday' };
const BY = new Set(['by', 'per', 'each', 'across', 'grouped', 'group', 'for']);
const VS = new Set(['vs', 'versus', 'against']);
const CMP = [[['>=', 'at least', 'min'], 'ge'], [['<=', 'at most'], 'le'], [['>', 'above', 'over', 'greater than', 'more than', 'bigger than', 'larger than', 'higher than'], 'gt'],
  [['<', 'below', 'under', 'less than', 'smaller than', 'lower than'], 'lt'], [['!=', 'is not', 'not equal to', 'not'], 'ne'], [['contains', 'containing', 'has'], 'contains'],
  [['starts with', 'begins with'], 'starts'], [['ends with'], 'ends'], [['=', 'equals', 'equal to', 'is'], 'eq']];

// {cols: [{c, label, role}], fn, desc, period, cmp, rest}: what a few words say about the columns of the sheet. Only whole names count: no guessing.
export function parseWords(q, sheet) {
  const toks = tokens(q);
  const names = new Map();
  (sheet?.columns || []).forEach((col, c) => {
    const n = norm(col.label);
    if (n && !names.has(n)) names.set(n, c);
    if (n && !names.has(stem(n))) names.set(stem(n), c);
  });
  const used = new Array(toks.length).fill(false), cols = [];
  for (let len = 4; len >= 1; len--) {
    for (let i = 0; i + len <= toks.length; i++) {
      if (used.slice(i, i + len).some(Boolean)) continue;
      const phrase = toks.slice(i, i + len).map((t) => t.low).join(' ');
      const c = names.has(phrase) ? names.get(phrase) : names.get(stem(phrase));
      if (c === undefined) continue;
      if (len === 1 && (STOP.has(phrase) || /^[<>=!]/.test(phrase))) continue;
      for (let k = i; k < i + len; k++) used[k] = true;
      let role = null, j = i - 1;
      while (j >= 0 && toks[j].low === 'each') j--;
      if (j >= 0 && BY.has(toks[j].low)) role = 'by'; else if (j >= 0 && VS.has(toks[j].low)) role = 'vs';
      cols.push({ c, label: sheet.columns[c].label, role, i, len });
    }
  }
  cols.sort((a, b) => a.i - b.i);
  const rest = toks.filter((_, i) => !used[i]);
  const low = toks.map((t) => t.low);
  let fn = null, period = null;
  for (const t of low) { if (!fn && FN_WORDS[t]) fn = FN_WORDS[t]; if (!period && PERIODS[t]) period = PERIODS[t]; }
  const text = ' ' + low.join(' ') + ' ';
  const desc = /\b(descending|desc|highest first|largest first|biggest first|high to low|z to a|newest first|reverse|backwards)\b/.test(text);
  const asc = /\b(ascending|asc|lowest first|smallest first|low to high|a to z|oldest first)\b/.test(text);
  // "price over 100", "region is North": a column, a comparison word, then the value as it was typed
  let cmp = null;
  for (const col of cols) {
    const at = col.i + col.len;
    for (const [ws, op] of CMP) for (const w of ws) {
      const wl = w.split(' ');
      if (wl.every((x, k) => toks[at + k]?.low === x) && toks[at + wl.length]) { cmp = cmp || { c: col.c, label: col.label, op, value: toks.slice(at + wl.length).map((t) => t.raw).join(' ') }; }
    }
    if (cmp) break;
  }
  return { cols, fn, period, desc: desc && !asc, cmp, rest, toks };
}

const OPW = { gt: 'is greater than', ge: 'is at least', lt: 'is less than', le: 'is at most', eq: 'is', ne: 'is not', contains: 'contains', starts: 'starts with', ends: 'ends with' };
const kindOf = (s, c) => s.columns[c]?.kind;
const isNum = (s, c) => kindOf(s, c) === 'number';
const isDate = (s, c) => kindOf(s, c) === 'date';
const names = (s, list) => list.map((c) => s.columns[c].label).join(', ');
const FN_NAME = { mean: 'average', sum: 'total', count: 'count', max: 'highest', min: 'lowest', median: 'median', nunique: 'distinct count' };

// Fillers: (parsed, sheet) => { opts, note } or null. They only use what the words say; the window still has to be confirmed.
export const FILL = {
  // plain columns: the window starts as if these columns were selected
  cols(p, s) {
    if (!p.cols.length) return null;
    const cols = p.cols.map((x) => x.c);
    return { opts: { cols }, note: names(s, cols) };
  },
  sort(p, s) {
    // "cheapest products": the price column, smallest first; "most expensive": largest first
    const low = new Set(p.toks.map((x) => x.low));
    const cheap = ['cheapest', 'cheap', 'cheaper', 'lowest'].some((w) => low.has(w)), dear = ['expensive', 'priciest', 'dearest', 'highest'].some((w) => low.has(w));
    if ((cheap || dear) && !p.cols.some((x) => isNum(s, x.c))) {
      const price = s.columns.findIndex((c) => c.kind === 'number' && /price|cost|fee|rate|preis|precio|prix|цена/i.test(c.label));
      if (price >= 0) return { opts: { by: [{ col: price, asc: cheap }], col: price, asc: cheap }, note: `${s.columns[price].label}, ${cheap ? 'low to high' : 'high to low'}` };
    }
    if (!p.cols.length) return null;
    const by = p.cols.map((x) => ({ col: x.c, asc: !p.desc }));
    return { opts: { by, col: by[0].col, asc: !p.desc }, note: `${names(s, by.map((b) => b.col))}, ${p.desc ? 'high to low' : 'low to high'}` };
  },
  filter(p, s) {
    if (p.cmp) return { opts: { col: p.cmp.c, op: p.cmp.op, value: p.cmp.value }, note: `${p.cmp.label} ${OPW[p.cmp.op] || p.cmp.op} ${p.cmp.value}` };
    if (p.cols.length) return { opts: { col: p.cols[0].c }, note: p.cols[0].label };
    return null;
  },
  group(p, s) { return summaryFill(p, s, false); },
  pivot(p, s) { return summaryFill(p, s, true); },
  chart(p, s, kind) {
    const nums = (list) => list.filter((c) => isNum(s, c));
    const mentioned = p.cols.map((x) => x.c);
    const by = p.cols.filter((x) => x.role === 'by' || x.role === 'vs').map((x) => x.c);
    let dateCol = s.columns.findIndex((c) => c.kind === 'date');
    const preset = {};
    if (kind) preset.kind = kind;
    if (!mentioned.length && !p.period) return kind ? { opts: { preset: { kind } }, note: '' } : null;
    let x = by.find((c) => !isNum(s, c) || p.period) ?? by[0] ?? null;
    if (x == null && p.period && dateCol >= 0) x = dateCol;
    let y = nums(mentioned.filter((c) => c !== x));
    if (x == null) { // no word says which one goes across: a date, else the first text one, else the first number
      x = mentioned.find((c) => isDate(s, c)) ?? mentioned.find((c) => !isNum(s, c)) ?? null;
      y = nums(mentioned.filter((c) => c !== x));
    }
    if (kind === 'hist') { preset.y = y.length ? [y[0]] : nums(mentioned).slice(0, 1); if (!preset.y.length) return { opts: { preset: { kind } }, note: '' }; return { opts: { preset }, note: names(s, preset.y) }; }
    if (kind === 'pie' || kind === 'bar' || kind === 'barh' || kind === 'line' || kind === 'area' || !kind) {
      if (x == null && !y.length) return null;
      if (x != null && !y.length && !isNum(s, x)) { preset.agg = 'count'; preset.y = []; } else preset.y = y;
      if (x != null) preset.x = x;
      if (p.period && isDate(s, x)) preset.x_by = p.period;
      if (!kind) preset.kind = isDate(s, x) ? 'line' : 'bar';
      if (preset.y.length && x != null && !isNum(s, x)) preset.agg = p.fn || 'sum';
      if (p.fn === 'count') { preset.agg = 'count'; }
    } else if (kind === 'scatter') {
      const n = nums(mentioned); if (n.length < 2) return null; preset.x = n[0]; preset.y = [n[1]];
    } else if (kind === 'box') {
      if (x != null) preset.x = x; preset.y = y.length ? y : [];
    } else { return { opts: { preset: { kind } }, note: '' }; }
    const bits = [];
    if (preset.y?.length) bits.push(names(s, preset.y)); else if (preset.agg === 'count') bits.push('how many');
    if (preset.x != null) bits.push('by ' + s.columns[preset.x].label + (preset.x_by ? ` (${preset.x_by})` : ''));
    return { opts: { preset }, note: bits.join(' ') };
  },
  formula() { return null; },
};

function summaryFill(p, s, pivot) {
  const mentioned = p.cols.map((x) => x.c);
  let keys = p.cols.filter((x) => x.role === 'by').map((x) => x.c);
  let values = mentioned.filter((c) => isNum(s, c) && !keys.includes(c));
  if (!keys.length) keys = mentioned.filter((c) => !isNum(s, c) && !values.includes(c));
  const dateCol = s.columns.findIndex((c) => c.kind === 'date');
  const by = {};
  if (p.period && dateCol >= 0 && !keys.some((c) => isDate(s, c))) { keys = [dateCol, ...keys]; }
  for (const k of keys) if (isDate(s, k)) by[k] = p.period || 'month';
  if (!keys.length) return null;
  if (!values.length && p.fn === 'count') values = [keys[0]];
  if (!values.length) return null;
  const fn = p.fn || 'sum';
  const key = (c) => (by[c] ? { col: c, by: by[c] } : { col: c, by: undefined });
  const note = `${FN_NAME[fn] || fn} of ${names(s, values)} for each ${keys.map((c) => s.columns[c].label + (by[c] ? ` (${by[c]})` : '')).join(' and ')}`;
  const aggs = values.map((c) => ({ col: c, fn }));
  if (pivot) return { opts: { rows: keys.slice(0, 1).map(key), columns: keys.slice(1, 2).map(key), values: aggs }, note };
  return { opts: { keys: keys.map(key), aggs }, note };
}

// ---- matching ---------------------------------------------------------------------------------------------------------------------

function dl(a, b) { // the number of slips (one letter wrong, missing, extra or two swapped) between two words
  const m = a.length, n = b.length;
  if (Math.abs(m - n) > 2) return 9;
  const d = Array.from({ length: m + 1 }, (_, i) => [i, ...new Array(n).fill(0)]);
  for (let j = 1; j <= n; j++) d[0][j] = j;
  for (let i = 1; i <= m; i++) for (let j = 1; j <= n; j++) {
    d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
  }
  return d[m][n];
}
const words = (s) => norm(s).split(/[^\p{L}\p{N}%$]+/u).filter(Boolean);

function prepare(c, args) {
  if (c._idx) return c._idx;
  const label = norm(resolve(c.name, args) || '');
  const syn = SYNONYMS[c.id];
  const phrases = [c.words, syn?.words].filter(Boolean).join(',').split(',').map(norm).filter(Boolean);
  const best = String(syn?.best || c.best || '').split(',').map(norm).filter(Boolean);
  const h = HELP[c.help];
  const help = norm([h?.text, h?.excel, c.about, resolve(c.sub, args)].filter(Boolean).join(' '));
  const lw = new Set(words(label)), ww = new Set(phrases.flatMap(words));
  const stat = typeof c.name === 'string' && typeof c.sub !== 'function';
  const idx = { label, phrases, best, lw, ww, helpWords: new Set(words(help)), all: [...lw, ...ww], line: label + ' ' + phrases.join(' ') };
  if (stat) c._idx = idx;
  return idx;
}

// A short word with one other letter in it ("print" and "point") is another word, not a slip. Longer words, and missing, extra or swapped letters, are slips.
function oneLetterOff(a, b) {
  if (a.length >= 6 || a.length !== b.length) return false;
  let n = 0;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) n++;
  return n === 1;
}

function tokenScore(t, idx) {
  if (idx.lw.has(t)) return 1;
  if (idx.ww.has(t)) return 0.92;
  const tl = t.length;
  let best = 0;
  for (const w of idx.all) {
    const lift = idx.lw.has(w) ? 0.04 : 0; // a slip towards a word of the name counts a little more than one towards a side word
    if (tl >= 3 && w.startsWith(t)) best = Math.max(best, 0.78 + lift);
    else if (w.length >= 4 && tl > w.length && t.startsWith(w) && tl - w.length <= 2) best = Math.max(best, 0.78 + lift);
    else if (tl >= 4 && w.length >= 4 && dl(t, w) <= (tl >= 8 ? 2 : 1) && !oneLetterOff(t, w)) best = Math.max(best, 0.62 + lift);
  }
  if (best) return best;
  if (idx.helpWords.has(t) && tl >= 4) return 0.25;
  return 0;
}

// Every command with its score for what was typed, best first. `min` drops the weak ones.
export function search(q, args, { min = 0.45 } = {}) {
  const sheet = args?.s || null;
  const parsed = parseWords(q, sheet);
  const split = (list) => list.flatMap((t) => t.split(' '));
  let toks = split(parsed.rest.map((t) => t.low)).filter((t) => t && !STOP.has(t) && !/^[<>=!]/.test(t));
  if (!toks.length) toks = split(tokens(q).map((t) => t.low)).filter((t) => t && !STOP.has(t));
  toks = toks.map((t) => t.replace(/^\$/, '')).filter((t) => !/^[\d.,]+$/.test(t));
  const tokSet = new Set(toks);
  if (!toks.length) return { parsed, list: [], none: true };
  const out = [], said = ' ' + norm(q) + ' ';
  for (const c of allCommands()) {
    if (c.searchable === false) continue;
    const idx = prepare(c, args);
    let sum = 0, hit = 0;
    for (const t of toks) { const s = tokenScore(t, idx); if (s > 0) hit++; sum += s; }
    let said_ = 0; // a phrase that says clearly what is wanted: "sum of column", "delete blank rows", "wenn"
    for (const b of idx.best) if (said.includes(' ' + b + ' ')) said_ = Math.max(said_, 0.6 + 0.15 * Math.min(3, b.split(' ').length));
    if ((hit === 0 || sum === 0) && !said_) continue;
    let score = 0.5 * (sum / toks.length) + 0.5 * (sum / Math.max(1, hit)) + said_; // words that mean nothing here (a column that is not there) cost little
    for (const ph of idx.phrases) { // a whole phrase of the words: "remove duplicates", "text to columns"
      const content = words(ph).filter((w) => !STOP.has(w));
      if (content.length >= 2 && content.every((w) => tokSet.has(w) || [...tokSet].some((t) => t.length >= 4 && dl(t, w) <= 1))) { score += 0.5; break; }
    }
    if (idx.label && norm(q) === idx.label) score += 0.9; // exactly the name
    else if (idx.label && idx.label.includes(' ') && norm(q).includes(idx.label)) score += 0.4; // the whole name (of two words or more) in what was typed
    if (c.fills && c.fills !== 'cols' && fillFor(c, q, args)) score += 0.5; // the words say which columns it is about
    const raw = score; // whether it counts as found is decided before the small ranking nudges below
    if (whyNot(c, args)) score -= 0.15; // cannot be done right now: still found, but below what can
    if (c.fn_family) score -= 0.3; // a formula function: the menu command of the same name comes first
    if (c.setting && !norm(q).includes(norm(c.settingName || ''))) score -= 0.3; // a setting inside a window: found by its own name, not by the words of the window around it
    if (c.common !== false) score += 0.03;
    if (c.fn_family) score *= 0.9;
    out.push({ c, score, raw });
  }
  out.sort((a, b) => b.score - a.score || (a.c.order ?? 1e6) - (b.c.order ?? 1e6));
  const good = out.filter((x) => x.raw >= min && x.score >= min - 0.2);
  // An answer "not in the app" is followed by the commands it names as near
  for (let i = 0; i < Math.min(1, good.length); i++) {
    const c = good[i].c;
    if (!c.info || !c.near) continue;
    const after = c.near.map((id) => byId(id)).filter(Boolean);
    const rest = good.filter((x, k) => k > i && !after.includes(x.c));
    const front = good.slice(0, i + 1);
    const nears = after.map((n) => out.find((x) => x.c === n) || { c: n, score: 0.3, raw: 0.3 });
    good.splice(0, good.length, ...front.filter((x) => !after.includes(x.c)), ...nears, ...rest);
    break;
  }
  return { parsed, list: good, near: good.length ? [] : nearest(q, args) };
}

const grams = (s) => { const t = '  ' + s + ' '; const o = new Set(); for (let i = 0; i + 3 <= t.length; i++) o.add(t.slice(i, i + 3)); return o; };
// When nothing fits: the three commands whose words look most like what was typed.
function nearest(q, args) {
  const g = grams(norm(q));
  const scored = allCommands().filter((c) => c.searchable !== false && !c.fn_family).map((c) => {
    const idx = prepare(c, args);
    let best = 0;
    for (const part of [idx.label, ...idx.phrases]) {
      const h = grams(part); let n = 0; for (const x of g) if (h.has(x)) n++;
      best = Math.max(best, n / Math.max(1, Math.min(g.size, h.size) + 0.5 * Math.abs(g.size - h.size)));
    }
    return { c, score: best };
  });
  scored.sort((a, b) => b.score - a.score || (a.c.order ?? 1e6) - (b.c.order ?? 1e6));
  return scored.slice(0, 3);
}

// The first sentence of the help for a command.
export function oneLine(c) {
  const t = HELP[c.help]?.text || c.about || '';
  const m = /^(.+?[.!?])(\s|$)/.exec(t);
  return m ? m[1] : t;
}

// What the words would fill in, for the line under a result.
export function fillFor(c, q, args) {
  if (!c.fills || !args?.s) return null;
  const parsed = parseWords(q, args.s);
  if (!parsed.cols.length && !parsed.period && c.fills !== FILL.sort && c.fills !== 'sort') return null;
  const f = typeof c.fills === 'function' ? c.fills : FILL[c.fills];
  try { return f ? f(parsed, args.s, c.kind) : null; } catch { return null; }
}
