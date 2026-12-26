// A row of single cells above the table: one number, text, date or yes/no with a name, used in formulas as $name.
// Each has its name on top and its content below, and works like a grid cell. The last one is always empty.
import { h, clear, icon } from './util.js';
import { ctx, runOp, mutation } from './ctx.js';
import * as toast from './toast.js';

const FN = { AVERAGE: 'avg', MEAN: 'avg', SUM: 'sum', MAX: 'max', MIN: 'min', COUNT: 'count', MEDIAN: 'median', STDEV: 'std', COUNTA: 'count' };
const slug = (s) => String(s).toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '');

export function nameFor(formula, taken) {
  const m = /^\s*=?\s*([A-Za-z]+)\s*\(\s*(?:\[([^\]]+)\]|([A-Za-z_][\w ]*?))?\s*[,)]/.exec(formula) || [];
  const fn = FN[(m[1] || '').toUpperCase()];
  const col = slug(m[2] || m[3] || '');
  let base = fn ? (col ? `${fn}_${col}` : fn) : 'value';
  if (!/^[a-z_]/.test(base)) base = '_' + base;
  let name = base, i = 2;
  while (taken.has(name)) name = `${base}_${i++}`;
  return name;
}

// What a typed text means: a formula as it is, a number, true/false or a date (2024-05-01) as a formula too, anything else a text.
export function asFormula(text) {
  const t = text.trim();
  if (t.startsWith('=')) return t;
  if (/^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(t) || /^(true|false)$/i.test(t)) return '=' + t;
  const d = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$/.exec(t);
  if (d && +d[2] >= 1 && +d[2] <= 12 && +d[3] >= 1 && +d[3] <= 31) return `=DATE(${+d[1]}, ${+d[2]}, ${+d[3]})`;
  return '="' + t.replace(/"/g, '""') + '"';
}

// "avg_price = AVERAGE(price)": a name, a single =, and what it stands for (a formula without its own leading =, a number, a date, "a text").
export function parseNamed(text) {
  const m = /^\s*([\p{L}_][\p{L}\p{N}_]*)\s*=(?![=<>])\s*(\S[\s\S]*)$/u.exec(text);
  if (!m) return null;
  const rhs = m[2].trim();
  const quoted = /^"(?:[^"]|"")*"$/.test(rhs);
  const plain = asFormula(rhs);   // a number, true/false or a date, as a formula; text comes back wrapped in quotes
  return { name: m[1], formula: rhs.startsWith('=') ? rhs : quoted || plain.startsWith('="') ? '=' + rhs : plain };
}

// Long numbers are shown shortened; the tooltip and a copy have all of them.
// A date is shown as a date (2024-05-01), with the time only when it has one (2024-05-01 13:30).
export function dateShown(text) {
  const m = /^(\d{4}-\d\d-\d\d)[T ](\d\d):(\d\d)(?::(\d\d)(\.\d+)?)?$/.exec(String(text));
  if (!m) return null;
  const sec = +(m[4] || 0) + +(m[5] || 0);
  return m[2] === '00' && m[3] === '00' && !sec ? m[1] : `${m[1]} ${m[2]}:${m[3]}${m[4] && sec ? ':' + m[4] : ''}`;
}
const shown = (text) => { const d = dateShown(text); if (d) return d; const n = Number(text); return text !== '' && Number.isFinite(n) && /^[-+.\d]/.test(String(text)) && String(text).length > 10 ? String(Number(n.toFixed(6))) : String(text); };

export class ValueBar {
  constructor(root, { grid, bar }) {
    this.root = root; this.grid = grid; this.bar = bar; this.forced = false; this.cells = new Map();
    root.addEventListener('mousedown', (e) => this.point(e), true);
  }

  // While a formula is being written, a click here puts $name into it instead of selecting the cell.
  point(e) {
    const cell = e.target.closest?.('.vcell[data-name]');
    if (!cell) return;
    const ae = document.activeElement;
    if (!this.writing()) return;
    e.preventDefault(); e.stopPropagation();
    if (e.detail > 1) return; // a double-click points once
    const text = '$' + cell.dataset.name;
    if (this.grid.isFormulaEditing()) { this.grid.insertIntoEditor(text); return; }
    const a = ae.selectionStart ?? ae.value.length, b = ae.selectionEnd ?? a;
    ae.value = ae.value.slice(0, a) + text + ae.value.slice(b);
    ae.setSelectionRange(a + text.length, a + text.length);
    ae.dispatchEvent(new Event('input', { bubbles: true }));
  }

  // A formula is being written somewhere (the grid cell, the formula bar, a dialog field): clicks here only point.
  writing() {
    const ae = document.activeElement;
    return this.grid.isFormulaEditing() || !!(ae && ae.matches?.('input[type=text], textarea') && !this.root.contains(ae) && ae.value.trimStart().startsWith('=') && !ae.classList.contains('nb-input') && !(ae === this.bar.input && this.bar.bound));
  }

  open() { this.forced = true; this.update(ctx.state); this.root.querySelector('.vcell.new input')?.focus(); }

  update(state) {
    const values = state?.values || [];
    const show = values.length > 0 || this.forced;
    this.root.hidden = !show;
    if (!show) { clear(this.root); this.cells.clear(); return; }
    const editing = this.root.contains(document.activeElement) ? document.activeElement : null;
    const keep = editing ? { key: editing.closest('.vcell')?.dataset.name ?? '', value: editing.value, at: editing.selectionStart } : null;
    clear(this.root); this.cells.clear();
    const taken = new Set(values.map((v) => v.name));
    this.root.append(h('span', { class: 'vlabel', 'data-help': 'dollar', title: 'Single cells: one number with a name. In a formula, $name is its value.', text: '$' }));
    for (const v of values) this.root.append(this.cell(v, taken));
    this.root.append(this.cell(null, taken));
    if (keep) {
      const el = this.root.querySelector(keep.key ? `.vcell[data-name="${CSS.escape(keep.key)}"] input` : '.vcell.new input');
      if (el) { el.focus(); if (el.dataset.edited !== '1') { el.value = keep.value; el.setSelectionRange(keep.at, keep.at); } }
    }
  }

  cell(v, taken) {
    const isNew = !v;
    const name = h('button', { type: 'button', class: 'vname', tabindex: -1, text: isNew ? '' : v.name,
      title: isNew ? 'A new single cell' : `$${v.name}  (double-click to rename)` });
    const input = h('input', { type: 'text', class: 'vinput', spellcheck: false, 'aria-label': isNew ? 'New single cell: type a formula, a number or a text' : `Single cell ${v.name}`,
      placeholder: isNew ? 'avg = AVERAGE(price)' : '', value: isNew ? '' : shown(v.text) });
    const sub = isNew ? '' : (v.sheet ? `Sheet ${v.sheet}. ` : '') + (v.code_from || (!v.formula && v.step != null) ? `From step ${v.step}. ` : '') + `Value: ${shown(v.text)}`;
    const el = h('div', { class: 'vcell' + (isNew ? ' new' : '') + (v && !v.formula ? ' code' : ''), 'data-name': isNew ? null : v.name, title: sub },
      name, input);
    if (!isNew) {
      const x = h('button', { type: 'button', class: 'vx', tabindex: -1, title: 'Remove this cell', 'aria-label': 'Remove ' + v.name, onClick: async (e) => { e.stopPropagation(); await runOp('delete_value', { name: v.name }); this.grid.focus(); } }, icon('close', 9));
      el.append(x);
      name.addEventListener('dblclick', () => { if (!this.writing()) this.rename(v, name); });
      name.addEventListener('click', () => { if (!this.writing()) input.focus(); });
    }
    const revert = () => { input.value = isNew ? '' : shown(v.text); input.dataset.edited = ''; };
    const commit = async (text) => {
      text = text.trim();
      if (!text) { revert(); this.bar.unbind(); this.grid.focus(); return; }
      const named = parseNamed(text);
      if (named && !isNew && named.name !== v.name) { toast.error(`This cell is called ${v.name}. To give it the name ${named.name}, double-click its name.`); return; }
      const st = await runOp('set_value', { name: named ? named.name : isNew ? nameFor(text, taken) : v.name, formula: named ? named.formula : asFormula(text) }, { onError: (err) => toast.error(err.message) });
      if (st) { input.dataset.edited = ''; this.bar.unbind(); this.grid.focus(); }
    };
    input.addEventListener('focus', () => {
      if (this.grid.isEditing()) return;
      if (!isNew && (v.formula || v.was_formula)) input.value = v.formula || v.was_formula;
      input.select(); el.classList.add('on');
      this.bar.bind({ name: isNew ? 'new' : v.name, typed: (t) => { input.value = t; input.dataset.edited = '1'; }, edited: () => input.dataset.edited === '1', commit, cancel: () => { revert(); } }, input.value);
      if (v && v.was_formula && !v.formula) this.bar.setNote('Calculated before the rows changed', { label: 'Calculate again here', run: () => commit(v.was_formula) });
      else if (v && !v.formula && v.code_from) this.bar.setNote(`From step ${v.step ?? ''}: ${String(v.code_from.code || '').split('\n')[0].trim().slice(0, 90)}`, { label: 'Show the step', run: () => this.onStep?.(v.code_from.id) });
    });
    input.addEventListener('blur', () => { el.classList.remove('on'); if (input.dataset.edited !== '1') revert(); });
    input.addEventListener('input', () => { input.dataset.edited = '1'; if (this.bar.bound) { this.bar.input.value = input.value; } });
    input.addEventListener('keydown', async (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') {
        e.preventDefault();
        if (!isNew && input.dataset.edited !== '1') { this.bar.unbind(); this.grid.focus(); return; }
        await commit(input.value);
      } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); revert(); this.grid.focus(); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); this.grid.focus(); }
      else if (e.key === 'Delete' && !isNew && input.selectionStart === 0 && input.selectionEnd === input.value.length && input.dataset.edited !== '1') { e.preventDefault(); await runOp('delete_value', { name: v.name }); this.grid.focus(); }
      else if (e.key === 'ArrowRight' && input.selectionStart === input.value.length && el.nextElementSibling?.querySelector?.('input')) { e.preventDefault(); el.nextElementSibling.querySelector('input').focus(); }
      else if (e.key === 'ArrowLeft' && input.selectionStart === 0 && el.previousElementSibling?.querySelector?.('input')) { e.preventDefault(); el.previousElementSibling.querySelector('input').focus(); }
    });
    return el;
  }

  rename(v, nameEl) {
    const box = h('input', { type: 'text', class: 'vrename', value: v.name, 'aria-label': 'New name for ' + v.name, spellcheck: false });
    nameEl.replaceWith(box); box.focus(); box.select();
    let done = false;
    const finish = async (ok) => {
      if (done) return; done = true;
      const to = box.value.trim();
      if (ok && to && to !== v.name) {
        const st = await runOp('rename_value', { name: v.name, to });
        if (!st) this.update(ctx.state);
      } else this.update(ctx.state);
    };
    box.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); finish(true); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); } });
    box.addEventListener('blur', () => finish(true));
  }
}
