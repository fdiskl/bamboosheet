// Code panel: steps, then charts, then saved lines; all editable as plain Python.
import { h, clear, icon, downloadUrl, modKey } from './util.js';
import { ctx, mutation, call, on } from './ctx.js';
import { showMenu } from './menus.js';
import * as toast from './toast.js';
import { openExportDialog } from './export-dialog.js';
import { highlightFormula } from './formula.js';

const FX_MARK = /^(# fx ([\p{L}_][\p{L}\p{N}_]*) )("(?:\\.|[^"\\])*"|[\p{L}_][\p{L}\p{N}_]*)( )(=[\s\S]*|frozen\s*)$/u;

function fxColumns(sheetName) {
  const sheet = ctx?.state?.sheets?.find((s) => s.name === sheetName);
  return sheet?.columns || [];
}

const KW = new Set(['False', 'None', 'True', 'and', 'as', 'assert', 'break', 'class', 'continue', 'def', 'del', 'elif', 'else', 'except',
  'finally', 'for', 'from', 'global', 'if', 'import', 'in', 'is', 'lambda', 'nonlocal', 'not', 'or', 'pass', 'raise', 'return', 'try', 'while', 'with', 'yield']);
const BUILTIN = new Set(['pd', 'np', 'plt', 'print', 'len', 'range', 'list', 'dict', 'str', 'int', 'float', 'sum', 'min', 'max']);
const TOKEN = /(#[^\n]*)|([rRbBfFuU]{0,2}(?:'''[\s\S]*?(?:'''|$)|"""[\s\S]*?(?:"""|$)|'(?:\\.|[^'\\\n])*'?|"(?:\\.|[^"\\\n])*"?))|(\b\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|([A-Za-z_]\w*)|([\s\S])/y;

// Highlight Python source into a fragment of spans. Only textContent is used.
export function highlight(code) {
  const frag = document.createDocumentFragment();
  let plain = '';
  const flush = () => { if (plain) { frag.append(document.createTextNode(plain)); plain = ''; } };
  const span = (cls, text) => { flush(); const s = document.createElement('span'); s.className = cls; s.textContent = text; frag.append(s); };
  TOKEN.lastIndex = 0;
  let m;
  while (TOKEN.lastIndex < code.length && (m = TOKEN.exec(code))) {
    if (m[1]) {
      const fx = FX_MARK.exec(m[1]);
      if (fx) {
        span('t-fx-prefix', fx[1] + fx[3] + fx[4]);
        if (fx[5].startsWith('=')) {
          const wrap = document.createElement('span');
          wrap.className = 't-fx-formula';
          wrap.append(highlightFormula(fx[5], { columns: fxColumns(fx[2]) }));
          frag.append(wrap);
        } else {
          span('t-fx-frozen', fx[5]);
        }
      } else {
        span('t-com', m[1]);
      }
    }
    else if (m[2]) span('t-str', m[2]);
    else if (m[3]) span('t-num', m[3]);
    else if (m[4]) {
      const w = m[4];
      if (KW.has(w)) span('t-kw', w);
      else if (BUILTIN.has(w)) span('t-bi', w);
      else if (code[TOKEN.lastIndex] === '(') span('t-fn', w);
      else plain += w;
    } else plain += m[5];
  }
  flush();
  return frag;
}

// A line that runs past the edge fades out there, so it is clear that the block scrolls sideways.
const fades = new ResizeObserver((es) => es.forEach((e) => markScroll(e.target)));
function markScroll(pre) {
  const more = pre.scrollWidth > pre.clientWidth + 1;
  pre.classList.toggle('more-r', more && pre.scrollLeft + pre.clientWidth < pre.scrollWidth - 1);
  pre.classList.toggle('more-l', more && pre.scrollLeft > 0);
}

// Every source line in a block of its own, so that a line broken by wrapping continues indented.
function byLine(frag) {
  const out = document.createDocumentFragment();
  let line = h('span', { class: 'cl' });
  const next = () => { line.append(document.createTextNode('\n')); out.append(line); line = h('span', { class: 'cl' }); };
  for (const node of [...frag.childNodes]) {
    const text = node.textContent;
    if (!text.includes('\n')) { line.append(node); continue; }
    text.split('\n').forEach((part, i, all) => {
      if (part) { const n = node.cloneNode(false); n.textContent = part; line.append(n); }
      if (i < all.length - 1) next();
    });
  }
  out.append(line);
  return out;
}

export function codeBlock(code, cls = '') {
  const pre = h('pre', { class: 'code ' + cls });
  pre.append(byLine(highlight(code)));
  pre.addEventListener('scroll', () => markScroll(pre), { passive: true });
  fades.observe(pre);
  return pre;
}

// Editor behaviour for the code boxes: auto-indent, Tab / Shift+Tab, Tab completion, history.
const HISTORY_KEY = 'bamboosheet.history';
const loadHistory = () => { try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch { return []; } };
const pushHistory = (code) => {
  const hs = loadHistory().filter((x) => x !== code); hs.push(code);
  try { localStorage.setItem(HISTORY_KEY, JSON.stringify(hs.slice(-50))); } catch { /* ignore */ }
};

let menuEl = null, menuItems = [], menuIdx = 0, menuCb = null;
function closeComplete() { if (menuEl) { menuEl.remove(); menuEl = null; } menuItems = []; menuCb = null; }
function showComplete(ta, items, start, above) {
  closeComplete();
  menuItems = items; menuIdx = 0;
  menuEl = h('div', { class: 'assist', role: 'listbox' });
  menuEl.addEventListener('mousedown', (e) => e.preventDefault());
  const paint = () => {
    clear(menuEl);
    items.slice(0, 40).forEach((it, i) => menuEl.append(h('div', { class: 'ai' + (i === menuIdx ? ' on' : ''), role: 'option', onClick: () => { menuIdx = i; accept(); } },
      h('span', { class: 'an', text: it.text }), h('span', { class: 'ad', text: it.kind || '' }))));
  };
  const accept = () => {
    const it = menuItems[menuIdx]; if (!it) return;
    ta.setRangeText(it.text, start, ta.selectionStart, 'end');
    closeComplete(); ta.dispatchEvent(new Event('input', { bubbles: true })); ta.focus();
  };
  menuCb = { accept, move: (d) => { menuIdx = (menuIdx + d + Math.min(items.length, 40)) % Math.min(items.length, 40); paint(); } };
  paint();
  document.body.append(menuEl);
  const r = ta.getBoundingClientRect();
  menuEl.style.left = Math.min(r.left + 8, window.innerWidth - 300) + 'px';
  if (above) { menuEl.style.bottom = (window.innerHeight - r.top + 2) + 'px'; menuEl.style.maxHeight = '260px'; menuEl.style.overflow = 'auto'; }
  else menuEl.style.top = (r.bottom + 2) + 'px';
}

// A highlighted copy of the text under the textarea, whose own text is transparent: same font, padding, wrapping and scroll.
// It is redrawn on the next frame, and only when the text changed.
function underlay(ta) {
  const parent = ta.parentNode;
  if (!parent || ta._under) return;
  const wrap = h('div', { class: 'hl-wrap' });
  const pre = h('pre', { class: 'hl-under', 'aria-hidden': 'true' });
  const mt = getComputedStyle(ta).marginTop;
  parent.insertBefore(wrap, ta);
  wrap.append(pre, ta);
  wrap.style.marginTop = mt; ta.style.marginTop = '0';
  ta.classList.add('hl-on'); ta._under = pre;
  let last = null, queued = false;
  const paint = () => {
    queued = false;
    const v = ta.value;
    if (v === last) { sync(); return; }
    last = v;
    clear(pre); pre.append(highlight(v + (v.endsWith('\n') ? '\n' : '')));
    sync();
  };
  const sync = () => {
    pre.style.paddingRight = (parseFloat(getComputedStyle(ta).paddingRight) + (ta.offsetWidth - ta.clientWidth - 4)) + 'px';
    pre.scrollTop = ta.scrollTop; pre.scrollLeft = ta.scrollLeft;
  };
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(paint); } };
  ta.addEventListener('input', later);
  ta.addEventListener('scroll', sync, { passive: true });
  new ResizeObserver(later).observe(ta);
  const d = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
  Object.defineProperty(ta, 'value', { get() { return d.get.call(ta); }, set(v) { d.set.call(ta, v); later(); }, configurable: true });
  paint();
}

export function enhanceCode(ta, { run, history = false, above = false }) {
  underlay(ta);
  let hIdx = null, draft = '';
  const lineStart = (pos) => ta.value.lastIndexOf('\n', pos - 1) + 1;
  const fire = () => ta.dispatchEvent(new Event('input', { bubbles: true }));
  ta.addEventListener('blur', () => setTimeout(closeComplete, 120));
  ta.addEventListener('input', () => { if (menuEl) closeComplete(); });
  ta.addEventListener('keydown', async (e) => {
    if (e.isComposing || e.keyCode === 229) return; // an input method is still composing: Enter and Tab belong to it
    const mod = modKey(e);
    if (menuEl && menuCb) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); menuCb.move(e.key === 'ArrowDown' ? 1 : -1); return; }
      if (e.key === 'Tab' || e.key === 'Enter') { e.preventDefault(); menuCb.accept(); return; }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeComplete(); return; }
    }
    if ((mod || e.shiftKey) && e.key === 'Enter') { e.preventDefault(); run(); return; }
    const a = ta.selectionStart, b = ta.selectionEnd;
    if (e.key === 'Enter' && !mod) {
      e.preventDefault();
      const ls = lineStart(a); const line = ta.value.slice(ls, a);
      let ind = /^[ \t]*/.exec(line)[0];
      if (/:\s*$/.test(line)) ind += '    ';
      ta.setRangeText('\n' + ind, a, b, 'end'); fire(); return;
    }
    if (e.key === 'Tab') {
      e.preventDefault();
      const multi = ta.value.slice(a, b).includes('\n');
      if (e.shiftKey || multi) {
        const s0 = lineStart(a); const block = ta.value.slice(s0, b);
        const out = block.split('\n').map((l) => (e.shiftKey ? l.replace(/^( {1,4}|\t)/, '') : '    ' + l)).join('\n');
        ta.setRangeText(out, s0, b, 'select'); ta.setSelectionRange(s0, s0 + out.length); fire(); return;
      }
      const before = ta.value.slice(lineStart(a), a);
      if (a !== b || before.trim() === '' || !/[\w.\["'(]$/.test(before)) { ta.setRangeText('    ', a, b, 'end'); fire(); return; }
      const orig = ta.value;
      try {
        const r = await call('complete', { code: orig, pos: a });
        if (document.activeElement !== ta || ta.value !== orig || ta.selectionStart !== a || ta.selectionEnd !== b) return;
        if (!r.items?.length) return;
        if (r.items.length === 1) { ta.setRangeText(r.items[0].text, r.start, a, 'end'); fire(); }
        else {
          // insert the longest shared prefix first, like a shell
          let pre = r.items[0].text;
          for (const it of r.items) while (!it.text.startsWith(pre)) pre = pre.slice(0, -1);
          const typed = ta.value.slice(r.start, a);
          if (pre.length > typed.length) { ta.setRangeText(pre, r.start, a, 'end'); fire(); }
          showComplete(ta, r.items, r.start, above);
        }
      } catch { /* completion is optional */ }
      return;
    }
    if (history && !mod && !e.shiftKey && a === b) {
      const hs = loadHistory();
      if (e.key === 'ArrowUp' && !ta.value.slice(0, a).includes('\n') && hs.length) {
        e.preventDefault();
        if (hIdx === null) { draft = ta.value; hIdx = hs.length; }
        hIdx = Math.max(0, hIdx - 1); ta.value = hs[hIdx]; ta.setSelectionRange(0, 0); fire(); return;
      }
      if (e.key === 'ArrowDown' && hIdx !== null && !ta.value.slice(a).includes('\n')) {
        e.preventDefault();
        hIdx += 1;
        if (hIdx >= hs.length) { hIdx = null; ta.value = draft; } else ta.value = hs[hIdx];
        ta.setSelectionRange(ta.value.length, ta.value.length); fire(); return;
      }
    }
  });
  ta.resetHistory = () => { hIdx = null; };
}

const MIME = { png: 'image/png', svg: 'image/svg+xml', pdf: 'application/pdf' };

// The theme of the page: charts shown on screen are drawn in it. Pictures that are saved or copied are white unless asked for.
export const pageTheme = () => (document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
const themed = (body) => (pageTheme() === 'dark' ? { ...body, theme: 'dark' } : body);

// A PNG on a white (default) or dark background: the one on screen when it already has that background, else drawn again.
export async function pictureAs(bg, shown, redraw) {
  if (bg === pageTheme() || (bg === 'white' && pageTheme() === 'light') || (bg === 'dark' && pageTheme() === 'dark')) return shown;
  const r = await redraw(bg === 'dark' ? { theme: 'dark' } : {});
  return r.image;
}

export async function copyPicture(src) {
  try {
    if (!src) throw new Error('empty');
    const blob = await (await fetch(src)).blob();
    await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
    toast.info('Picture copied');
  } catch { toast.error('The browser did not allow copying the picture. Download it instead.'); }
}

function copyBtn(getText) {
  const b = h('button', { class: 'tbtn', title: 'Copy code', 'aria-label': 'Copy code', onClick: async () => {
    try { await navigator.clipboard.writeText(getText()); b.title = 'Copied'; setTimeout(() => { b.title = 'Copy code'; }, 1500); } catch { /* blocked */ }
  } }, icon('copy', 13));
  return b;
}

// "Code: sales["total"] = sales["price"] * ..." repeats the code under it: the panel names the target of the assignment.
// A step with a comment or a title keeps its own label.
function shortLabel(s) {
  if (s.op || s.params || !/^Code: /.test(s.label || '')) return s.label;
  const first = (s.code || '').split('\n').find((l) => l.trim());
  if (!first || first.trim().startsWith('#')) return s.label;
  const m = /^\s*([A-Za-z_]\w*(?:\.\w+)*(?:\[[^\]\n]*\])*)\s*=(?!=)/.exec(first);
  return m ? m[1] : s.label;
}

// A step of code with more than one statement can be cut into several.
const splittable = (s) => !s.params && (s.code || '').split('\n').filter((l) => l.trim() && !l.trim().startsWith('#')).length > 1;

const FX_OPS = new Set(['set_column', 'add_column', 'set_value']);
const FX_COL = /^# fx (\w+) ("(?:\\.|[^"\\])*")\s*(=.*)$/;
const FX_VAL = /^# fx (\w+) ([A-Za-z_]\w*)\s*(=.*)$/;
const ASSIGN_COL = /^(\w+)\s*\[([^\]]+)\]\s*=(?!=)/;
const INSERT_COL = /^(\w+)\.insert\(\s*[^,]+,\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')\s*,/;
const ASSIGN_NAME = /^([A-Za-z_]\w*)\s*=(?!=)/;

// Parse a pure formula-setting step into { key, sheet, target, isValue, formula }, or null if it should not be collapsed.
function formulaTarget(s) {
  if (!s || s.error || s.status === 'failed' || s.status === 'off') return null;
  if (s.op && !FX_OPS.has(s.op)) return null;
  const lines = (s.code || '').split('\n').map((l) => l.trim()).filter(Boolean);
  const fxLines = lines.filter((l) => l.startsWith('# fx '));
  if (fxLines.length !== 1) return null;
  const fx = fxLines[0];
  let sheet, target, isValue, formula;
  let m = FX_COL.exec(fx);
  if (m) {
    try { target = JSON.parse(m[2]); } catch { return null; }
    if (typeof target !== 'string') return null;
    sheet = m[1]; isValue = false; formula = m[3].trim();
  } else {
    m = FX_VAL.exec(fx);
    if (!m) return null;
    sheet = m[1]; target = m[2]; isValue = true; formula = m[3].trim();
  }
  const body = lines.filter((l) => !l.startsWith('#'));
  if (!body.length) return null;
  let matched = false;
  for (const line of body) {
    if (isValue) {
      const am = ASSIGN_NAME.exec(line);
      if (!am) return null;
      if (am[1] === target) matched = true;
      else if (!am[1].startsWith('_')) return null;
    } else {
      const cm = ASSIGN_COL.exec(line);
      if (cm) {
        let col = null;
        try { col = JSON.parse(cm[2].trim().replace(/^'(.*)'$/, (_, x) => '"' + x.replace(/"/g, '\\"') + '"')); } catch { return null; }
        if (cm[1] === sheet && col === target) matched = true;
        else return null;
        continue;
      }
      const im = INSERT_COL.exec(line);
      if (im) {
        let col = null;
        try { col = JSON.parse(im[2].trim().replace(/^'(.*)'$/, (_, x) => '"' + x.replace(/"/g, '\\"') + '"')); } catch { return null; }
        if (im[1] === sheet && col === target) matched = true;
        else return null;
        continue;
      }
      const am = ASSIGN_NAME.exec(line);
      if (am && am[1].startsWith('_')) continue;
      return null;
    }
  }
  if (!matched) return null;
  const key = `${sheet}\u0000${isValue ? 'v' : 'c'}\u0000${target}`;
  return { key, sheet, target, isValue, formula };
}

export class Notebook {
  constructor(root) {
    this.root = root;
    this.list = h('div', { class: 'nb-list', role: 'list', 'aria-label': 'Steps' });
    this.input = h('textarea', { class: 'nb-input', rows: 2, spellcheck: false, placeholder: 'Write pandas or pyplot code. Tab completes, Shift+Enter runs, Up recalls.', 'aria-label': 'Write pandas or pyplot code' });
    this.run = h('button', { class: 'btn primary small', title: 'Run (Shift+Enter or Ctrl+Enter). Tab completes names, Up brings back the last code.', onClick: () => this.runInput() }, 'Run');
    root.append(this.list, h('div', { class: 'nb-foot' }, this.input, h('div', { class: 'nb-foot-row' }, this.run)));
    this.els = new Map(); this.inline = null;
    this.known = null; this.state = null; this.cursor = 0; this.atEnd = true;
    this.expandedHistory = new Set(); this.stepGroup = new Map();
    enhanceCode(this.input, { run: () => this.runInput(), history: true, above: true });
    this.input.addEventListener('input', () => this.grow(this.input, 12));
    on('state', ({ state }) => this.update(state));
    // the page changes theme: the pictures are asked for again; each keeps the old one until the new one is there (no white flash)
    new MutationObserver(() => { for (const { el } of this.els.values()) if (el._c) { el._rev = null; this.renderChart(el, el._c, el._r); } })
      .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }

  focusInput() { this.input.focus(); }

  grow(ta, max) {
    ta.style.height = 'auto';
    const lh = 17;
    ta.style.height = Math.min(ta.scrollHeight, lh * max + 12) + 'px';
  }

  async runInput() {
    const code = this.input.value;
    if (!code.trim() || this.running) return; // a second Shift+Enter must not run the same code twice
    this.running = this.run.disabled = true;
    let st;
    try { st = await mutation('code', { code }); }
    finally { this.running = this.run.disabled = false; }
    if (st) { pushHistory(code); this.input.value = ''; this.input.resetHistory?.(); this.grow(this.input, 12); }
  }

  // Steps whose label or code does not contain the words typed are hidden, and the gaps between them with them.
  applyFilter(state = this.state) {
    const words = (this.stepFilter || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    let visibleSteps = 0, totalSteps = 0;
    for (const [k, e] of this.els) {
      if (k.startsWith('g:')) e.el.hidden = words.length > 0;
      else if (k.startsWith('s:')) {
        totalSteps += 1;
        const id = Number(k.slice(2));
        const grp = this.stepGroup.get(id);
        const members = grp ? grp.map((x) => x.step) : [state?.steps.find((x) => x.id === id)].filter(Boolean);
        const t = members.map((st) => (st.label + ' ' + st.code)).join(' ').toLowerCase();
        const hide = !words.every((w) => t.includes(w));
        e.el.hidden = hide;
        if (!hide) visibleSteps += 1;
      }
    }
    let note = this.list.querySelector('.step-find-note');
    if (words.length && totalSteps && !visibleSteps) {
      if (!note) { note = h('p', { class: 'nb-empty step-find-note', text: 'No step matches.' }); this.list.querySelector('.nb-sec')?.after(note); }
    } else note?.remove();
  }

  update(state) {
    const want = [];
    const seen = new Set();
    const add = (key, sig, build) => {
      let e = this.els.get(key);
      if (!e || e.sig !== sig) {
        const el = build();
        if (e && e.el.parentNode) e.el.replaceWith(el);
        e = { el, sig }; this.els.set(key, e);
      }
      seen.add(key); want.push(e.el);
      return e;
    };
    if (!state.steps.length && !state.charts.length && !state.saves?.length) add('h:none', 'none', () => h('p', { class: 'nb-empty', text: 'The code for what you do will appear here.' }));
    if (state.steps.length) {
      const many = state.steps.length > 12;   // a long script: a filter in the panel
      if (!many) this.stepFilter = '';
      add('h:steps', 'steps' + many, () => {
        const head = h('div', { class: 'nb-sec', 'data-help': 'timeline' }, h('span', { text: 'Steps' }));
        if (many) {
          const f = h('input', { type: 'text', class: 'step-find', spellcheck: false, placeholder: 'Filter the steps', 'aria-label': 'Filter the steps', value: this.stepFilter || '' });
          f.addEventListener('input', () => { this.stepFilter = f.value; this.applyFilter(); });
          f.addEventListener('keydown', (e) => { if (e.key === 'Escape' && f.value) { e.preventDefault(); e.stopPropagation(); f.value = ''; this.stepFilter = ''; this.applyFilter(); } });
          head.append(f);
        }
        return head;
      });
    } else this.stepFilter = '';
    const fresh = [];
    this.state = state;
    const n = state.steps.length;
    const cursor = Math.max(0, Math.min(n, state.cursor ?? n));
    const atEnd = state.at_end ?? cursor >= n;
    this.cursor = cursor; this.atEnd = atEnd;
    this.list.classList.toggle('tl-away', !atEnd);
    this.stepGroup.clear();
    // Group consecutive pure formula-setting steps targeting the same (sheet, column_or_value).
    const runs = [];
    state.steps.forEach((s, i) => {
      const ft = formulaTarget(s);
      const prev = runs[runs.length - 1];
      if (ft && prev && prev.target && prev.target.key === ft.key) prev.entries.push({ step: s, index: i, formula: ft.formula });
      else runs.push({ target: ft, entries: [{ step: s, index: i, formula: ft?.formula || '' }] });
    });
    runs.forEach((run) => {
      const entries = run.entries;
      const firstIdx = entries[0].index;
      const latest = entries[entries.length - 1];
      const s = latest.step;
      const i = latest.index;
      const isRun = entries.length >= 2;
      const groupKey = 'fh:' + entries[0].step.id;
      if (isRun) for (const en of entries) this.stepGroup.set(en.step.id, entries);
      const cursorInside = isRun && cursor > firstIdx && cursor <= i;
      const expanded = isRun && (this.expandedHistory.has(groupKey) || cursorInside);
      // Place the marker or gap before the card (and keep it visible if cursor sits inside the run).
      if (i === cursor || cursorInside || firstIdx === cursor) add('m', 'marker:' + atEnd + ':' + n, () => this.markerEl());
      else add('g:' + firstIdx, 'gap', () => this.gapEl(firstIdx));
      const before = this.els.has('s:' + s.id);
      const status = s.status || 'done';
      const hist = isRun ? {
        key: groupKey,
        count: entries.length,
        earlier: entries.slice(0, -1).map((en, idx) => ({ ...en, version: idx + 1 })),
        expanded,
        cursorInside,
        activeIndex: cursor - 1,
      } : null;
      const histSig = hist ? [
        hist.key, hist.count, hist.expanded, hist.cursorInside, hist.activeIndex,
        ...hist.earlier.map((en) => [en.step.id, en.formula, en.step.code, en.step.status || 'done'].join('\u0002')),
      ].join('\u0003') : '';
      const e = add('s:' + s.id, [s.label, s.code, s.output, s.op, JSON.stringify(s.params), status, s.error, ctx.effects.get(s.id)?.text, ctx.effects.get(s.id)?.warn?.join('|'), histSig].join('\u0001'), () => this.stepCell(s, status, hist));
      e.el.dataset.i = i; e.el.setAttribute('aria-posinset', i + 1); e.el.setAttribute('aria-setsize', n);
      e.el.querySelector('.tl-dot')?.setAttribute('aria-current', i === cursor - 1 ? 'step' : 'false');
      if (!before && this.known && !this.known.has('s:' + s.id)) fresh.push(e.el);
    });
    if (n) { if (cursor >= n) add('m', 'marker:' + atEnd + ':' + n, () => this.markerEl()); else add('g:' + n, 'gap', () => this.gapEl(n)); }
    if (this.inline) { // an empty code cell open at the marker: it follows the marker where it is moved
      const at = want.indexOf(this.els.get('m')?.el);
      if (at >= 0) want.splice(at + 1, 0, this.inline.el);
      seen.add('inline'); this.els.set('inline', { el: this.inline.el, sig: 'inline' });
    }
    this.updateMarkerText();
    this.applyFilter(state);
    if (state.charts.length) add('h:charts', 'charts', () => h('div', { class: 'nb-sec', text: 'Charts' }));
    for (const c of state.charts) {
      const before = this.els.has('c:' + c.id);
      const e = add('c:' + c.id, [c.label, c.code, JSON.stringify(c.params), atEnd].join('\u0001'), () => this.chartCell(c));
      e.el.classList.toggle('later', !atEnd);
      if (!before && this.known && !this.known.has('c:' + c.id)) fresh.push(e.el);
      this.renderChart(e.el, c, state.rev);
    }
    if (state.saves?.length) {
      add('h:saves', 'saves', () => h('div', { class: 'nb-sec', text: 'Saved, not rerun' }));
      state.saves.forEach((s, i) => add('v:' + i, s.label + s.code, () => h('div', { class: 'nc save' },
        h('div', { class: 'cell-head' }, h('span', { class: 'cell-label', text: s.label }), h('span', { class: 'cell-tools' }, copyBtn(() => s.code))), codeBlock(s.code))));
    }
    for (const [k, e] of this.els) if (!seen.has(k)) { e.el.remove(); this.els.delete(k); }
    want.forEach((el, i) => { if (this.list.children[i] !== el) this.list.insertBefore(el, this.list.children[i] || null); });
    const first = this.known == null;
    this.known = new Set(seen);
    if (first && !this.atEnd) requestAnimationFrame(() => this.els.get('m')?.el.scrollIntoView({ block: 'center' }));
    if (this.focusId != null) { this.els.get('s:' + this.focusId)?.el.querySelector('.tl-go')?.focus(); this.focusId = null; }
    if (fresh.length) {
      const last = fresh[fresh.length - 1];
      last.scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
      for (const el of fresh) { el.classList.add('flash'); setTimeout(() => el.classList.remove('flash'), 1400); }
    }
  }

  stepIndex(id) { return this.state.steps.findIndex((x) => x.id === id); }

  // Go to a step in the panel: scroll to it and let it flash.
  showStep(id) {
    let el = this.els.get('s:' + id)?.el;
    if (!el) {
      const grp = this.stepGroup.get(id);
      if (grp?.length) {
        this.expandedHistory.add('fh:' + grp[0].step.id);
        this.update(this.state);
        el = this.list.querySelector(`.fx-hist-item[data-id="${id}"]`) || this.els.get('s:' + grp[grp.length - 1].step.id)?.el;
      }
    }
    if (!el) return;
    el.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    el.classList.add('flash'); setTimeout(() => el.classList.remove('flash'), 1400);
  }

  // Put the marker after the first `to` steps. A step that fails on the way stops it there, and says why.
  // Quick presses and clicks: the newest wanted place is kept here, only one request is out at a time,
  // and when its answer is in, the next wanted place (if it is another) goes out. Nothing is computed from an old answer.
  goto(to) {
    if (!this.state) return Promise.resolve(null);
    this.want = to;
    if (this.going) return this.going;
    if (to === this.cursor) { this.want = null; return Promise.resolve(null); }
    this.going = (async () => {
      let st = null;
      while (this.want != null && this.want !== this.cursor) {
        const t = this.want;
        st = await mutation('goto', { to: t });
        if (!st) break;
        if (st.stopped) { toast.error(`Stopped before a step that does not work here: ${st.stopped.message}`); if (this.want === t) break; }
      }
      return st;
    })().finally(() => { this.want = null; this.going = null; });
    return this.going;
  }
  moveMarker(d) { if (this.state) return this.goto(Math.max(0, Math.min(this.state.steps.length, (this.want ?? this.cursor) + d))); }
  async move(id, to) {
    const n = this.state.steps.length;
    if (to < 0 || to >= n || to === this.stepIndex(id)) return null;
    this.focusId = id;
    return mutation('step_move', { id, to });
  }

  // "+" between two steps: puts the marker there, so the next step is inserted at that place.
  gapEl(i) {
    return h('div', { class: 'tl-gap', role: 'listitem' },
      h('button', { class: 'tl-plus', title: 'Insert a step here: put the marker here', 'aria-label': `Put the marker ${i === 0 ? 'before the first step' : 'after step ' + i}, to insert a step there`,
        onClick: () => { this.goto(i).then(() => this.openInline()); } }, '+'));
  }

  markerEl() {
    const grip = h('button', { class: 'tl-grip', 'data-sc': 'marker-back', 'data-tip-name': 'Move the marker', 'data-tip-text': 'Drag it, or press the keys to go one step back or forward', title: 'Drag to move the marker (Alt+Left, Alt+Right)', 'aria-label': 'Marker. Drag it, or press Alt+Left and Alt+Right, to go back or forward in the steps', onPointerdown: (e) => this.dragMarker(e) });
    const text = h('span', { class: 'tl-mtext' });
    const end = h('button', { class: 'btn small tl-end', 'data-sc': 'marker-end', onClick: () => this.goto(this.state.steps.length) }, 'Go to the end');
    return h('div', { class: 'tl-marker', role: 'separator', 'aria-orientation': 'horizontal' }, grip, text, end);
  }
  updateMarkerText() {
    const m = this.els.get('m')?.el; if (!m) return;
    const n = this.state.steps.length;
    m.querySelector('.tl-mtext').textContent = this.atEnd ? 'End: new steps go here' : `Step ${this.cursor} of ${n}: new steps go here`;
    m.querySelector('.tl-end').hidden = this.atEnd;
    m.classList.toggle('away', !this.atEnd);
    m.setAttribute('aria-label', this.atEnd ? 'The marker is at the end' : `The marker is after step ${this.cursor} of ${n}`);
  }

  // The gap (0..n) that a point at height y is nearest to.
  slotAt(y) {
    const steps = this.state.steps;
    let k = 0;
    for (let i = 0; i < steps.length; i++) {
      const el = this.els.get('s:' + steps[i].id)?.el; if (!el) continue;
      const r = el.getBoundingClientRect();
      if (y > r.top + r.height / 2) k = i + 1;
    }
    return k;
  }
  slotY(k) {
    const steps = this.state.steps, lr = this.list.getBoundingClientRect();
    const el = k < steps.length ? this.els.get('s:' + steps[k].id)?.el : this.els.get('s:' + steps[steps.length - 1]?.id)?.el;
    if (!el) return 0;
    const r = el.getBoundingClientRect();
    return (k < steps.length ? r.top : r.bottom) - lr.top + this.list.scrollTop;
  }
  drag(e, onMove, onEnd) {
    e.preventDefault();
    const line = this.dropLine || (this.dropLine = h('div', { class: 'tl-drop' }));
    this.list.append(line);
    document.body.classList.add('tl-dragging');
    const mm = (ev) => {
      const k = this.slotAt(ev.clientY);
      line.style.top = this.slotY(k) + 'px';
      onMove(k);
      const lr = this.list.getBoundingClientRect();
      if (ev.clientY < lr.top + 24) this.list.scrollTop -= 12; else if (ev.clientY > lr.bottom - 24) this.list.scrollTop += 12;
    };
    const mu = (ev) => {
      document.removeEventListener('pointermove', mm); document.removeEventListener('pointerup', mu); document.removeEventListener('pointercancel', mu);
      document.body.classList.remove('tl-dragging'); line.remove();
      onEnd(this.slotAt(ev.clientY), ev.type === 'pointerup');
    };
    document.addEventListener('pointermove', mm); document.addEventListener('pointerup', mu); document.addEventListener('pointercancel', mu);
    mm(e);
  }
  dragMarker(e) { this.drag(e, () => {}, (k, ok) => { if (ok) this.goto(k); }); }
  dragStep(e, s) {
    const from = this.stepIndex(s.id);
    this.drag(e, () => {}, (slot, ok) => { if (ok) this.move(s.id, slot > from ? slot - 1 : slot); });
  }

  // An empty code cell right at the marker. Shift+Enter runs it there, Escape closes it.
  openInline() {
    if (this.inline) { this.inline.ta.focus(); return; }
    const ta = h('textarea', { class: 'code-edit nb-inline-input', rows: 2, spellcheck: false, placeholder: 'Write code, or use the toolbar', 'aria-label': 'New step: write code, or use the toolbar' });
    const err = h('div', { class: 'cell-err' });
    const close = () => { if (!this.inline) return; this.inline.el.remove(); this.els.delete('inline'); this.inline = null; if (this.state) this.update(this.state); };
    let running = false;
    const run = async () => {
      const code = ta.value; if (!code.trim() || running) return;
      running = true;
      let st;
      try { st = await mutation('code', { code }); }
      finally { running = false; }
      if (st) { pushHistory(code); close(); }
    };
    const el = h('div', { class: 'nc step tl-inline', role: 'listitem' }, h('span', { class: 'tl-dot' }),
      h('div', { class: 'cell-head' }, h('span', { class: 'cell-label', text: 'New step' }), h('span', { class: 'nb-hint', text: 'Shift+Enter runs. Esc closes. The toolbar adds a step here too.' })),
      ta, err);
    this.inline = { el, ta, close };
    enhanceCode(ta, { run, history: true });
    ta.addEventListener('input', () => this.grow(ta, 12));
    ta.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !e.defaultPrevented) { e.preventDefault(); e.stopPropagation(); close(); ctx.grid?.focus(); } });
    if (this.state) this.update(this.state);
    ta.focus();
  }

  // What a command of the step menu needs to know.
  stepArgs(s) {
    if (!s || !this.state) return { step: null };
    const i = this.stepIndex(s.id);
    return { step: s, i, n: this.state.steps.length, nb: this, editable: !!(s.op && s.params && this.canEdit?.(s)), splittable: splittable(s), s: ctx.state?.sheets.find((x) => x.name === ctx.sheetName) || null };
  }
  // The step the marker is after: what a search for a step command works on.
  currentStep() {
    const steps = this.state?.steps || [];
    return steps[Math.max(0, Math.min(steps.length, this.cursor ?? steps.length) - 1)] || null;
  }

  stepMenu(s, anchor) {
    const where = anchor instanceof Element ? { anchor } : anchor;
    ctx.commands.showMenu('step', this.stepArgs(s), where);
  }

  stepCell(s, status = 'done', hist = null) {
    const code = h('div', { class: 'code-wrap' });
    const label = h('button', { class: 'cell-label tl-go', title: 'Go to just after this step', 'aria-label': 'Go to just after this step: ' + s.label,
      onClick: () => this.goto(this.stepIndex(s.id) + 1),
      onKeydown: (e) => {
        if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); this.move(s.id, this.stepIndex(s.id) + (e.key === 'ArrowUp' ? -1 : 1)); }
      } }, h('span', { text: shortLabel(s) }));
    const ctxMenu = (e) => { e.preventDefault(); this.stepMenu(s, { x: e.clientX, y: e.clientY }); };
    label.addEventListener('contextmenu', ctxMenu);
    // the dot is for a pointer: the label next to it is the same thing for a keyboard and a screen reader
    const dot = h('button', { class: 'tl-dot', 'data-help': 'step_dot', onContextmenu: ctxMenu, title: 'Go to just after this step', tabindex: -1, 'aria-hidden': 'true', onClick: () => this.goto(this.stepIndex(s.id) + 1) });
    const grip = h('span', { class: 'tl-sgrip', title: 'Drag to move this step', 'aria-hidden': 'true', onPointerdown: (e) => this.dragStep(e, s) }, '\u22ee\u22ee');
    const el = h('div', { class: 'nc step st-' + status + (hist ? ' has-fx-hist' : ''), role: 'listitem', 'data-id': s.id },
      dot,
      h('div', { class: 'cell-head' }, grip, label,
        h('span', { class: 'cell-tools' },
          s.op && s.params && this.canEdit?.(s) ? h('button', { class: 'tbtn txt edit-btn', title: 'Open the dialog again with these choices', onClick: () => this.editStep?.(s) }, 'Edit') : null,
          h('button', { class: 'tbtn txt', title: 'Edit, insert, copy the code, switch off, delete, and more', 'aria-label': 'Step menu: ' + s.label, 'aria-haspopup': 'menu', onClick: (e) => this.stepMenu(s, e.currentTarget) }, '\u22ef'))),
      code);
    if (status === 'failed') {
      el.append(h('div', { class: 'tl-fail', role: 'alert' }, h('span', { class: 'tl-fail-msg', text: s.error || 'This step does not work here.' }),
        h('span', { class: 'tl-fail-btns' },
          s.op && s.params && this.canEdit?.(s) ? h('button', { class: 'btn small', onClick: () => this.editStep?.(s) }, 'Edit') : h('button', { class: 'btn small', onClick: () => this.els.get('s:' + s.id)?.el.querySelector('pre.code')?.click() }, 'Edit'),
          h('button', { class: 'btn small', onClick: () => mutation('step_off', { id: s.id, off: true }) }, 'Switch off'),
          h('button', { class: 'btn small', onClick: () => mutation('step_delete', { id: s.id }) }, 'Delete'))));
    }
    if (splittable(s) && !/^\s*# %%/m.test(s.code || '') && (s.code.match(/\n/g) || []).length >= 3) {
      el.append(h('div', { class: 'tl-split' }, h('button', { class: 'btn small', title: 'Make each statement its own step, so you can go to any of them', onClick: () => mutation('step_split', { id: s.id }) }, 'Split into steps')));
    }
    this.showCode(el, code, s.code, 'Click to edit the code. Ctrl+Enter runs.', (text) => mutation('step_edit', { id: s.id, code: text }));
    if (s.output) el.append(h('pre', { class: 'out', text: s.output }));
    const fx = ctx.effects.get(s.id);
    if (fx?.text) el.append(h('div', { class: 'fx-line' + (fx.warn.length ? ' warn' : ''), 'data-fx': '', text: fx.warn.length ? `${fx.text}. ${fx.warn.join(' ')}` : fx.text }));
    if (hist) {
      const earlierN = hist.earlier.length;
      const toggle = h('button', {
        class: 'fx-hist-toggle',
        type: 'button',
        'aria-expanded': String(hist.expanded),
        title: hist.expanded ? 'Hide earlier formula versions' : `Show ${earlierN} earlier ${earlierN === 1 ? 'version' : 'versions'}`,
        onClick: () => {
          if (this.expandedHistory.has(hist.key)) this.expandedHistory.delete(hist.key);
          else this.expandedHistory.add(hist.key);
          if (this.state) this.update(this.state);
        },
      },
        icon('chevron', 11),
        h('span', { text: `History (${hist.count})` }),
        h('span', { class: 'fx-hist-sub', text: `${earlierN} earlier` }));
      const bar = h('div', { class: 'fx-hist-bar' }, toggle);
      el.append(bar);
      if (hist.expanded) {
        const list = h('div', { class: 'fx-hist-list', role: 'list', 'aria-label': 'Earlier formula versions' });
        for (const en of [...hist.earlier].reverse()) {
          const isCur = en.index === hist.activeIndex;
          const es = en.step;
          const item = h('div', { class: 'fx-hist-item' + (isCur ? ' is-current' : ''), role: 'listitem', 'data-id': es.id, 'aria-current': isCur ? 'step' : 'false' },
            h('div', { class: 'fx-hist-item-head' },
              h('span', { class: 'fx-hist-ver', text: `#${en.version}` }),
              isCur ? h('span', { class: 'fx-hist-cur', text: 'Current' }) : null,
              h('span', { class: 'fx-hist-formula', text: en.formula, title: es.code }),
              h('span', { class: 'fx-hist-actions' },
                h('button', { class: 'tbtn txt', type: 'button', title: 'Go to just after this version', onClick: () => this.goto(en.index + 1) }, 'Jump'),
                es.op && es.params && this.canEdit?.(es)
                  ? h('button', { class: 'tbtn txt', type: 'button', title: 'Edit this version', onClick: () => this.editStep?.(es) }, 'Edit')
                  : null,
                h('button', { class: 'tbtn txt', type: 'button', title: 'Step actions', 'aria-label': `Step menu for version #${en.version}`, 'aria-haspopup': 'menu', onClick: (e) => this.stepMenu(es, e.currentTarget) }, '\u22ef'))),
            codeBlock(es.code, 'fx-hist-code'));
          list.append(item);
        }
        el.append(list);
      }
    }
    return el;
  }

  showCode(cell, wrap, code, tip, run) {
    const show = () => {
      cell._editing = false;
      clear(wrap);
      const pre = codeBlock(code, 'editable');
      pre.title = tip; pre.tabIndex = 0;
      pre.addEventListener('click', () => { if (!getSelection().toString()) edit(); });
      pre.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === 'F2') { e.preventDefault(); edit(); } });
      wrap.append(pre);
    };
    const edit = () => {
      cell._editing = true;
      clear(wrap);
      const ta = h('textarea', { class: 'code-edit', spellcheck: false, value: code, 'aria-label': 'Edit code' });
      const err = h('div', { class: 'cell-err' });
      wrap.append(ta, err, h('div', { class: 'edit-row' }, h('span', { class: 'nb-hint', text: 'Ctrl+Enter runs. Esc cancels.' }),
        h('button', { class: 'btn small', onClick: show }, 'Cancel'), h('button', { class: 'btn primary small', onClick: go }, 'Run')));
      this.grow(ta, 30);
      ta.addEventListener('input', () => this.grow(ta, 30));
      enhanceCode(ta, { run: go });
      ta.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !e.defaultPrevented) { e.preventDefault(); e.stopPropagation(); show(); } });
      ta.focus();
      let busy = false;
      async function go() {
        if (busy) return;
        busy = true;
        err.textContent = '';
        let st;
        try { st = await run(ta.value); }
        finally { busy = false; }
        // Failed runs are shown by the toast; the editor stays open with the user's text.
        if (st) { cell._editing = false; if (wrap.isConnected) show(); }
      }
    };
    show();
  }

  chartCell(c) {
    const img = h('img', { class: 'chart-img', alt: 'Chart: ' + c.label });
    const wrap = h('div', { class: 'chart-img-wrap' }, img);
    const err = h('div', { class: 'cell-err' });
    const drawn = h('div', { class: 'chart-says', text: c.drawn || '' });
    const code = h('div', { class: 'code-wrap' });
    const el = h('div', { class: 'nc chart' },
      h('div', { class: 'cell-head' }, h('span', { class: 'cell-label', text: c.label }),
        h('span', { class: 'cell-tools' },
          c.params ? h('button', { class: 'tbtn txt', title: 'Edit the chart options', onClick: () => this.editChart?.(c) }, 'Edit') : null,
          c.params && ['line', 'area', 'bar', 'barh', 'scatter', 'hist', 'box'].includes(c.params.kind)
            ? h('button', { class: 'tbtn txt', title: 'Logarithmic Y axis on and off', 'aria-pressed': String((c.params.scale_y ?? (c.params.log_y ? 'log' : 'linear')) !== 'linear'),
              onClick: () => { const p = { ...c.params }; const on = (p.scale_y ?? (p.log_y ? 'log' : 'linear')) !== 'linear'; delete p.log_y; if (on) delete p.scale_y; else p.scale_y = 'log'; mutation('chart_update', { id: c.id, params: p }); } }, 'Log Y') : null,
          copyBtn(() => c.code),
          h('button', { class: 'tbtn', title: 'Download or copy the picture', 'aria-label': 'Download or copy the picture', 'aria-haspopup': 'menu', onClick: (e) => this.exportMenu(c, img, e.currentTarget) }, icon('download', 13)),
          h('button', { class: 'tbtn', title: 'Delete chart', 'aria-label': 'Delete chart', onClick: () => mutation('chart_delete', { id: c.id }) }, icon('trash', 13)))),
      wrap, drawn, err, code);
    el._drawn = drawn; el._img = img; el._err = err; el._rev = -1;
    img.addEventListener('click', () => { if (img.src) this.lightbox(img.src, c.label, c); });
    if (c.params) img.addEventListener('dblclick', () => { document.querySelector('.lightbox')?.click(); this.editChart?.(c); });
    this.showCode(el, code, c.code, 'Click to edit. Ctrl+Enter reruns the chart.', (text) => mutation('chart_edit', { id: c.id, code: text }));
    return el;
  }

  exportMenu(c, img, anchor) {
    const base = (c.label || 'chart').replace(/[^\w.-]+/g, '_');
    const get = async (format) => {
      try {
        const r = await call('chart_export', { id: c.id, format });
        const a = h('a', { href: `data:${MIME[format]};base64,${r.data}`, download: r.filename || `${base}.${format}` });
        document.body.append(a); a.click(); a.remove();
      } catch (e) { toast.error(e.message); }
    };
    // Quick pictures are white; the window has the size, ratio and background.
    showMenu([
      { label: 'Export picture...', sub: 'size, ratio, background', action: () => this.exportPicture(c) },
      { sep: true },
      { label: 'Download PNG', action: () => get('png') },
      { label: 'Download SVG', sub: 'vector', action: () => get('svg') },
      { label: 'Download PDF', action: () => get('pdf') },
      { sep: true },
      { label: 'Copy picture', action: async () => { try { const r = await call('chart_export', { id: c.id, format: 'png' }); copyPicture(`data:image/png;base64,${r.data}`); } catch (e) { toast.error(e.message); } } },
    ], { anchor });
  }

  exportPicture(c) {
    const p = c.params;
    openExportDialog({
      id: c.id, label: c.label, nowRatio: p ? (p.width || 8) / (p.height || 4.5) : 8 / 4.5,
      useSize: p ? ({ width, height }) => mutation('chart_update', { id: c.id, params: { ...p, width, height } }) : null,
    });
  }

  async renderChart(el, c, rev) {
    if (el._rev === rev) return;
    el._rev = rev; el._c = c; el._r = rev;
    el._tok = (el._tok || 0) + 1;
    const tok = el._tok;
    try {
      const res = await call('chart_render', themed({ id: c.id }));
      if (tok !== el._tok) return;
      if (res.image) { el._drawn.textContent = res.drawn ?? c.drawn ?? ''; el._img.src = res.image; el._err.textContent = ''; el.classList.remove('bad'); }
      else { el._err.textContent = res.error || 'The chart could not be drawn.'; el.classList.add('bad'); }
    } catch (e) {
      if (tok === el._tok) { el._err.textContent = e.message; el.classList.add('bad'); }
    }
  }

  lightbox(src, label, c) {
    const close = () => { box.remove(); document.removeEventListener('keydown', key, true); };
    const key = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
    const box = h('div', { class: 'lightbox', onClick: close, role: 'dialog', 'aria-label': label },
      h('img', { src, alt: label }),
      h('div', { class: 'lb-btns' },
        h('button', { class: 'btn', onClick: (e) => { e.stopPropagation(); downloadUrl('chart.png', src); } }, icon('download', 13), ' Download PNG'),
        h('button', { class: 'btn', onClick: (e) => { e.stopPropagation(); close(); if (c) this.exportPicture(c); } }, 'Export picture...')));
    document.addEventListener('keydown', key, true);
    document.body.append(box);
  }
}
