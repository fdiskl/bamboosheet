// Formula bar, live translation to pandas, and column / function autocomplete.
import { h, clear, debounce, fmtInt, formulaName } from './util.js';
import { ctx, sheetInfo, call } from './ctx.js';
import { dateShown } from './values.js';

// A formula in colour: columns, sheet-qualified refs, $values, functions, booleans, numbers, strings and operators.
// Pass opts.columns (or an array/Set of column names or { label } objects) to highlight bare columns for a specific sheet.
function columnSet(opts) {
  const src = Array.isArray(opts) || opts instanceof Set ? opts : opts?.columns;
  const cols = src === undefined ? (sheetInfo()?.columns || []) : (src || []);
  const have = new Set();
  for (const c of cols) {
    const label = typeof c === 'string' ? c : c?.label;
    if (label) have.add(label.toLowerCase());
  }
  return have;
}

export function highlightFormula(text, opts) {
  const frag = document.createDocumentFragment();
  if (!text.trimStart().startsWith('=')) { frag.append(document.createTextNode(text)); return frag; }
  const have = columnSet(opts);
  const re = /("(?:[^"]|"")*"?)|(\$[A-Za-z_][A-Za-z0-9_]*)|([A-Za-z_][A-Za-z0-9_]*)(\[[^\]\n]*\]?)|([A-Za-z_][A-Za-z0-9_]*)\.(?!\d)([A-Za-z_][A-Za-z0-9_]*)|(\[[^\]\n]*\]?)|(\b\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|(<>|!=|<=|>=|[+\-*/^&=<>:,()])|([A-Za-z_][A-Za-z0-9_]*)|([\s\S])/g;
  let plain = '', m;
  const flush = () => { if (plain) { frag.append(document.createTextNode(plain)); plain = ''; } };
  const span = (cls, t) => { flush(); const s = document.createElement('span'); s.className = cls; s.textContent = t; frag.append(s); };
  while ((m = re.exec(text))) {
    if (m[1]) span('t-str', m[1]);
    else if (m[2]) span('f-val', m[2]);
    else if (m[3]) {
      span('f-sheet', m[3]);
      span('f-col', m[4]);
    } else if (m[5]) {
      if (text[re.lastIndex] === '(') {
        plain += m[5];
        span('f-op', '.');
        span('t-fn', m[6]);
      } else {
        span('f-sheet', m[5]);
        span('f-op', '.');
        span('f-col', m[6]);
      }
    } else if (m[7]) span('f-col', m[7]);
    else if (m[8]) span('t-num', m[8]);
    else if (m[9]) span('f-op', m[9]);
    else if (m[10]) {
      const w = m[10];
      if (text[re.lastIndex] === '(') span('t-fn', w);
      else if (w.toUpperCase() === 'TRUE' || w.toUpperCase() === 'FALSE') span('t-kw', w);
      else if (have.has(w.toLowerCase())) span('f-col', w);
      else plain += w;
    } else plain += m[11];
  }
  flush();
  return frag;
}

export class FormulaBar {
  constructor(root, grid) {
    this.grid = grid;
    this.name = h('div', { class: 'namebox', title: 'Selection' });
    this.input = h('textarea', { class: 'finput', rows: 1, wrap: 'off', spellcheck: false, placeholder: 'Type a value, or = for a formula on the whole column', 'aria-label': 'Formula bar' });
    this.note = h('span', { class: 'fnote' });
    this.code = h('code', { class: 'fcode' });
    this.hint = h('div', { class: 'fhint' }, this.note, this.code);
    root.append(this.name, h('span', { class: 'fx', text: 'fx' }), h('div', { class: 'fwrap' }, this.input), this.hint);
    grid.registerInput(this.input);
    this.seq = 0;
    this.translate = debounce((text) => this.doTranslate(text), 180);
    attachAssist(this.input);
    attachAssist(grid.editor);
    this.paintUnder = (() => { // the coloured copy under the (transparent) text of the bar
      const under = h('pre', { class: 'fl-under', 'aria-hidden': 'true' });
      this.input.parentNode.insertBefore(under, this.input);
      this.input.classList.add('fl-on');
      let last = null, queued = false;
      const draw = () => {
        queued = false;
        const v = this.input.value;
        if (v !== last) { last = v; clear(under); under.append(highlightFormula(v)); }
        under.style.height = this.input.offsetHeight + 'px';
        under.scrollLeft = this.input.scrollLeft; under.scrollTop = this.input.scrollTop;
        under.className = 'fl-under' + (this.input.classList.contains('dim') ? ' dim' : '') + (this.input.readOnly ? ' ro' : '');
      };
      const later = () => { if (!queued) { queued = true; requestAnimationFrame(draw); } };
      this.input.addEventListener('input', later);
      this.input.addEventListener('scroll', later, { passive: true });
      new ResizeObserver(later).observe(this.input);
      new MutationObserver(later).observe(this.input, { attributes: true, attributeFilter: ['class', 'readonly'] });
      const d = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
      Object.defineProperty(this.input, 'value', { get() { return d.get.call(this); }, set(v) { d.set.call(this, v); later(); }, configurable: true });
      later();
      return later;
    })();

    this.input.addEventListener('input', () => { this.grow(); if (this.bound) { this.bound.typed(this.input.value); return; } grid.setEditText(this.input.value); this.onText(this.input.value); });
    this.input.addEventListener('blur', () => { this.input.classList.remove('tall'); this.input.style.height = ''; this.input.scrollTop = 0; if (!this.bound && grid.isEditing()) grid.onEditorBlur(); });
    this.input.addEventListener('focus', () => this.grow());
    this.input.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return; // an input method is still composing: Enter and Tab belong to it
      if (e.defaultPrevented) return;
      if (this.bound) { // a single cell above the table is shown here
        if (e.key === 'Enter') { e.preventDefault(); this.bound.commit(this.input.value); } else if (e.key === 'Escape') { e.preventDefault(); this.bound.cancel(); this.unbind(); grid.focus(); }
        return;
      }
      if (e.key === 'Enter' && e.altKey) { e.preventDefault(); grid.insertIntoEditorFrom?.(this.input); }
      else if (e.key === 'Enter') { e.preventDefault(); if (grid.isEditing()) grid.commitEdit('down'); else grid.focus(); }
      else if (e.key === 'Escape') { e.preventDefault(); grid.cancelEdit(); this.resetFromGrid(); grid.focus(); }
    });
  }

  setLabel(text) { this.name.textContent = text; }

  // A single cell above the table is selected: its formula is here, and editing it here works as in the cell.
  bind(b, text) { this.bound = b; this.name.textContent = '$' + b.name; this.input.value = text; this.grow(); this.clearHint(); this.input.placeholder = 'A formula, a number or a text'; }
  unbind() { if (!this.bound) return; this.bound = null; this.hint.querySelector('.fact')?.remove(); this.clearHint(); this.input.placeholder = 'Type a value, or = for a formula on the whole column'; }

  // Several lines: the bar grows downward over the sheet, to at most eight lines.
  grow() {
    const n = this.input.value.split('\n').length;
    this.input.classList.toggle('tall', n > 1);
    this.input.style.height = n > 1 ? Math.min(n, 8) * 19 + 12 + 'px' : '';
    this.input.style.overflowY = n > 8 ? 'auto' : 'hidden';
  }

  // A cut text cannot be edited here before the whole of it is in.
  setLoading(on) { this.input.readOnly = on; }

  setValue(text) {
    if (this.grid.isEditing()) return;
    this.input.value = text;
    this.grow();
    this.clearHint();
  }

  setNote(text, action) {
    this.note.textContent = text; this.code.textContent = ''; this.hint.classList.add('on');
    this.hint.querySelector('.fact')?.remove();
    if (action) this.hint.append(h('button', { type: 'button', class: 'btn small fact', onClick: action.run }, action.label));
  }

  clearHint() { this.hint.classList.remove('warn'); this.note.textContent = ''; this.code.textContent = ''; this.code.classList.remove('err'); this.hint.classList.remove('on'); this.translate.cancel(); this.seq++; }

  resetFromGrid() { this.clearHint(); this.onReset?.(); }

  // Called by the grid while a cell is edited.
  editStart(info) { this.input.value = info.text; this.grow(); this.onText(info.text); }
  editChange(text) { this.input.value = text; this.grow(); this.onText(text); }
  editEnd() { this.clearHint(); }

  onText(text) {
    const t = text.trimStart();
    if (!t.startsWith('=')) { this.clearHint(); return; }
    const s = sheetInfo();
    const col = s && s.columns[ctx.grid?.sel.ac];
    // Typing a formula into a column that has values replaces every one of them: say so before it happens.
    const has = col && s.rows > 0 && this.grid.columnHasValues(this.grid.sel.ac);
    this.note.textContent = !col ? 'Formula' : has ? `Replaces all ${fmtInt(s.rows)} values of ${col.label}` : `Fills all ${fmtInt(s.rows)} rows of ${col.label}`;
    this.hint.classList.toggle('warn', !!has);
    this.hint.classList.add('on');
    this.translate(text);
  }

  async doTranslate(text) {
    const my = ++this.seq;
    if (text.trim() === '=') { this.code.textContent = ''; this.code.classList.remove('err'); return; }
    try {
      const res = await call('formula', { sheet: ctx.sheetName, text });
      if (my !== this.seq) return;
      this.code.textContent = res.code; this.code.classList.remove('err');
    } catch (e) {
      if (my !== this.seq) return;
      this.code.textContent = e.message; this.code.classList.add('err');
    }
  }
}

// ---- autocomplete -------------------------------------------------------------------------

let popup = null, items = [], index = -1, target = null, navigated = false;

function tokenAt(input) {
  const pos = input.selectionStart ?? input.value.length;
  const before = input.value.slice(0, pos);
  const open = before.lastIndexOf('[');
  if (open >= 0 && before.indexOf(']', open) < 0) return { start: open + 1, text: before.slice(open + 1), bracket: true, pos };
  const m = /\$?[A-Za-z_][A-Za-z0-9_]*$|\$$/.exec(before);
  if (!m) return null;
  // not inside a string
  if ((before.slice(0, m.index).match(/"/g) || []).length % 2) return null;
  return { start: m.index, text: m[0], bracket: false, pos };
}

function suggestions(input) {
  if (!input._bare && !input.value.trimStart().startsWith('=')) return [];
  const tok = tokenAt(input);
  if (!tok || (!tok.text && !tok.bracket)) return [];
  const q = tok.text.toLowerCase();
  const s = sheetInfo();
  const out = [];
  if (s) for (const c of s.columns) {
    if (c.label.toLowerCase().startsWith(q) && !(c.label === tok.text && !tok.bracket)) out.push({ kind: 'col', name: c.label, detail: c.kind, insert: tok.bracket ? c.label + ']' : formulaName(c.label) });
  }
  const dollar = tok.text.startsWith('$');
  if (!tok.bracket && (dollar || q)) for (const v of ctx.state?.values || []) {
    const n = '$' + v.name;
    if (n.toLowerCase().startsWith(dollar ? q : '$' + q) && n.toLowerCase() !== q) out.push({ kind: 'val', name: n, detail: (dateShown(v.text) ?? String(v.text)).slice(0, 18), insert: n });
  }
  if (!tok.bracket && !dollar) for (const f of ctx.functions) {
    if (f.name.toLowerCase().startsWith(q) && f.name.toLowerCase() !== q) out.push({ kind: 'fn', name: f.name, detail: `(${f.args || ''})`, help: f.help, insert: f.name + '(' });
  }
  return out.slice(0, 8);
}

function closeAssist() {
  if (popup) { popup.remove(); popup = null; }
  items = []; index = -1; navigated = false;
}

function renderAssist(input) {
  items = suggestions(input);
  if (!items.length) { closeAssist(); return; }
  if (index >= items.length) index = items.length - 1;
  if (!popup) { popup = h('div', { class: 'assist', role: 'listbox' }); document.body.append(popup); popup.addEventListener('mousedown', (e) => e.preventDefault()); }
  clear(popup);
  items.forEach((it, i) => {
    popup.append(h('div', { class: 'ai' + (i === index ? ' on' : ''), role: 'option', onClick: () => accept(input, it) },
      h('span', { class: 'an ' + it.kind, text: it.name }), h('span', { class: 'ad', text: it.detail || '' }),
      it.help ? h('span', { class: 'ah', text: it.help }) : null));
  });
  const r = input.getBoundingClientRect();
  popup.style.left = Math.min(r.left + 8, window.innerWidth - 340) + 'px';
  popup.style.top = (r.bottom + 2) + 'px';
}

function accept(input, it) {
  const tok = tokenAt(input);
  if (!tok) return;
  const v = input.value;
  input.value = v.slice(0, tok.start) + it.insert + v.slice(tok.pos);
  const p = tok.start + it.insert.length;
  input.setSelectionRange(p, p);
  closeAssist();
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.focus();
}

export function attachAssist(input, { bare = false } = {}) {
  input._bare = bare; // bare: the text is a formula without a leading =, as in a filter
  input.addEventListener('input', () => { target = input; index = -1; navigated = false; renderAssist(input); });
  input.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== input) closeAssist(); }, 0));
  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return; // an input method is still composing: Enter and Tab belong to it
    if (!popup || !items.length) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); e.stopImmediatePropagation();
      navigated = true;
      index = (index + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
      renderAssist(input);
    } else if (e.key === 'Tab' || (e.key === 'Enter' && navigated)) {
      e.preventDefault(); e.stopImmediatePropagation();
      accept(input, items[Math.max(0, index)]);
    } else if (e.key === 'Escape') {
      e.preventDefault(); e.stopImmediatePropagation(); closeAssist();
    }
  }, true);
}
