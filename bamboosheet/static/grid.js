// Virtualised grid: DOM only for what is on screen, in both directions.
// Header, row numbers and body are laid out from the same column offsets and the same scrollLeft,
// so they cannot drift apart. Scroll height is capped; above the cap the scroll position maps to rows.
import { highlightFormula } from './formula.js';
import { formatValue } from './numfmt.js';
import { h, add, svg, clear, clamp, fmtNum, fmtInt, icon, modKey, isMac } from './util.js';

export const ROW_H = 26;
const NAME_H = 26;
const STRIP_H = 30;
export const HEAD_H = NAME_H + STRIP_H;
const TYPE_H = 14;
const BLOCK = 200;
const CAP = 10_000_000;
const ADD_W = 44;
const MIN_W = 48;
const MAX_CACHE = 90;
const CW = 60; // columns per window when a sheet is very wide
const WIDE = 200; // from this many columns on

const FMT_KEY = 'bamboosheet.format';
function loadFmt() {
  try { return new Map(Object.entries(JSON.parse(sessionStorage.getItem(FMT_KEY) || '{}'))); } catch { return new Map(); }
}
function saveFmt(m) { try { sessionStorage.setItem(FMT_KEY, JSON.stringify(Object.fromEntries(m))); } catch { /* ignore */ } }


const NULL_TEXT = { number: 'NaN', date: 'NaT' };

export function parseTSV(text) {
  const rows = [];
  let row = [], field = '', i = 0, quoted = false, any = false;
  const n = text.length;
  while (i < n) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') {
        if (text[i + 1] === '"') { field += '"'; i += 2; continue; }
        quoted = false; i++; continue;
      }
      field += ch; i++; continue;
    }
    if (ch === '"' && field === '') { quoted = true; any = true; i++; continue; }
    if (ch === '\t') { row.push(field); field = ''; any = true; i++; continue; }
    if (ch === '\r' || ch === '\n') {
      if (ch === '\r' && text[i + 1] === '\n') i++;
      row.push(field); rows.push(row); row = []; field = ''; any = false; i++; continue;
    }
    field += ch; any = true; i++;
  }
  if (any || field !== '' || row.length) { row.push(field); rows.push(row); }
  return rows;
}

function tsvField(s) {
  return /[\t\r\n"]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

export class Grid {
  constructor(root, cb) {
    this.cb = cb;
    this.root = root;
    root.classList.add('grid');
    root.tabIndex = 0;
    root.setAttribute('role', 'grid');
    root.setAttribute('aria-label', 'Data');

    this.info = null; this.rev = 0;
    this.blocks = new Map(); this.inflight = new Set(); this.hid = new Set();
    this.profiles = new Map(); this.profInflight = new Set();
    this.userW = new Map(); this.autoW = new Map();
    this.colX = []; this.colW = []; this.totalW = 0;
    this.rowHW = 48; this.nRows = 0; this.mapped = false; this.spacerH = 0;
    this.sel = { ar: 0, ac: 0, fr: 0, fc: 0 };
    this.extra = []; // earlier ranges of a Ctrl+click selection; the active range is this.sel
    this.selEls = []; this.fillEls = [];
    this.fmt = loadFmt(); this.fmtCols = new Map();
    this.disk = null;
    this.xr = new Map(); // sheet name -> the row that is the x axis
    this.fz = new Map(); this.sentView = new Map(); this.recvView = new Map(); this.frozen = 0; this.F = 0; this.fw = 0; // columns kept in view while the others scroll
    this.hl = new Map(); this.hlCols = new Map(); // highlight rules (view only), per column
    this.tabStart = null; this.pendingReveal = null;
    this.ghost = null; // fill by example: {col, rows: Map(row -> text), differ: Set(row)}
    this.editing = null; this.renaming = null;
    this.rowEls = new Map(); this.headEls = new Map(); this.rowhEls = new Map();
    this.range = { first: 0, last: -1, c0: 0, c1: -1 };
    this.inputs = [];
    this.showTypes = false;
    this.headH = HEAD_H;

    this.scroller = h('div', { class: 'g-scroller' });
    this.spacer = h('div', { class: 'g-spacer' });
    this.view = h('div', { class: 'g-view' });
    this.corner = h('div', { class: 'g-corner', title: 'Select all' });
    this.headInner = h('div', { class: 'g-head-inner' });
    this.headFrozen = h('div', { class: 'g-head-inner g-fz-inner' });
    this.headLine = h('div', { class: 'g-fzline' });
    this.head = h('div', { class: 'g-head' }, h('div', { class: 'g-clip' }, this.headInner), h('div', { class: 'g-clip g-fzclip' }, this.headFrozen), this.headLine);
    this.headClips = this.head.querySelectorAll('.g-clip');
    this.rowhInner = h('div', { class: 'g-rowh-inner' });
    this.rowh = h('div', { class: 'g-rowh' }, this.rowhInner);
    this.bodyInner = h('div', { class: 'g-body-inner' });
    this.frozenInner = h('div', { class: 'g-body-inner g-fz-inner' });
    this.bodyLine = h('div', { class: 'g-fzline' });
    this.scrollClip = h('div', { class: 'g-clip' }, this.bodyInner);
    this.frozenClip = h('div', { class: 'g-clip g-fzclip' }, this.frozenInner);
    this.dropLine = h('div', { class: 'g-dropline' });
    this.selEl = h('div', { class: 'g-sel' });
    this.activeEl = h('div', { class: 'g-active' });
    this.fillEl = h('div', { class: 'g-fill', title: 'Drag to fill down. Numbers and dates continue the series' });
    this.fillBox = h('div', { class: 'g-fillbox' });
    this.body = h('div', { class: 'g-body' }, this.scrollClip, this.frozenClip, this.bodyLine, this.selEl, this.activeEl, this.fillBox, this.fillEl);
    this.view.append(this.corner, this.head, this.rowh, this.body, this.dropLine);
    this.spacer.append(this.view);
    this.scroller.append(this.spacer);
    root.append(this.scroller);

    this.editor = h('textarea', { class: 'g-editor', rows: 1, wrap: 'off', spellcheck: false, 'aria-label': 'Cell editor' }); // a textarea: a cell may hold line breaks
    this.full = new Map(); this.fullRev = null; // complete text of cells that arrive cut
    this.editor.style.display = 'none';
    this.edUnder = h('pre', { class: 'g-editor-under', 'aria-hidden': 'true' }); // the coloured copy of a formula, under the see-through editor
    this.edUnder.style.display = 'none';
    this.body.append(this.edUnder, this.editor);
    this.registerInput(this.editor);

    this.measure = document.createElement('canvas').getContext('2d');
    this.scroller.addEventListener('scroll', () => this.render());
    this.scroller.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });
    new ResizeObserver(() => { this.layout(); this.render(true); }).observe(this.scroller);

    this.view.addEventListener('mousedown', (e) => this.onMouseDown(e));
    this.view.addEventListener('dblclick', (e) => this.onDblClick(e));
    this.view.addEventListener('contextmenu', (e) => this.onContext(e));
    root.addEventListener('keydown', (e) => this.onKey(e));
    this.editor.addEventListener('keydown', (e) => this.onEditorKey(e));
    this.editor.addEventListener('input', () => { this.editor.classList.toggle('formula', this.isFormulaEditing()); this.positionEditor(); cb.editChange?.(this.editor.value); });
    this.editor.addEventListener('blur', () => this.onEditorBlur());
    this.editor.addEventListener('scroll', () => { this.edUnder.scrollLeft = this.editor.scrollLeft; this.edUnder.scrollTop = this.editor.scrollTop; });
    document.addEventListener('copy', (e) => this.onClipboard(e, false));
    document.addEventListener('cut', (e) => this.onClipboard(e, true));
    document.addEventListener('paste', (e) => this.onPaste(e));
    this.profTimer = null; this.fetchTimer = null;
  }

  registerInput(el) { if (!this.inputs.includes(el)) this.inputs.push(el); }

  // ---- sheet and layout ------------------------------------------------------------------

  setSheet(info, rev) {
    const same = this.info && info && this.info.name === info.name;
    this.info = info; this.rev = rev;
    if (info && 'x_row' in info) { if (info.x_row == null) this.xr.delete(info.name); else this.xr.set(info.name, info.x_row); } // the engine keeps the mark
    if (rev !== this.fullRev) { this.full.clear(); this.fullRev = rev; }
    this.applyView(info);
    if (!same) {
      this.cancelEdit(true);
      this.disk = null;
      this.blocks.clear(); this.inflight.clear(); this.profiles.clear(); this.profInflight.clear();
      this.autoW.clear();
      this.frozen = Number(info && this.fz.get(info.name)) || 0;
      this.sel = { ar: 0, ac: 0, fr: 0, fc: 0 }; this.extra = [];
      this.holdPaint();
      this.scroller.scrollLeft = 0; this.scroller.scrollTop = 0;
    }
    if (info) this.clampSel();
    this.layout();
    this.consumeSeed(info, rev);
    this.rebuildFmt();
    this.clearBody();
    this.render(true);
    this.refreshFacts();
    this.pendingSeed = null;
    if (!same) this.changed();
  }

  queueSeed(sheetName, rowsRes, profRes) {
    this.pendingSeed = { sheetName, rowsRes, profRes };
  }

  consumeSeed(info, rev) {
    const seed = this.pendingSeed;
    if (!seed || !info || seed.sheetName !== info.name) return;
    this.pendingSeed = null;
    if (seed.rowsRes && Array.isArray(seed.rowsRes.rows)) {
      const res = seed.rowsRes;
      const b = (res.start / BLOCK) | 0;
      const first = !this.blocks.size;
      const at = res.c0 ?? 0;
      const isPartialRows = res.rows.length < BLOCK && res.start + res.rows.length < this.rows;
      const full = res.c0 === undefined || (at === 0 && (res.rows[0]?.length ?? this.nCols) >= this.nCols);
      const rr = res.rev ?? rev;
      let e2 = this.blocks.get(b);
      if (isPartialRows && e2 && (e2.all || e2.wins.has((at / CW) | 0))) {
        // Merge narrow delta rows into existing cached block (e.g. 1-cell edit)
        e2.rev = rr;
        if (full && e2.all) {
          for (let i = 0; i < res.rows.length; i++) {
            const target = res.start + i - e2.start;
            if (target >= 0 && target < e2.all.length) e2.all[target] = res.rows[i];
          }
        } else if (!full) {
          const w = e2.wins.get((at / CW) | 0);
          if (w) {
            for (let i = 0; i < res.rows.length; i++) {
              const target = res.start + i - e2.start;
              if (target >= 0 && target < w.rows.length && w.rows[target]) {
                const row = res.rows[i];
                for (let c = 0; c < row.length; c++) w.rows[target][at - w.c0 + c] = row[c];
              }
            }
          }
        }
        this.releasePaint();
      } else {
        const isWholeIdx = res.index ? res.index.every((x) => /^-?\d+$/.test(x)) : true;
        if (!e2 || e2.rev < rr || e2.start !== res.start) {
          e2 = { rev: rr, start: res.start, index: res.index || null, whole: isWholeIdx, all: null, wins: new Map() };
        }
        if (full) e2.all = res.rows; else e2.wins.set((at / CW) | 0, { c0: at, rows: res.rows });
        this.blocks.set(b, e2);
        this.evict(b);
        this.autosize(res.rows, at, first);
        this.growWidths(res.rows, at);
        this.releasePaint();
      }
    }
    if (seed.profRes && Array.isArray(seed.profRes.profiles)) {
      const pr = seed.profRes;
      for (const p of pr.profiles) {
        const label = info.columns[p.col]?.label;
        if (label !== undefined) this.profiles.set(label, { rev: pr.rev ?? rev, p });
      }
    }
  }

  // ---- the view of a sheet, kept with the document (highlight rules, frozen columns, widths set by hand) -------

  viewOf(name) {
    const pre = name + '\u0000', v = {};
    const n = this.fz.get(name); if (n) v.freeze_cols = n;
    const widths = {}, hls = [];
    for (const [k, w] of this.userW) if (k.startsWith(pre)) widths[k.slice(pre.length)] = Math.round(w);
    for (const [k, r] of this.hl) if (k.startsWith(pre)) hls.push({ ...r, col: k.slice(pre.length) });
    const hidden = [...this.hid].filter((k) => k.startsWith(pre)).map((k) => k.slice(pre.length));
    if (hidden.length) v.hidden = hidden;
    if (Object.keys(widths).length) v.widths = widths;
    if (hls.length) v.highlight = hls;
    return v;
  }

  // What the engine remembers for this sheet replaces what is here, unless it is what this page sent itself.
  applyView(info) {
    if (!info) return;
    const v = info.view, json = JSON.stringify(v && Object.keys(v).length ? v : {});
    if (json === (this.recvView.get(info.name) ?? '{}')) return;
    this.recvView.set(info.name, json);
    if (json === (this.sentView.get(info.name) ?? '{}')) return; // what this page sent itself, coming back
    const pre = info.name + '\u0000';
    for (const m of [this.userW, this.hl]) for (const k of [...m.keys()]) if (k.startsWith(pre)) m.delete(k);
    for (const k of [...this.hid]) if (k.startsWith(pre)) this.hid.delete(k);
    for (const l of v?.hidden || []) this.hid.add(pre + l);
    this.fz.delete(info.name);
    if (v?.freeze_cols) this.fz.set(info.name, Number(v.freeze_cols) || 0);
    for (const [l, w] of Object.entries(v?.widths || {})) this.userW.set(pre + l, Number(w));
    for (const { col, ...r } of v?.highlight || []) this.hl.set(pre + col, r);
    this.sentView.set(info.name, json);
    this.frozen = Number(this.fz.get(info.name)) || 0;
  }

  viewChanged() {
    const name = this.info?.name; if (!name) return;
    clearTimeout(this.viewTimer);
    this.viewTimer = setTimeout(() => this.flushView(name), 400);
    if (!this.flushOnLeave) { this.flushOnLeave = true; window.addEventListener('pagehide', () => { if (this.viewTimer) this.flushView(this.pendingView); }); }
    this.pendingView = name;
  }

  flushView(name) {
    clearTimeout(this.viewTimer); this.viewTimer = 0;
    const v = this.viewOf(name), json = JSON.stringify(v);
    if (json === (this.sentView.get(name) ?? '{}')) return;
    this.sentView.set(name, json);
    this.cb.saveView?.(name, v);
  }

  // The first paint waits for the first rows so that column widths never jump after something was shown.
  holdPaint() {
    clearTimeout(this.holdTimer);
    if (!this.rows) { this.view.style.opacity = ''; return; }
    this.view.style.opacity = '0'; // not visibility: a hidden input cannot take the focus, and typing must work at once
    this.holdTimer = setTimeout(() => { this.view.style.opacity = ''; }, 900);
  }
  releasePaint() { clearTimeout(this.holdTimer); this.view.style.opacity = ''; }

  rebuildFmt() {
    this.fmtCols.clear(); const old = new Map(this.hlCols); this.hlCols.clear();
    for (let c = 0; c < this.nCols; c++) {
      const m = this.fmt.get(this.key(c)); if (m) this.fmtCols.set(c, m);
      const r = this.hl.get(this.key(c)); if (r) this.hlCols.set(c, this.prepareRule(r, old.get(c), c));
    }
  }
  getFormat(c) { return this.fmtCols.get(c) || null; }
  setFormat(c, mode) {
    const k = this.key(c);
    if (mode) this.fmt.set(k, mode); else this.fmt.delete(k);
    saveFmt(this.fmt);
    this.rebuildFmt(); this.repaintAll();
  }

  get nCols() { return this.info ? this.info.columns.length : 0; }
  // The rows shown: the loaded ones, and after them those of a big file that are read from disk when scrolled to.
  get rows() { return this.info ? Math.max(this.info.rows, this.disk && this.disk.sheet === this.info.name ? this.disk.total : 0) : 0; }
  get loadedRows() { return this.info ? this.info.rows : 0; }
  onDisk(r) { return !!this.disk && this.disk.sheet === this.info?.name && r >= this.info.rows && r < this.rows; }
  // `d` is {sheet, loaded, total} or null. When the file is longer than known before, the last block is asked for again.
  setDisk(d) {
    const was = this.disk;
    if (!d && !was) return;
    if (d && was && d.sheet === was.sheet && d.loaded === was.loaded && d.total === was.total) return;
    this.disk = d;
    if (was && d && was.sheet === d.sheet && d.total > was.total) {
      const last = ((was.total - 1) / BLOCK) | 0;
      for (const b of [...this.blocks.keys()]) if (b >= last && this.blocks.get(b).all?.length < BLOCK) this.blocks.delete(b);
    } else if (was && !d) {
      for (const b of [...this.blocks.keys()]) if (b * BLOCK >= this.info.rows) this.blocks.delete(b);
    }
    this.layout(); this.clampSel(); this.render(true); this.scheduleFetch();
    this.cb.diskChanged?.(d);
  }
  key(c) { return this.info.name + '\u0000' + (this.info.columns[c]?.label ?? c); }

  layout() {
    const info = this.info;
    this.colX = []; this.colW = [];
    let x = 0;
    for (let c = 0; c < this.nCols; c++) {
      const k = this.key(c);
      const w = this.hid.has(k) ? 0 : this.userW.get(k) ?? this.autoW.get(k) ?? 110;
      this.colX.push(x); this.colW.push(w); x += w;
    }
    this.colX.push(x); this.colW.push(ADD_W);
    this.totalW = x + (this.nCols ? ADD_W : 0);
    this.nRows = info && this.nCols ? this.rows + 1 : 0;
    this.rowHW = Math.max(44, String(Math.max(this.rows, 1)).length * 8 + 22);
    this.headH = HEAD_H + (this.showTypes ? TYPE_H : 0);
    const HH = this.headH;
    const realH = this.nRows * ROW_H;
    this.mapped = realH > CAP;
    this.spacerH = (this.mapped ? CAP : realH) + HH;
    this.spacer.style.width = (this.rowHW + this.totalW) + 'px';
    this.spacer.style.height = this.spacerH + 'px';
    const cw = this.scroller.clientWidth, ch = this.scroller.clientHeight;
    this.viewW = cw; this.viewH = ch;
    this.bodyW = Math.max(0, cw - this.rowHW); this.bodyH = Math.max(0, ch - HH);
    // Frozen columns: as many as asked for, as long as they leave most of the width to the others.
    let F = Math.min(this.frozen, this.nCols);
    while (F > 0 && this.colX[F] > this.bodyW * 0.6) F--;
    this.F = F; this.fw = F ? this.colX[F] : 0;
    const fw = this.fw, rest = Math.max(0, this.bodyW - fw);
    for (const [i, el] of [...this.headClips].entries()) el.style.cssText = i === 0 ? `left:${fw}px;width:${rest}px` : `left:0;width:${fw}px;display:${fw ? 'block' : 'none'}`;
    this.scrollClip.style.cssText = `left:${fw}px;width:${rest}px`;
    this.frozenClip.style.cssText = `left:0;width:${fw}px;display:${fw ? 'block' : 'none'}`;
    this.frozenInner.style.width = this.headFrozen.style.width = fw + 'px';
    for (const el of [this.headLine, this.bodyLine]) el.style.cssText = `left:${Math.max(0, fw - 1)}px;display:${fw ? 'block' : 'none'}`;
    this.view.style.width = cw + 'px'; this.view.style.height = ch + 'px';
    this.corner.style.cssText = `width:${this.rowHW}px;height:${HH}px`;
    this.head.style.cssText = `left:${this.rowHW}px;width:${this.bodyW}px;height:${HH}px`;
    this.rowh.style.cssText = `top:${HH}px;width:${this.rowHW}px;height:${this.bodyH}px`;
    this.body.style.cssText = `left:${this.rowHW}px;top:${HH}px;width:${this.bodyW}px;height:${this.bodyH}px`;
    this.bodyInner.style.width = this.totalW + 'px';
    this.corner.textContent = info?.index_name || '';
    this.corner.title = info?.index_name ? 'Index: ' + info.index_name + '. Click to select all' : 'Select all';
  }

  clearBody() {
    clear(this.bodyInner); clear(this.headInner); clear(this.rowhInner); clear(this.frozenInner); clear(this.headFrozen);
    this.rowEls.clear(); this.headEls.clear(); this.rowhEls.clear();
    this.range = { first: 0, last: -1, c0: 0, c1: -1 };
  }

  maxScroll() { return Math.max(0, this.spacerH - this.viewH); }
  maxT() { return Math.max(0, this.nRows - this.bodyH / ROW_H); }
  getT() {
    const st = this.scroller.scrollTop;
    if (!this.mapped) return st / ROW_H;
    const ms = this.maxScroll();
    return ms > 0 ? (st / ms) * this.maxT() : 0;
  }
  setT(t) {
    t = clamp(t, 0, this.maxT());
    if (!this.mapped) this.scroller.scrollTop = t * ROW_H;
    else { const ms = this.maxScroll(), mt = this.maxT(); this.scroller.scrollTop = mt > 0 ? (t / mt) * ms : 0; }
  }

  onWheel(e) {
    if (!this.mapped || e.ctrlKey) return;
    if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
      e.preventDefault();
      const unit = e.deltaMode === 1 ? ROW_H : 1;
      this.setT(this.getT() + (e.deltaY * unit) / ROW_H);
    }
  }

  // ---- rendering -------------------------------------------------------------------------

  colAt(x) { // x in content coordinates
    let lo = 0, hi = this.nCols;
    while (lo < hi) { const m = (lo + hi) >> 1; if (this.colX[m + 1] <= x) lo = m + 1; else hi = m; }
    return lo; // may equal nCols (the add column)
  }

  render(force) {
    if (!this.info) return;
    const sl = this.scroller.scrollLeft;
    const T = this.getT();
    const first = Math.max(0, Math.floor(T));
    const frac = T - first;
    const last = Math.min(this.nRows - 1, first + Math.ceil(this.bodyH / ROW_H));
    if (first !== this.vFirst || last !== this.vLast) { this.vFirst = first; this.vLast = last; this.cb.viewMoved?.(first, last); }
    const F = this.F, fw = this.fw;
    const c0 = this.nCols ? Math.min(Math.max(F, this.colAt(sl + fw)), this.nCols) : 0;
    const c1 = this.nCols ? Math.min(this.colAt(sl + this.bodyW), this.nCols) : -1;
    const tx = -sl - fw, ty = -frac * ROW_H;
    this.bodyInner.style.transform = `translate(${tx}px,${ty}px)`;
    this.frozenInner.style.transform = `translateY(${ty}px)`;
    this.headInner.style.transform = `translateX(${tx}px)`;
    this.rowhInner.style.transform = `translateY(${ty}px)`;

    // rows
    const drop = (el) => { el.remove(); el._f?.remove(); };
    for (const [r, el] of this.rowEls) if (r < first || r > last) { drop(el); this.rowEls.delete(r); }
    for (const [r, el] of this.rowhEls) if (r < first || r > last) { el.remove(); this.rowhEls.delete(r); }
    for (let r = first; r <= last; r++) {
      let el = this.rowEls.get(r);
      if (!el) {
        el = document.createElement('div');
        el.className = 'row' + (r === this.rows ? ' addrow' : '');
        el._cells = new Map();
        this.rowEls.set(r, el); this.bodyInner.append(el);
        if (F) { el._f = document.createElement('div'); el._f.className = el.className; this.frozenInner.append(el._f); }
        const rh = document.createElement('div');
        rh.className = 'rh' + (r === this.rows ? ' add' : '');
        rh.dataset.r = r;
        this.rowhEls.set(r, rh); this.rowhInner.append(rh);
        this.paintRowHead(rh, r);
      }
      const top = (r - first) * ROW_H + 'px';
      if (el._top !== top) { el._top = top; el.style.top = top; if (el._f) el._f.style.top = top; this.rowhEls.get(r).style.top = top; }
      this.syncCells(el, r, c0, c1);
    }
    // headers
    const hEnd = c1 >= this.nCols - 1 ? this.nCols : c1;
    for (const [c, el] of this.headEls) if (c >= F && (c < c0 || c > hEnd)) { el.remove(); this.headEls.delete(c); }
    for (let c = 0; c <= hEnd && this.nCols; c++) {
      if (c >= F && c < c0) { c = c0 - 1; continue; }
      if (!this.headEls.has(c)) {
        const el = this.makeHead(c);
        this.headEls.set(c, el); (c < F ? this.headFrozen : this.headInner).append(el);
      }
    }
    this.range = { first, last, c0, c1 };
    this.paintSelection();
    this.positionEditor();
    this.scheduleFetch();
  }

  syncCells(rowEl, r, c0, c1) {
    const cells = rowEl._cells, F = this.F;
    if (r === this.rows) return;
    for (const [c, el] of cells) if (c >= F && (c < c0 || c > c1)) { el.remove(); cells.delete(c); }
    for (let c = 0; c <= c1; c++) {
      if (c >= F && c < c0) { c = c0 - 1; continue; }
      if (cells.has(c)) continue;
      const el = document.createElement('div');
      el.style.left = this.colX[c] + 'px'; el.style.width = this.colW[c] + 'px';
      if (!this.colW[c]) el.style.display = 'none';
      this.paintCell(el, r, c);
      cells.set(c, el); (c < F ? rowEl._f : rowEl).append(el);
    }
  }

  // Columns that are drawn now: the frozen ones and those in view.
  shownCols() {
    const { c0, c1 } = this.range, out = [];
    for (let c = 0; c < Math.min(this.F, this.nCols); c++) out.push(c);
    for (let c = Math.max(c0, this.F); c <= Math.min(c1, this.nCols - 1); c++) out.push(c);
    return out;
  }

  getCell(r, c) {
    const e = this.blocks.get((r / BLOCK) | 0);
    if (!e) return undefined;
    if (e.all) { const row = e.all[r - e.start]; return row ? row[c] : undefined; }
    const w = e.wins.get((c / CW) | 0);
    if (!w) return undefined; // that part of the row is not here yet
    const row = w.rows[r - e.start];
    return row ? row[c - w.c0] : undefined;
  }

  // The loaded rows of the first block that has column c, and where they start: what column widths are judged from.
  rowsHolding(c) {
    for (const e of this.blocks.values()) {
      if (e.all) return { rows: e.all, c0: 0 };
      const w = e.wins.get((c / CW) | 0);
      if (w) return { rows: w.rows, c0: w.c0 };
    }
    return null;
  }

  paintCell(el, r, c) {
    const v = this.getCell(r, c);
    const kind = this.info.columns[c]?.kind;
    let txt = '', cls = 'cell';
    if (v === undefined) cls += ' wait';
    else if (v === null && this.ghost && this.ghost.col === c && this.ghost.rows.has(r)) { txt = this.ghost.rows.get(r); cls += ' ghost' + (this.ghost.differ.has(r) ? ' differ' : ''); }
    else if (v === null) { txt = this.showTypes ? this.nullText(c) : ''; cls += txt ? ' nul' : ' nul blank'; }
    else if (typeof v === 'object') txt = v.text + (v.long ? '…' : '');
    else if (typeof v === 'number') txt = this.fmtNumber(v, c);
    else if (typeof v === 'boolean') txt = v ? 'True' : 'False';
    else txt = v;
    const inf = kind === 'number' && (v === 'inf' || v === '-inf');
    if (inf) cls += ' inf';
    if (inf !== !!el._inf) { el._inf = inf; el.title = inf ? 'Infinite: divided by zero' : ''; }
    if (kind === 'number' || typeof v === 'number') cls += ' num';
    if (this.disk && v !== undefined && r >= this.info.rows) cls += ' ondisk';
    if (el.className !== cls) el.className = cls;
    if (el.textContent !== txt) el.textContent = txt;
    const bg = this.cellBg(c, v);
    if ((el._bg || '') !== bg) { el._bg = bg; el.style.background = bg; }
  }

  // Colour scale and data bars: view only, from the column's min and max. color-mix keeps them right in both themes.
  cellBg(c, v) {
    const o = this.hlCols.get(c);
    if (o && this.hlMatch(o, v)) return `var(--hl-${o.color || 1})`;
    const mode = this.fmtCols.get(c);
    if (!mode || typeof v !== 'number' || !Number.isFinite(v)) return '';
    const p = this.profFor(c)?.p;
    if (!p || p.min == null || p.max == null) return '';
    const lo = Number(p.min), hi = Number(p.max);
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) return '';
    const t = hi > lo ? clamp((v - lo) / (hi - lo), 0, 1) : 0.5;
    if (mode === 'scale') return `color-mix(in srgb, var(--cs-hi) ${Math.round(t * 100)}%, var(--cs-lo))`;
    const pct = Math.max(3, Math.round(t * 100));
    return `linear-gradient(to right, var(--db) ${pct}%, transparent ${pct}%)`;
  }

  // ---- highlight rules: view only. Rules that need the whole column use exact facts from the engine, or say they cannot ----

  prepareRule(r, prev, c) {
    const sig = JSON.stringify(r);
    if (prev && prev.sig === sig && prev.rev === this.rev) return prev;
    return { ...r, sig, rev: this.rev, kind: this.info.columns[c]?.kind, facts: null, error: null, promise: null };
  }

  hlMatch(o, v) {
    if (v === undefined) return false;
    if (o.rule === 'empty') return v === null;
    if (v === null) return false;
    if (typeof v === 'object' && (v.cut || v.long)) return false; // only the start of the text is here: it must not decide
    const text = typeof v === 'object' ? v.text : v;
    switch (o.rule) {
      case 'dups': return !!o.facts && o.facts.dups.has(String(text));
      case 'top': return !!o.facts && typeof v === 'number' && o.facts.threshold != null && v >= o.facts.threshold;
      case 'bottom': return !!o.facts && typeof v === 'number' && o.facts.threshold != null && v <= o.facts.threshold;
      case 'contains': return String(text).toLowerCase().includes(String(o.a ?? '').toLowerCase()) && String(o.a ?? '') !== '';
    }
    const num = o.kind === 'number';
    if (num) {
      const x = typeof v === 'number' ? v : NaN, a = Number(o.a), b = Number(o.b);
      if (!Number.isFinite(x) || o.a === '' || o.a == null || !Number.isFinite(a)) return false;
      if (o.rule === 'gt') return x > a;
      if (o.rule === 'lt') return x < a;
      if (o.rule === 'eq') return x === a;
      if (o.rule === 'between') return Number.isFinite(b) && o.b !== '' && x >= Math.min(a, b) && x <= Math.max(a, b);
      return false;
    }
    const t = String(text), a = String(o.a ?? '').trim(), b = String(o.b ?? '').trim();
    if (a === '') return false;
    if (o.rule === 'eq') return t.toLowerCase() === a.toLowerCase();
    if (o.rule === 'gt') return t > a;
    if (o.rule === 'lt') return t < a;
    if (o.rule === 'between') return b !== '' && t >= (a < b ? a : b) && t <= (a < b ? b : a);
    return false;
  }

  getHighlight(c) { const r = this.hl.get(this.key(c)); return r ? { ...r } : null; }

  // Resolves with {ok} or {ok: false, error} when exact facts about the whole column are not available.
  async setHighlight(c, rule) {
    const k = this.key(c);
    if (rule) this.hl.set(k, rule); else this.hl.delete(k);
    this.viewChanged();
    this.rebuildFmt(); this.repaintAll();
    const o = this.hlCols.get(c);
    if (!o) return { ok: true };
    await this.ensureFacts(c);
    return o.error ? { ok: false, error: o.error } : { ok: true };
  }

  refreshFacts() { for (const c of this.hlCols.keys()) this.ensureFacts(c); }

  ensureFacts(c) {
    const o = this.hlCols.get(c);
    if (!o || !['dups', 'top', 'bottom'].includes(o.rule)) return Promise.resolve();
    if (o.promise) return o.promise;
    const name = this.info.name;
    o.promise = this.cb.fetchUnique(name, c).then((res) => {
      if (this.hlCols.get(c) !== o) return;
      const vals = res.values || [];
      if (o.rule === 'dups') {
        if (!(vals.length >= res.distinct || (vals.length && vals[vals.length - 1].n === 1))) {
          o.error = `More than ${fmtInt(vals.length)} different values here are repeated, and only that many can be checked exactly. Nothing is marked rather than a wrong guess.`;
        } else o.facts = { dups: new Set(vals.filter((x) => x.n > 1).map((x) => String(x.value))) };
      } else if (vals.length < res.distinct) {
        o.error = `This column has ${fmtInt(res.distinct)} different values. Finding the exact ${o.rule === 'top' ? 'largest' : 'smallest'} needs all of them, and only ${fmtInt(vals.length)} can be checked here. Nothing is marked rather than a wrong guess.`;
      } else {
        const nums = vals.filter((x) => typeof x.value === 'number').sort((p, q) => (o.rule === 'top' ? q.value - p.value : p.value - q.value));
        let cum = 0, threshold = null;
        for (const x of nums) { cum += x.n; threshold = x.value; if (cum >= 10) break; }
        o.facts = { threshold };
      }
      this.repaintAll();
    }).catch((e) => { if (this.hlCols.get(c) === o) o.error = e.message; });
    return o.promise;
  }

  // Missing cells are empty with a faint mark. The pandas words only show next to the types.
  nullText(c) {
    const col = this.info.columns[c];
    const d = col?.dtype || '';
    if (/^(string|boolean|[A-Z])/.test(d) && !d.startsWith('datetime')) return '<NA>';
    return NULL_TEXT[col?.kind] ?? 'NaN';
  }

  // The digits after the point that most values of the column need (from the rows that are loaded). A value that needs more
  // is shown as it is, one that needs fewer is padded to this: 319.9 stays 319.9 beside a 0.0826 in another row.
  usualDigits(c) {
    if (this.digRev !== this.rev) { this.digs = new Map(); this.digRev = this.rev; }
    if (this.digs.has(c)) return this.digs.get(c);
    const count = new Map();
    let n = 0;
    for (let r = 0; r < Math.min(this.rows, 400); r++) {
      const v = this.getCell(r, c);
      if (typeof v !== 'number' || !Number.isFinite(v) || Number.isInteger(v)) continue; // whole numbers fit any digits
      const s = String(v);
      if (/e/i.test(s)) continue;
      const d = s.includes('.') ? s.length - s.indexOf('.') - 1 : 0;
      count.set(d, (count.get(d) || 0) + 1); n++;
    }
    if (n < 5) return null;
    let best = 0, top = -1;
    for (const [d, k] of count) if (k > top || (k === top && d > best)) { top = k; best = d; }
    this.digs.set(c, best);
    return best;
  }
  fmtNumber(v, c) {
    const shown = formatValue(v, this.info.columns[c]?.format); // a number format chosen for the column: for the eye only
    if (shown != null) return shown;
    const pr = this.profFor(c)?.p;
    const p = pr && pr.kind === 'number' && !/^object/.test(pr.dtype || '') ? pr.decimals : null; // a mixed column has no one count of decimals
    if (p != null && Number.isFinite(v) && Math.abs(v) < 1e15) {
      const u = this.usualDigits(c);
      if (u == null || u >= p) return v.toFixed(p);
      const s = String(v);
      const own = /e/i.test(s) ? Infinity : s.includes('.') ? s.length - s.indexOf('.') - 1 : 0;
      return own > u ? fmtNum(v) : v.toFixed(u);
    }
    return fmtNum(v);
  }

  repaintAll() {
    for (const [r, el] of this.rowEls) { if (r === this.rows) continue; for (const [c, cell] of el._cells) this.paintCell(cell, r, c); }
  }

  setShowTypes(on) {
    if (this.showTypes === on) return;
    this.showTypes = on; this.layout(); this.clearBody(); this.render(true);
  }

  paintRowHead(el, r) {
    if (r === this.rows) { el.textContent = '+'; el.title = 'Add a row'; return; }
    el.textContent = this.rowText(r);
    const d = this.rowDetail(r);
    const x = this.xRow() === r;
    el.classList.toggle('xrow', x);
    el.title = x ? `Row ${d} is the x axis` : d.includes('(') ? 'Row ' + d : '';
    el.classList.toggle('sel', this.rowSelected(r));
  }

  // ---- the row that holds the positions (the x axis) of a sheet whose rows are measurements across many columns ----
  xRow() { const n = this.info ? this.xr.get(this.info.name) : null; return n == null ? null : n; }
  setXRow(r) {
    const name = this.info?.name; if (!name) return;
    if (r == null) this.xr.delete(name); else this.xr.set(name, r);
    for (const [row, el] of this.rowhEls) if (row < this.rows) this.paintRowHead(el, row);
  }

  // ---- row numbers: 1, 2, 3 like a spreadsheet, or the pandas index -------------------------

  // An unnamed index of whole numbers (after a sort or a delete it is no longer 0, 1, 2...). Any other index is shown as it is.
  hasWholeIndex() { return !!this.info && this.info.index_kind !== 'other'; } // unnamed whole numbers, as the engine says
  showsPositions() { return this.rowMode !== 'index' && this.hasWholeIndex(); }
  setRowMode(mode) {
    if (this.rowMode === mode) return;
    this.rowMode = mode;
    for (const [r, el] of this.rowhEls) this.paintRowHead(el, r);
  }
  indexLabel(r) {
    const e = this.blocks.get((r / BLOCK) | 0);
    return e && e.index && e.index[r - e.start] !== undefined ? e.index[r - e.start] : String(r);
  }
  // The text of the row header, and the same with the index added once rows have moved: "7 (index 41)".
  rowText(r) { return this.showsPositions() ? String(r + 1) : this.indexLabel(r); }
  rowDetail(r) {
    const pos = String(r + 1), idx = this.indexLabel(r);
    return this.showsPositions() ? (idx === String(r) ? pos : `${pos} (index ${idx})`) : idx;
  }

  repaintBlock(b) {
    const lo = b * BLOCK, hi = lo + BLOCK - 1;
    for (const [r, el] of this.rowEls) {
      if (r < lo || r > hi || r === this.rows) continue;
      for (const [c, cell] of el._cells) this.paintCell(cell, r, c);
      this.paintRowHead(this.rowhEls.get(r), r);
    }
  }

  makeHead(c) {
    if (c === this.nCols) {
      const el = h('div', { class: 'hc add', title: 'Add a column', role: 'columnheader' }, icon('plus', 12));
      el.dataset.c = c; el.style.left = this.colX[c] + 'px'; el.style.width = ADD_W + 'px';
      return el;
    }
    const col = this.info.columns[c];
    const el = h('div', { class: 'hc k-' + col.kind, role: 'columnheader', title: `${col.label}  (${col.dtype})` });
    el.dataset.c = c;
    el.style.left = this.colX[c] + 'px'; el.style.width = this.colW[c] + 'px';
    if (!this.colW[c]) el.style.display = 'none';
    const name = h('span', { class: 'hname', text: col.label });
    const fx = col.formula ? h('span', { class: 'hfx', 'data-help': 'fx', title: col.formula, text: 'fx' }) : null;
    const filtered = (this.info.filters || []).some((f) => f.col === c);
    const chev = h('button', { class: 'hbtn' + (filtered ? ' on' : ''), tabindex: -1, title: filtered ? 'Filtered. Open the filter menu (Alt+Down)' : 'Filter menu (Alt+Down)',
      'aria-label': filtered ? 'Filter menu, this column is filtered' : 'Filter menu' }, icon(filtered ? 'filter' : 'chevron', filtered ? 11 : 10));
    chev.dataset.act = 'pop';
    const strip = h('div', { class: 'strip', 'data-help': 'histogram' });
    const rz = h('div', { class: 'rz' }); rz.dataset.act = 'rz';
    add(el, [h('div', { class: 'hrow' }, fx, name, chev), this.showTypes ? h('div', { class: 'htype', text: col.dtype }) : null, strip, rz]);
    this.paintStrip(el, c);
    this.paintHeadSel(el, c);
    return el;
  }

  profFor(c) { return this.profiles.get(this.info.columns[c]?.label); }

  paintStrip(el, c) {
    const strip = el.querySelector('.strip');
    if (!strip) return;
    clear(strip);
    const e = this.profFor(c);
    if (!e || !e.p) { strip.classList.add('wait'); return; }
    strip.classList.remove('wait');
    const p = e.p, w = this.colW[c] - 12;
    strip.append(stripSvg(p, w, STRIP_H - 8));
    strip.title = `${fmtInt(p.unique)} distinct, ${fmtInt(p.missing)} missing`;
  }

  paintHeadSel(el, c) {
    let colsSel = false, full = false;
    for (const s of this.selRanges()) {
      if (c < s.c0 || c > s.c1) continue;
      colsSel = true;
      if (s.r0 === 0 && s.r1 >= this.rows - 1) full = true;
    }
    el.classList.toggle('sel', colsSel);
    el.classList.toggle('full', full);
  }

  rowSelected(r) { return this.selRanges().some((s) => r >= s.r0 && r <= s.r1); }

  // The active range (the one Shift extends), and all ranges of a Ctrl+click selection.
  selRange() {
    const s = this.sel;
    return { r0: Math.min(s.ar, s.fr), r1: Math.max(s.ar, s.fr), c0: Math.min(s.ac, s.fc), c1: Math.max(s.ac, s.fc) };
  }
  selRanges() { return [...this.extra, this.selRange()]; }
  selCols() {
    const set = new Set();
    for (const r of this.selRanges()) for (let c = r.c0; c <= r.c1; c++) set.add(c);
    return [...set].sort((a, b) => a - b);
  }
  fullCol(r, c) { return r.c0 === c && r.c1 === c && r.r0 === 0 && r.r1 >= this.rows - 1; }
  fullRow(r, row) { return r.r0 === row && r.r1 === row && r.c0 === 0 && r.c1 >= this.nCols - 1; }

  // Left edge of column c in the body, frozen columns staying put.
  px(c) { return c < this.F ? this.colX[c] : this.colX[c] - this.scroller.scrollLeft; }

  // The part of columns c0..c1 that shows: what scrolls under the frozen columns is cut off.
  xExtent(c0, c1) {
    let x0 = this.px(c0), x1 = this.px(c1) + this.colW[c1];
    if (c0 >= this.F) x0 = Math.max(x0, this.fw);
    else if (c1 >= this.F) x1 = Math.max(x1, this.fw);
    return [x0, x1];
  }

  paintSelection() {
    if (!this.info || !this.nCols || !this.rows) {
      for (const el of this.selEls) el.style.display = 'none';
      this.activeEl.style.display = 'none'; this.fillEl.style.display = 'none'; return;
    }
    const ranges = this.selRanges();
    const T = this.getT();
    const lim = (v, hi) => clamp(v, -3, hi + 3);
    while (this.selEls.length < ranges.length) {
      const el = h('div', { class: 'g-sel' }); this.body.insertBefore(el, this.activeEl); this.selEls.push(el);
      const fill = h('div', { class: 'g-selfill' }); this.body.insertBefore(fill, this.scrollClip); this.fillEls.push(fill);
    }
    const last = ranges.length - 1;
    ranges.forEach((rg, i) => {
      const el = this.selEls[i];
      const { r0, r1, c0, c1 } = rg;
      const [xa, xb] = this.xExtent(c0, c1);
      const x0 = lim(xa, this.bodyW), x1 = lim(xb, this.bodyW);
      const y0 = lim((r0 - T) * ROW_H, this.bodyH), y1 = lim((r1 + 1 - T) * ROW_H, this.bodyH);
      const single = r0 === r1 && c0 === c1 && i === last;
      const vis = x1 > x0 && y1 > y0 && !single;
      if (!vis) { el.style.display = 'none'; this.fillEls[i].style.display = 'none'; return; }
      const box = `display:block;left:${x0}px;top:${y0}px;width:${x1 - x0}px;height:${y1 - y0}px`;
      el.style.cssText = box; this.fillEls[i].style.cssText = box;
    });
    for (let i = ranges.length; i < this.selEls.length; i++) { this.selEls[i].style.display = 'none'; this.fillEls[i].style.display = 'none'; }
    const { r1, c1 } = ranges[last];
    const { ar, ac } = this.sel;
    const [ax0, ax1] = this.xExtent(ac, ac);
    const ay = (ar - T) * ROW_H;
    const av = ar < this.rows && ay > -ROW_H && ay < this.bodyH && ax1 > ax0 && ax0 < this.bodyW;
    this.activeEl.style.display = av ? 'block' : 'none';
    if (av) this.activeEl.style.cssText = `display:block;left:${ax0}px;top:${ay}px;width:${ax1 - ax0}px;height:${ROW_H}px`;
    const rx = this.px(c1) + this.colW[c1], ry = (r1 + 1 - T) * ROW_H;
    const fv = !this.editing && !this.extra.length && rx > (c1 >= this.F ? this.fw : 0) + 6 && rx < this.bodyW + 1 && ry > 6 && ry < this.bodyH + 1;
    this.fillEl.style.display = fv ? 'block' : 'none';
    if (fv) { this.fillEl.style.left = (rx - 4) + 'px'; this.fillEl.style.top = (ry - 4) + 'px'; }
    for (const [c, el] of this.headEls) if (c < this.nCols) this.paintHeadSel(el, c);
    for (const [r, el] of this.rowhEls) if (r < this.rows) el.classList.toggle('sel', this.rowSelected(r));
  }

  startFill(e) {
    const range = this.selRange();
    let target = range.r1;
    const move = (ev) => {
      const q = this.bodyPoint(ev, true);
      target = clamp(q.r, range.r1, this.rows - 1);
      const T = this.getT();
      const [x0, x1] = this.xExtent(range.c0, range.c1);
      const y0 = (range.r0 - T) * ROW_H, y1 = (target + 1 - T) * ROW_H;
      this.fillBox.style.cssText = `display:block;left:${x0}px;top:${y0}px;width:${x1 - x0}px;height:${y1 - y0}px`;
    };
    const up = () => {
      document.removeEventListener('mousemove', move); document.removeEventListener('mouseup', up);
      this.fillBox.style.display = 'none';
      if (target > range.r1) this.cb.fillTo?.(range, target);
    };
    document.addEventListener('mousemove', move); document.addEventListener('mouseup', up);
  }

  // ---- data fetching ---------------------------------------------------------------------

  scheduleFetch() {
    if (this.fetchTimer) return;
    this.fetchTimer = true;
    queueMicrotask(() => { this.fetchTimer = false; this.fetchVisible(); });
  }

  fetchVisible() {
    if (!this.info || !this.nCols) return;
    const { first, last, c0, c1 } = this.range;
    const b0 = Math.max(0, (first / BLOCK) | 0), b1 = Math.min(((this.rows - 1) / BLOCK) | 0, (Math.min(last, this.rows - 1) / BLOCK) | 0);
    for (let b = b0; b <= b1; b++) this.fetchBlock(b);
    if (b1 + 1 <= ((this.rows - 1) / BLOCK) | 0 && (last % BLOCK) > BLOCK * 0.6) this.fetchBlock(b1 + 1);
    // profiles for visible columns
    const need = [];
    for (const c of this.shownCols()) {
      const label = this.info.columns[c].label;
      const e = this.profiles.get(label);
      if ((!e || e.rev < this.rev) && !this.profInflight.has(label + '@' + this.rev)) need.push(c);
    }
    if (need.length) this.fetchProfiles(need);
  }

  // A very wide sheet is fetched in windows of columns, those in view and one on each side; a narrow one whole.
  neededWindows() {
    const wide = this.nCols > WIDE;
    if (!wide) return [null];
    const { c0, c1 } = this.range, out = new Set();
    const lo = Math.max(0, ((Math.max(c0, this.F) / CW) | 0) - 1), hi = Math.min(((this.nCols - 1) / CW) | 0, ((Math.max(c1, 0) / CW) | 0) + 1);
    for (let w = lo; w <= hi; w++) out.add(w);
    for (let c = 0; c < Math.min(this.F, this.nCols); c += CW) out.add((c / CW) | 0);
    return [...out];
  }

  fetchBlock(b) {
    for (const w of this.neededWindows()) this.fetchWindow(b, w);
  }

  fetchWindow(b, w) {
    const e = this.blocks.get(b);
    if (e && e.rev >= this.rev && (e.all || w === null || e.wins.has(w))) return;
    const key = b + ':' + w + '@' + this.rev;
    if (this.inflight.has(key)) return;
    this.inflight.add(key);
    const name = this.info.name, rev = this.rev;
    const c0 = w === null ? undefined : w * CW, c1 = w === null ? undefined : Math.min(this.nCols, (w + 1) * CW);
    this.cb.fetchRows(name, b * BLOCK, BLOCK, c0, c1).then((res) => {
      this.inflight.delete(key);
      if (!this.info || this.info.name !== name) return;
      const first = !this.blocks.size;
      const wasPos = this.showsPositions();
      const at = res.c0 ?? 0, full = res.c0 === undefined || (at === 0 && res.rows[0]?.length >= this.nCols);
      let e2 = this.blocks.get(b);
      const rr = res.rev ?? rev;
      const isWholeIdx = res.index ? res.index.every((x) => /^-?\d+$/.test(x)) : true;
      if (!e2 || e2.rev < rr || e2.start !== res.start) e2 = { rev: rr, start: res.start, index: res.index || null, whole: isWholeIdx, all: null, wins: new Map() };
      if (full) e2.all = res.rows; else e2.wins.set((at / CW) | 0, { c0: at, rows: res.rows });
      this.blocks.set(b, e2);
      if (wasPos !== this.showsPositions()) for (const [r, el] of this.rowhEls) this.paintRowHead(el, r);
      this.evict(b);
      this.autosize(res.rows, at, first);
      this.growWidths(res.rows, at);
      this.releasePaint();
      this.repaintBlock(b);
      this.cb.dataLoaded?.();
      this.scheduleFetch();
    }).catch(() => { /* keep the key: do not hammer a failing request until the rev changes */ });
  }

  evict(center) {
    if (this.blocks.size <= MAX_CACHE) return;
    const keys = [...this.blocks.keys()].sort((a, b) => Math.abs(b - center) - Math.abs(a - center));
    for (const k of keys.slice(0, this.blocks.size - MAX_CACHE)) this.blocks.delete(k);
  }

  fetchProfiles(cols) {
    const name = this.info.name, rev = this.rev;
    const labels = cols.map((c) => this.info.columns[c].label);
    labels.forEach((l) => this.profInflight.add(l + '@' + rev));
    this.cb.fetchProfiles(name, cols).then((res) => {
      labels.forEach((l) => this.profInflight.delete(l + '@' + rev));
      if (!this.info || this.info.name !== name) return;
      for (const p of res.profiles) {
        const label = this.info.columns[p.col]?.label;
        if (label === undefined) continue;
        this.profiles.set(label, { rev: res.rev ?? rev, p });
      }
      for (const [c, el] of this.headEls) if (c < this.nCols) this.paintStrip(el, c);
      this.repaintAll();
      if (this.cb.profilesUpdated) this.cb.profilesUpdated();
    }).catch(() => { /* same: no retry until the rev changes */ });
  }

  profile(c) { return this.profFor(c)?.p || null; }

  // Widths only ever grow, and only for columns nobody sized: what scrolls into view (or arrives after a sort or a
  // formula) may be wider than the first rows were. A number is never cut.
  growWidths(rows, c0 = 0) {
    if (!this.info) return;
    if (!this.measureFont) {
      const cs = getComputedStyle(this.root);
      this.measureFont = `${cs.getPropertyValue('--cell-size').trim() || '12.5px'} ${cs.fontFamily}`;
    }
    this.measure.font = this.measureFont;
    let changed = false;
    const cEnd = Math.min(this.nCols, c0 + (rows[0]?.length ?? 0));
    for (let c = c0; c < cEnd; c++) {
      const k = this.key(c);
      if (this.userW.has(k) || !this.autoW.has(k)) continue;
      let m = 0, wide = false;
      for (const row of rows) {
        const v = row[c - c0];
        if (v == null) continue;
        const s = typeof v === 'object' ? v.text : typeof v === 'number' ? this.fmtNumber(v, c) : String(v);
        if (typeof v === 'number') wide = true;
        const w = this.measure.measureText(s.length > 40 && typeof v !== 'number' ? s.slice(0, 40) : s).width + 18;
        if (w > m) m = w;
      }
      const w = clamp(Math.ceil(m), 0, wide ? 480 : 300);
      if (w > this.autoW.get(k)) { this.autoW.set(k, w); changed = true; }
    }
    if (changed) { this.layout(); this.clearBody(); this.render(true); }
  }

  autosize(rows, c0 = 0, first = false) {
    if (!this.info) return;
    const cEnd = Math.min(this.nCols, c0 + (rows[0]?.length ?? 0));
    let todo = first;
    for (let c = c0; c < cEnd && !todo; c++) todo = !this.userW.has(this.key(c)) && !this.autoW.has(this.key(c));
    if (!todo) return;
    if (!this.measureFont) {
      const cs = getComputedStyle(this.root);
      this.measureFont = `${cs.getPropertyValue('--cell-size').trim() || '12.5px'} ${cs.fontFamily}`;
    }
    this.measure.font = this.measureFont;
    let changed = false;
    for (let c = c0; c < cEnd; c++) {
      const k = this.key(c);
      if (this.userW.has(k)) continue;
      const col = this.info.columns[c];
      let m = this.measure.measureText(col.label).width * 1.08 + 40 + (col.formula ? 24 : 0); // names are bold; formulas have an fx mark
      if (this.autoW.has(k)) { // a column that became a formula needs room for the mark
        const w = clamp(Math.ceil(m), 64, 300);
        if (w > this.autoW.get(k)) { this.autoW.set(k, w); changed = true; }
        continue;
      }
      const n = Math.min(rows.length, 60);
      for (let i = 0; i < n; i++) {
        const v = rows[i][c - c0];
        const s = v == null ? 'NaN' : typeof v === 'object' ? v.text : typeof v === 'number' ? fmtNum(v) : String(v);
        m = Math.max(m, this.measure.measureText(s.length > 40 ? s.slice(0, 40) : s).width + 18);
      }
      this.autoW.set(k, clamp(Math.ceil(m), 64, 300)); changed = true;
    }
    if (changed) {
      // Columns to the left may get another width: what is on screen stays where it is, the selected column first of all.
      const sl = this.scroller.scrollLeft, ac = this.sel?.ac ?? -1;
      const inView = ac >= this.F && this.colX[ac] >= sl + this.fw && this.colX[ac] + this.colW[ac] <= sl + this.bodyW;
      const keep = inView ? ac : this.colAt(sl + this.fw), was = this.colX[keep];
      this.layout();
      if (sl > 0 && was !== undefined && this.colX[keep] !== was) this.scroller.scrollLeft = sl + this.colX[keep] - was;
      this.rebuildFmt(); this.clearBody(); this.render(true);
      if (inView && sl > 0) this.reveal(null, ac);
      if (this.pendingReveal) { const p = this.pendingReveal; this.pendingReveal = null; this.reveal(p.r, p.c); }
    }
  }

  // ---- hit testing -----------------------------------------------------------------------

  bodyPoint(e, clampIn) {
    const rect = this.body.getBoundingClientRect();
    let x = e.clientX - rect.left, y = e.clientY - rect.top;
    if (clampIn) { x = clamp(x, 0, this.bodyW - 1); y = clamp(y, 0, this.bodyH - 1); }
    const sl = this.scroller.scrollLeft, T = this.getT();
    return { c: this.colAt(x < this.fw ? x : x + sl), r: Math.floor(T + y / ROW_H), x, y };
  }

  // ---- mouse -----------------------------------------------------------------------------

  onMouseDown(e) {
    if (e.button === 2 || (isMac && e.ctrlKey && !e.metaKey)) return; // context menu handler decides; on a Mac Ctrl+click is the right button
    const t = e.target;
    if (t.closest('.g-editor') || t.closest('.hname-input')) return;
    e.preventDefault();
    if (t.closest('.g-fill') && this.info) { this.startFill(e); return; }
    if (this.renaming) this.finishRename(false);
    const formula = this.isFormulaEditing();
    if (!formula && this.editing) this.commitEdit(null);
    if (!this.editing) this.root.focus({ preventScroll: true });
    if (!this.info) return;
    const ctrl = modKey(e);

    const headEl = t.closest('.hc');
    if (headEl) return this.onHeadDown(e, headEl, formula, ctrl);
    if (t.closest('.g-corner')) { this.selectAll(); return; }
    const rh = t.closest('.rh');
    if (rh) {
      const r = +rh.dataset.r;
      if (r === this.rows) { this.cb.addRow(); return; }
      if (formula) return;
      this.startRowDrag(e, r, ctrl);
      return;
    }
    if (!t.closest('.g-body')) return;
    const p = this.bodyPoint(e, false);
    if (p.r >= this.rows) { if (this.nCols) this.cb.addRow(); return; }
    const c = Math.min(p.c, this.nCols - 1), r = Math.max(0, p.r);
    if (formula) { this.insertColumnName(c); return; }
    if (ctrl && !e.shiftKey) {
      // Ctrl+click on a cell that is a range of its own removes it, anywhere else it adds a range.
      const i = this.extra.findIndex((x) => x.r0 === r && x.r1 === r && x.c0 === c && x.c1 === c);
      if (i >= 0) { this.extra.splice(i, 1); this.setSel(this.sel.ar, this.sel.ac, this.sel.fr, this.sel.fc, false, 'keep'); return; }
      const cur = this.selRange();
      if (cur.r0 === r && cur.r1 === r && cur.c0 === c && cur.c1 === c && this.extra.length) { this.popRange(); return; }
      this.setSel(r, c, r, c, true, 'add');
      this.startDrag((ev) => {
        const q = this.bodyPoint(ev, true);
        this.setSel(this.sel.ar, this.sel.ac, Math.min(q.r, this.rows - 1), Math.min(q.c, this.nCols - 1), true, 'keep');
      });
      return;
    }
    this.setSel(e.shiftKey ? this.sel.ar : r, e.shiftKey ? this.sel.ac : c, r, c, true, e.shiftKey && this.extra.length ? 'keep' : 'reset');
    this.startDrag((ev) => {
      const q = this.bodyPoint(ev, true);
      this.setSel(this.sel.ar, this.sel.ac, Math.min(q.r, this.rows - 1), Math.min(q.c, this.nCols - 1), true, e.shiftKey && this.extra.length ? 'keep' : 'reset');
    });
  }

  visibleRows() { return { first: this.vFirst ?? 0, last: this.vLast ?? 0 }; }

  // Grey values shown in the empty cells of a column before they are accepted.
  setGhost(g) { this.ghost = g; this.repaintAll(); }

  // ---- frozen columns ----------------------------------------------------------------------

  frozenCount() { return this.F; }

  // Hidden columns stay in the data and in every export; only the view leaves them out (kept with the other view settings).
  hideColumns(cols) {
    if (!this.info) return;
    for (const c of cols) this.hid.add(this.key(c));
    this.viewChanged(); this.relayout();
  }
  showHidden() {
    const pre = this.info.name + '\u0000';
    for (const k of [...this.hid]) if (k.startsWith(pre)) this.hid.delete(k);
    this.viewChanged(); this.relayout();
  }
  hiddenCount() { const pre = this.info ? this.info.name + '\u0000' : ''; let n = 0; for (const k of this.hid) if (k.startsWith(pre)) n++; return n; }
  relayout() { this.layout(); this.clearBody(); this.render(true); }
  setFrozen(n) {
    if (!this.info) return;
    this.frozen = Math.max(0, Math.min(n, this.nCols));
    if (this.frozen) this.fz.set(this.info.name, this.frozen); else this.fz.delete(this.info.name);
    this.viewChanged();
    this.scroller.scrollLeft = 0;
    this.layout(); this.clearBody(); this.render(true);
  }

  // Does the column hold any value? Judged from what is loaded.
  columnHasValues(c) {
    const p = this.profFor(c)?.p;
    if (p) return p.count > 0;
    for (let r = 0; r < Math.min(this.rows, BLOCK * this.blocks.size); r++) { const v = this.getCell(r, c); if (v != null) return true; }
    return false;
  }

  // Drop the active range and go back to the one before it.
  popRange() {
    const prev = this.extra.pop();
    if (!prev) return;
    this.setSel(prev.r0, prev.c0, prev.r1, prev.c1, false, 'keep');
  }

  onHeadDown(e, el, formula, ctrl) {
    const c = +el.dataset.c;
    if (c === this.nCols) { this.cb.addColumn(); return; }
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'rz') { this.startResize(e, c); return; }
    if (act === 'pop') { this.cb.popover(c, el); return; }
    if (formula) { this.insertColumnName(c); return; }
    if (!this.rows) { this.setSel(0, c, 0, c); return; }
    const last = this.rows - 1;
    if (ctrl && !e.shiftKey) {
      const i = this.extra.findIndex((x) => this.fullCol(x, c));
      if (i >= 0) { this.extra.splice(i, 1); this.setSel(this.sel.ar, this.sel.ac, this.sel.fr, this.sel.fc, false, 'keep'); return; }
      if (this.extra.length && this.fullCol(this.selRange(), c)) { this.popRange(); return; }
      this.setSel(0, c, last, c, 'col', 'add');
      this.startDrag((ev) => {
        const q = this.bodyPoint(ev, true);
        this.setSel(0, c, last, Math.min(q.c, this.nCols - 1), 'col', 'keep');
      });
      return;
    }
    // A column that is already the whole selection can be dragged to another place.
    if (!e.shiftKey && !this.extra.length && this.fullCol(this.selRange(), c) && this.nCols > 1) { this.startMove(e, c); return; }
    const anchor = e.shiftKey ? this.sel.ac : c;
    this.setSel(0, anchor, last, c, 'col', e.shiftKey && this.extra.length ? 'keep' : 'reset');
    this.startDrag((ev) => {
      const q = this.bodyPoint(ev, true);
      this.setSel(0, anchor, last, Math.min(q.c, this.nCols - 1), 'col', e.shiftKey && this.extra.length ? 'keep' : 'reset');
    });
  }

  // Drag a selected column header: past a small threshold a line shows where it will land.
  startMove(e, c) {
    const x0 = e.clientX, y0 = e.clientY;
    let moving = false, to = c;
    const el = this.headEls.get(c);
    const update = (ev) => {
      const q = this.bodyPoint(ev, true);
      const col = Math.min(q.c, this.nCols - 1);
      const left = this.px(col), mid = left + this.colW[col] / 2;
      const boundary = q.x > mid ? col + 1 : col;       // the line sits before this column
      to = boundary > c ? boundary - 1 : boundary;
      const lx = this.rowHW + (boundary < this.F || boundary === 0 ? this.colX[boundary] : Math.max(this.fw, this.colX[boundary] - this.scroller.scrollLeft));
      this.dropLine.style.cssText = `display:${to === c ? 'none' : 'block'};left:${lx - 1}px;top:0;height:${this.headH + this.bodyH}px`;
    };
    const move = (ev) => {
      if (!moving) {
        if (Math.hypot(ev.clientX - x0, ev.clientY - y0) < 6) return;
        moving = true; this.root.classList.add('moving-col'); el?.classList.add('moving');
      }
      update(ev);
    };
    const end = () => {
      this.dropLine.style.display = 'none'; this.root.classList.remove('moving-col'); el?.classList.remove('moving');
      if (moving && to !== c) this.cb.moveColumn?.(c, to);
    };
    this.startDrag(move, end);
  }

  startRowDrag(e, r, ctrl) {
    if (!this.nCols) return;
    const lastC = this.nCols - 1;
    if (ctrl && !e.shiftKey) {
      const i = this.extra.findIndex((x) => this.fullRow(x, r));
      if (i >= 0) { this.extra.splice(i, 1); this.setSel(this.sel.ar, this.sel.ac, this.sel.fr, this.sel.fc, false, 'keep'); return; }
      if (this.extra.length && this.fullRow(this.selRange(), r)) { this.popRange(); return; }
      this.setSel(r, 0, r, lastC, 'row', 'add');
      this.startDrag((ev) => {
        const q = this.bodyPoint(ev, true);
        this.setSel(r, 0, clamp(q.r, 0, this.rows - 1), lastC, 'row', 'keep');
      });
      return;
    }
    const anchor = e.shiftKey ? this.sel.ar : r;
    this.setSel(anchor, 0, r, lastC, 'row', e.shiftKey && this.extra.length ? 'keep' : 'reset');
    this.startDrag((ev) => {
      const q = this.bodyPoint(ev, true);
      this.setSel(anchor, 0, clamp(q.r, 0, this.rows - 1), lastC, 'row', e.shiftKey && this.extra.length ? 'keep' : 'reset');
    });
  }

  selectAll() {
    if (!this.rows || !this.nCols) return;
    this.setSel(0, 0, this.rows - 1, this.nCols - 1, false);
  }

  startDrag(move, end) {
    let last = null, timer = null;
    const tick = () => {
      if (!last) return;
      const rect = this.body.getBoundingClientRect();
      let dx = 0, dy = 0;
      if (last.clientX < rect.left) dx = last.clientX - rect.left;
      else if (last.clientX > rect.right) dx = last.clientX - rect.right;
      if (last.clientY < rect.top) dy = last.clientY - rect.top;
      else if (last.clientY > rect.bottom) dy = last.clientY - rect.bottom;
      if (dx) this.scroller.scrollLeft += dx;
      if (dy) this.setT(this.getT() + dy / ROW_H / 2);
      if (dx || dy) { this.render(); move(last); }
    };
    const mm = (ev) => { last = ev; move(ev); if (!timer) timer = setInterval(tick, 40); };
    const mu = () => {
      document.removeEventListener('mousemove', mm); document.removeEventListener('mouseup', mu);
      clearInterval(timer);
      end?.();
    };
    document.addEventListener('mousemove', mm); document.addEventListener('mouseup', mu);
  }

  startResize(e, c) {
    const k = this.key(c), x0 = e.clientX, w0 = this.colW[c];
    this.root.classList.add('resizing');
    let raf = 0;
    const mm = (ev) => {
      const w = clamp(w0 + ev.clientX - x0, MIN_W, 800);
      this.userW.set(k, w);
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; this.layout(); this.clearBody(); this.render(true); });
    };
    const mu = () => {
      document.removeEventListener('mousemove', mm); document.removeEventListener('mouseup', mu);
      this.root.classList.remove('resizing');
      this.viewChanged();
      this.layout(); this.clearBody(); this.render(true);
    };
    document.addEventListener('mousemove', mm); document.addEventListener('mouseup', mu);
  }

  autoFitColumn(c) {
    this.userW.delete(this.key(c)); this.autoW.delete(this.key(c));
    this.viewChanged();
    const held = this.rowsHolding(c);
    if (held) this.autosize(held.rows, held.c0);
  }

  onDblClick(e) {
    const t = e.target;
    if (t.closest('.rz')) { this.autoFitColumn(+t.closest('.hc').dataset.c); return; }
    const head = t.closest('.hc');
    if (head && !t.closest('[data-act]') && +head.dataset.c < this.nCols) { this.startRename(+head.dataset.c); return; }
    if (t.closest('.g-body') && !this.editing) {
      const p = this.bodyPoint(e, false);
      if (p.r < this.rows && p.c < this.nCols) this.beginEdit(null);
    }
  }

  onContext(e) {
    e.preventDefault();
    if (!this.info) return;
    const t = e.target;
    const head = t.closest('.hc');
    const rh = t.closest('.rh');
    const ranges = this.selRanges();
    if (head && +head.dataset.c < this.nCols) {
      const c = +head.dataset.c;
      if (!ranges.some((x) => c >= x.c0 && c <= x.c1 && x.r0 === 0 && x.r1 >= this.rows - 1)) this.setSel(0, c, Math.max(0, this.rows - 1), c, 'col');
      this.cb.menu({ kind: 'col', x: e.clientX, y: e.clientY, col: c });
    } else if (rh && +rh.dataset.r < this.rows) {
      const r = +rh.dataset.r;
      if (!ranges.some((x) => r >= x.r0 && r <= x.r1 && x.c0 === 0 && x.c1 >= this.nCols - 1)) this.setSel(r, 0, r, this.nCols - 1, 'row');
      this.cb.menu({ kind: 'row', x: e.clientX, y: e.clientY, row: r });
    } else if (t.closest('.g-body')) {
      const p = this.bodyPoint(e, false);
      if (p.r >= this.rows || p.c >= this.nCols) return;
      if (!ranges.some((x) => p.r >= x.r0 && p.r <= x.r1 && p.c >= x.c0 && p.c <= x.c1)) this.setSel(p.r, p.c, p.r, p.c);
      this.cb.menu({ kind: 'cell', x: e.clientX, y: e.clientY, row: p.r, col: p.c });
    }
  }

  // ---- selection -------------------------------------------------------------------------

  clampSel() {
    const s = this.sel, mr = Math.max(0, this.rows - 1), mc = Math.max(0, this.nCols - 1);
    // A jump that made the sheet shorter: remember where the cell was, and go back to it when the rows are back.
    const name = this.info?.name;
    if (this.lostSel && this.lostSel.name === name && this.lostSel.at.ar <= mr && this.lostSel.at.fr <= mr && this.lostSel.at.ac <= mc && this.lostSel.at.fc <= mc
        && s.ar === this.lostSel.now.ar && s.ac === this.lostSel.now.ac && s.fr === this.lostSel.now.fr && s.fc === this.lostSel.now.fc) { Object.assign(s, this.lostSel.at); this.lostSel = null; }
    else if (s.ar > mr || s.fr > mr) {
      const at = { ...s };
      const keep = this.lostSel && this.lostSel.name === name ? this.lostSel.at : at;
      const now = { ar: clamp(s.ar, 0, mr), ac: clamp(s.ac, 0, mc), fr: clamp(s.fr, 0, mr), fc: clamp(s.fc, 0, mc) };
      this.lostSel = { name, at: keep, now };
    }
    s.ar = clamp(s.ar, 0, mr); s.fr = clamp(s.fr, 0, mr); s.ac = clamp(s.ac, 0, mc); s.fc = clamp(s.fc, 0, mc);
    this.extra = this.extra.filter((x) => x.r0 <= mr && x.c0 <= mc).map((x) => ({ r0: x.r0, c0: x.c0, r1: Math.min(x.r1, mr), c1: Math.min(x.c1, mc) }));
  }

  // mode: 'reset' starts a new selection, 'add' keeps the active range as an earlier one (Ctrl+click), 'keep' only changes the active range.
  setSel(ar, ac, fr, fc, reveal = true, mode = 'reset') {
    if (!this.info || !this.nCols) return;
    if (mode === 'reset') this.extra = [];
    else if (mode === 'add') this.extra.push(this.selRange());
    this.tabStart = null; this.lostSel = null;
    this.sel = { ar, ac, fr, fc };
    this.clampSel();
    const prevSL = this.scroller.scrollLeft, prevST = this.scroller.scrollTop;
    if (reveal === 'col') this.reveal(null, this.sel.fc);
    else if (reveal === 'row') this.reveal(this.sel.fr, null);
    else if (reveal) this.reveal(this.sel.fr, this.sel.fc);
    if (this.scroller.scrollLeft === prevSL && this.scroller.scrollTop === prevST) {
      this.paintSelection();
    }
    this.changed();
  }

  changed() { this.cb.selectionChange?.(this.selRange(), this.selRanges()); }

  reveal(r, c) {
    if (!this.info || !this.nCols) return;
    if (r != null && r < this.rows) {
      const T = this.getT(), vis = this.bodyH / ROW_H;
      if (r < T) this.setT(r); else if (r + 1 > T + vis - 0.02) this.setT(r + 1 - vis + 0.02);
    }
    if (c != null && c >= this.F) {
      const sl = this.scroller.scrollLeft, fw = this.fw;
      if (this.colX[c] < sl + fw) this.scroller.scrollLeft = Math.max(0, this.colX[c] - fw);
      else if (this.colX[c] + this.colW[c] > sl + this.bodyW) this.scroller.scrollLeft = Math.min(this.colX[c] - fw, this.colX[c] + this.colW[c] - this.bodyW);
    }
    this.render();
  }

  select(r0, c0, r1 = r0, c1 = c0) { this.setSel(r0, c0, r1, c1); }

  focus() { this.root.focus({ preventScroll: true }); }

  // ---- keyboard --------------------------------------------------------------------------

  onKey(e) {
    if (e.target !== this.root || !this.info || !this.nCols) return;
    const ctrl = modKey(e), shift = e.shiftKey;
    const s = this.sel;
    const key = e.key;
    const move = (dr, dc) => {
      e.preventDefault();
      const rr = shift ? s.fr : s.ar, cc = shift ? s.fc : s.ac;
      const nr = clamp(rr + dr, 0, this.rows - 1), nc = clamp(cc + dc, 0, this.nCols - 1);
      if (shift) this.setSel(s.ar, s.ac, nr, nc, true, this.extra.length ? 'keep' : 'reset');
      else this.setSel(nr, nc, nr, nc);
    };
    if (e.altKey && key === 'ArrowDown') { e.preventDefault(); this.reveal(null, s.ac); const el = this.headEls.get(s.ac); if (el) this.cb.popover(s.ac, el); return; }
    const page = Math.max(1, Math.floor(this.bodyH / ROW_H) - 1);
    switch (key) {
      case 'ArrowUp': return move(ctrl ? -1e12 : -1, 0);
      case 'ArrowDown': return move(ctrl ? 1e12 : 1, 0);
      case 'ArrowLeft': return move(0, ctrl ? -1e12 : -1);
      case 'ArrowRight': return move(0, ctrl ? 1e12 : 1);
      case 'PageUp': return move(-page, 0);
      case 'PageDown': return move(page, 0);
      case 'Home': e.preventDefault(); if (ctrl) return shift ? this.setSel(s.ar, s.ac, 0, 0) : this.setSel(0, 0, 0, 0); return move(0, -1e12);
      case 'End': e.preventDefault(); if (ctrl) return shift ? this.setSel(s.ar, s.ac, this.rows - 1, this.nCols - 1) : this.setSel(this.rows - 1, this.nCols - 1, this.rows - 1, this.nCols - 1); return move(0, 1e12);
      case 'Tab': e.preventDefault(); return this.tabMove(shift ? -1 : 1);
      case 'Enter':
        e.preventDefault();
        // After Tab, Tab, Enter the cursor goes back to the column the row was started in, as in Excel.
        if (this.tabStart != null && !shift) { const nr = clamp(s.ar + 1, 0, this.rows - 1), nc = this.tabStart; return this.setSel(nr, nc, nr, nc); }
        return move(shift ? -1 : 1, 0);
      case 'F2': e.preventDefault(); return this.beginEdit(null);
      case 'Delete': case 'Backspace': e.preventDefault(); return this.cb.clearSel(this.selRanges());
      case 'Escape': if (this.extra.length) { const r = this.selRange(); this.setSel(r.r0, r.c0, r.r1, r.c1, false); } return;
    }
    if (key === ' ' && (ctrl || shift) && !e.altKey) {
      e.preventDefault();
      const rs = this.selRanges();
      const [first, ...rest] = rs.map((x) => (ctrl ? [0, x.c0, this.rows - 1, x.c1] : [x.r0, 0, x.r1, this.nCols - 1]));
      this.setSel(...first, ctrl ? 'col' : 'row');
      for (const x of rest) this.setSel(...x, false, 'add');
      return;
    }
    if (ctrl) {
      const k = key.toLowerCase();
      if (k === 'a') { e.preventDefault(); this.selectAll(); }
      else if (k === 'd') { e.preventDefault(); this.cb.fillDown(this.selRanges()); }
      else if (k === 'f' && !shift) { e.preventDefault(); this.cb.find?.(); }
      else if (k === 'l' && shift) { e.preventDefault(); this.cb.filterCol(s.ac); }
      else if (k === 'e' && !shift) { e.preventDefault(); this.cb.fillByExample?.(s.ac); }
      return;
    }
    if (key === '?') return; // opens the shortcuts sheet
    if (key.length === 1 && !e.altKey) { e.preventDefault(); this.beginEdit(key); }
  }

  tabMove(d) {
    const s = this.sel;
    let r = s.ar, c = s.ac + d;
    if (c >= this.nCols) { c = 0; r = Math.min(this.rows - 1, r + 1); }
    if (c < 0) { c = this.nCols - 1; r = Math.max(0, r - 1); }
    const start = this.tabStart ?? s.ac;
    this.setSel(r, c, r, c);
    this.tabStart = start;
  }

  // ---- editing ---------------------------------------------------------------------------

  // What F2 and the formula bar show: the formula of a live formula column, else the exact value.
  editText(r, c) {
    const f = this.info?.columns[c]?.formula;
    return f ? f : this.rawValue(r, c);
  }

  // A cell the engine cut short (a very long text): editing needs the complete text, which is fetched first.
  isCut(r, c) { const v = this.getCell(r, c); return !!v && typeof v === 'object' && !!(v.cut || v.long); }
  async fullText(r, c) {
    const k = r + ':' + c;
    if (this.full.has(k)) return this.full.get(k);
    const rev = this.rev;
    const text = await this.cb.fetchCell(this.info.name, r, c);
    if (rev === this.rev) this.full.set(k, text);
    return text;
  }

  rawValue(r, c) {
    const v = this.getCell(r, c);
    if (v == null) return '';
    if (typeof v === 'object') return (v.cut || v.long) && this.full.has(r + ':' + c) ? this.full.get(r + ':' + c) : v.text;
    if (typeof v === 'boolean') return v ? 'True' : 'False';
    return String(v);
  }

  isEditing() { return !!this.editing; }
  isFormulaEditing() { return !!this.editing && this.editor.value.trimStart().startsWith('='); }

  beginEdit(text, opts = {}) {
    if (!this.info || !this.nCols || !this.rows) return;
    const { ar: r, ac: c } = this.sel;
    if (this.onDisk(r) && this.cb.diskOnly?.(r)) return; // a row that is only on disk: say so, with the way to load it
    if (this.editing) { if (text != null) this.editor.value = text; return; }
    if (text == null && this.isCut(r, c) && !this.full.has(r + ':' + c) && !this.info.columns[c]?.formula) { this.beginCutEdit(r, c, opts); return; }
    // what the editor holds right after it was given the text is what "unchanged" means (line ends are normalised)
    this.editor.value = this.editText(r, c);
    const orig = this.editor.value;
    this.editing = { r, c, orig };
    this.editor.value = text ?? orig;
    this.editor.classList.toggle('formula', this.isFormulaEditing());
    this.editor.style.display = 'block';
    this.positionEditor();
    if (opts.focus !== false) {
      this.editor.focus({ preventScroll: true });
      const end = this.editor.value.length; this.editor.setSelectionRange(end, end); // like F2 in a spreadsheet: the caret goes to the end
    }
    this.cb.editStart?.({ r, c, text: this.editor.value, orig });
  }

  // The complete text is fetched before the editor opens. Keys typed meanwhile are kept and applied to it.
  async beginCutEdit(r, c, opts) {
    const ed = this.editing = { r, c, orig: null, loading: true, keys: [] };
    this.editor.value = '';
    this.editor.readOnly = true;
    this.editor.placeholder = 'Loading the whole text\u2026';
    this.editor.style.display = 'block';
    this.positionEditor();
    if (opts.focus !== false) this.editor.focus({ preventScroll: true });
    let text;
    try { text = await this.fullText(r, c); } catch (e) {
      if (this.editing === ed) { this.editor.readOnly = false; this.editor.placeholder = ''; this.cancelEdit(); }
      this.cb.editFailed?.(e.message);
      return;
    }
    if (this.editing !== ed) return;
    this.editor.readOnly = false; this.editor.placeholder = '';
    this.editor.value = text;
    ed.orig = this.editor.value; ed.loading = false;
    if (ed.keys.length) {
      this.editor.setSelectionRange(text.length, text.length);
      for (const k of ed.keys) {
        const v = this.editor.value;
        if (k === 'Backspace') this.editor.value = v.slice(0, -1); else this.editor.value = v + k;
      }
      this.editor.setSelectionRange(this.editor.value.length, this.editor.value.length);
    } else if (opts.focus !== false) this.editor.setSelectionRange(text.length, text.length);
    this.positionEditor();
    this.cb.editStart?.({ r, c, text: this.editor.value, orig: ed.orig });
    this.cb.editChange?.(this.editor.value);
  }

  setEditText(text) {
    if (!this.editing) this.beginEdit(text, { focus: false });
    else { this.editor.value = text; this.editor.classList.toggle('formula', this.isFormulaEditing()); }
  }

  positionEditor() {
    if (!this.editing) return;
    const { r, c } = this.editing;
    const T = this.getT();
    const y = (r - T) * ROW_H;
    const minX = c >= this.F ? this.fw : 0;
    const base = Math.max(this.colW[c], 140);
    const need = this.textNeed();
    // it grows to the right with the text, over the next cells, up to the edge of the table area; when that is not enough it moves
    // left to make room (the formula bar shows the same text), and a text longer than the whole area is wrapped and grows downward
    let x = this.px(c), w = Math.max(base, Math.min(need, this.bodyW - x));
    const room = Math.max(base, Math.min(need, 640, this.bodyW - minX));
    if (need > this.bodyW - x && w < room) { x = Math.max(minX, Math.min(x, this.bodyW - room)); w = room; }
    const wrap = need > w;
    const on = y > -ROW_H && y < this.bodyH && x + w > minX && x < this.bodyW;
    // several lines: it grows downward, to at most eight lines, then scrolls
    const rows = this.editor.value.split('\n').length;
    this.editor.classList.toggle('wrap', wrap); this.edUnder.classList.toggle('wrap', wrap);
    let hgt = rows <= 1 && !wrap ? ROW_H : Math.min(8, rows) * 21 + 5;
    if (wrap) {   // as many lines as the text takes at this width
      this.editor.style.cssText = `display:block;left:${x}px;top:${y}px;width:${w}px;height:0px`;
      hgt = Math.min(8 * 21 + 5, Math.max(ROW_H, this.editor.scrollHeight + 4));
    }
    const scrolls = wrap ? this.editor.scrollHeight + 4 > hgt + 1 : rows > 8;
    this.editor.style.cssText = `display:${on ? 'block' : 'none'};left:${x}px;top:${y}px;width:${w}px;height:${hgt}px;overflow-y:${scrolls ? 'auto' : 'hidden'}`;
    this.paintEditor(on, x, y, w, hgt);
  }

  // The width the text of the editor needs: the longest line, the padding and the borders, and a little room for the caret.
  textNeed() {
    const cs = getComputedStyle(this.editor);
    const ctx2 = (this._mc ||= document.createElement('canvas').getContext('2d'));
    ctx2.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    let wide = 0;
    for (const line of this.editor.value.split('\n')) wide = Math.max(wide, ctx2.measureText(line).width);
    return Math.ceil(wide) + 2 * 2 + 2 * 6 + 10;
  }

  paintEditor(on, x, y, w, hgt) {
    const u = this.edUnder, hl = on && this.isFormulaEditing();
    this.editor.classList.toggle('hl', hl);
    if (!hl) { u.style.display = 'none'; return; }
    u.style.cssText = `display:block;left:${x}px;top:${y}px;width:${w}px;height:${hgt}px`;
    if (u._text !== this.editor.value) { u._text = this.editor.value; clear(u); u.append(highlightFormula(u._text)); }
    u.scrollTop = this.editor.scrollTop; u.scrollLeft = this.editor.scrollLeft;
  }

  insertIntoEditor(text) {
    if (!this.editing) return;
    const ae = document.activeElement;
    const el = this.inputs.includes(ae) ? ae : this.editor;
    const a = el.selectionStart ?? el.value.length, b = el.selectionEnd ?? a;
    el.value = el.value.slice(0, a) + text + el.value.slice(b);
    el.setSelectionRange(a + text.length, a + text.length);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    if (el !== this.editor) { this.editor.value = el.value; }
  }

  // Alt+Enter typed in the formula bar: a line break at its caret.
  insertIntoEditorFrom(el) {
    const a = el.selectionStart, b = el.selectionEnd;
    el.setRangeText('\n', a, b, 'end');
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }

  insertColumnName(c) {
    const label = this.info.columns[c].label;
    const name = /^[A-Za-z_][A-Za-z0-9_]*$/.test(label) ? label : '[' + label + ']';
    this.insertIntoEditor(name);
  }

  onEditorKey(e) {
    if (e.isComposing || e.keyCode === 229) return; // an input method is still composing: Enter and Tab belong to it
    e.stopPropagation();
    if (e.defaultPrevented) return; // autocomplete took it
    if (this.editing?.loading) {
      if (e.key === 'Escape') { e.preventDefault(); this.cancelEdit(); }
      else if (!modKey(e) && !e.altKey && (e.key.length === 1 || e.key === 'Backspace')) { e.preventDefault(); this.editing.keys.push(e.key); }
      else e.preventDefault();
      return;
    }
    if (e.key === 'Enter' && e.altKey) { e.preventDefault(); this.insertIntoEditor('\n'); }
    else if (e.key === 'Enter') { e.preventDefault(); this.commitEdit(e.shiftKey ? 'up' : 'down'); }
    else if (e.key === 'Tab') { e.preventDefault(); this.commitEdit(e.shiftKey ? 'left' : 'right'); }
    else if (e.key === 'Escape') { e.preventDefault(); this.cancelEdit(); }
    else if (modKey(e) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'e') {
      e.preventDefault();
      const c = this.editing.c, done = this.commitEdit(null);
      this.cb.fillByExample?.(c, done);
    }
  }

  onEditorBlur() {
    if (!this.editing) return;
    // Focus moved to the formula bar or autocomplete: keep editing.
    setTimeout(() => {
      if (!this.editing) return;
      const ae = document.activeElement;
      if (this.inputs.includes(ae) || ae?.closest?.('.assist')) return;
      this.commitEdit(null, false);
    }, 0);
  }

  commitEdit(dir, refocus = true) {
    if (!this.editing) return;
    const { r, c, orig, loading } = this.editing;
    const text = this.editor.value;
    this.endEdit();
    const done = !loading && text !== orig ? this.cb.commit(r, c, text) : null;
    if (dir) {
      const sideways = dir === 'right' || dir === 'left';
      const start = sideways ? this.tabStart ?? c : null;
      const nr = clamp(r + (dir === 'down' ? 1 : dir === 'up' ? -1 : 0), 0, this.rows - 1);
      const nc = dir === 'down' && this.tabStart != null ? this.tabStart : clamp(c + (dir === 'right' ? 1 : dir === 'left' ? -1 : 0), 0, this.nCols - 1);
      this.setSel(nr, nc, nr, nc);
      this.tabStart = start;
    }
    if (refocus) this.focus();
    return done;
  }

  cancelEdit(silent) {
    if (!this.editing) return;
    this.endEdit();
    if (!silent) this.focus();
  }

  endEdit() {
    this.editing = null;
    this.editor.readOnly = false; this.editor.placeholder = '';
    this.editor.style.display = 'none';
    this.edUnder.style.display = 'none'; this.editor.classList.remove('hl');
    this.cb.editEnd?.();
  }

  // ---- column rename ---------------------------------------------------------------------

  startRename(c) {
    const el = this.headEls.get(c);
    if (!el) return;
    const name = el.querySelector('.hname');
    const input = h('input', { class: 'hname-input', value: this.info.columns[c].label, spellcheck: false, 'aria-label': 'Column name' });
    name.replaceWith(input);
    this.renaming = { c, input, name };
    input.focus(); input.select();
    input.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { e.preventDefault(); this.finishRename(false); }
      else if (e.key === 'Escape') { e.preventDefault(); this.finishRename(true); }
    });
    input.addEventListener('blur', () => { if (this.renaming) this.finishRename(false); });
  }

  finishRename(cancel) {
    const r = this.renaming; if (!r) return;
    this.renaming = null;
    const value = r.input.value;
    r.input.replaceWith(r.name);
    this.focus();
    if (!cancel && value !== this.info.columns[r.c].label && value.trim() !== '') this.cb.rename(r.c, value);
  }

  // ---- clipboard -------------------------------------------------------------------------

  clipboardActive() {
    return this.info && this.nCols && !this.editing && !this.renaming && document.activeElement === this.root;
  }

  localText(range) {
    const { r0, r1, c0, c1 } = range;
    if ((r1 - r0 + 1) * (c1 - c0 + 1) > 500_000) return null;
    const out = [];
    for (let r = r0; r <= r1; r++) {
      const line = [];
      for (let c = c0; c <= c1; c++) {
        const v = this.getCell(r, c);
        if (v === undefined || (v && typeof v === 'object' && (v.cut || v.long))) return null;
        line.push(v === null ? '' : tsvField(typeof v === 'object' ? v.text : typeof v === 'boolean' ? (v ? 'True' : 'False') : String(v)));
      }
      out.push(line.join('\t'));
    }
    return out.join('\n');
  }

  onClipboard(e, cut) {
    if (!this.clipboardActive()) return;
    e.preventDefault();
    if (this.extra.length) { this.cb.multiRange?.(cut ? 'Cut' : 'Copy'); return; }
    const range = this.selRange();
    const text = this.localText(range);
    if (text != null) {
      e.clipboardData.setData('text/plain', text);
      this.cb.copied?.(range, text);
      if (cut) this.cb.clearSel([range]);
    } else {
      Promise.resolve(this.cb.copyRemote(range)).then((ok) => { if (ok && cut) this.cb.clearSel([range]); });
    }
  }

  onPaste(e) {
    if (!this.clipboardActive()) return;
    e.preventDefault();
    const text = e.clipboardData.getData('text/plain');
    if (!text) return;
    this.cb.paste(parseTSV(text), this.selRange());
  }
}

// Distribution strip: a tiny histogram, or the top values, with a mark for missing values.
export function stripSvg(p, w, hgt) {
  w = Math.max(24, w || 0);
  const bars = p.bars || [];
  const missW = p.missing > 0 ? 6 : 0;
  const bw = Math.max(20, w - missW - (missW ? 3 : 0));
  const max = Math.max(1, ...bars.map((b) => b.n));
  const n = Math.max(1, bars.length + (p.other ? 1 : 0));
  const step = Math.min(bw / n, 16);
  const s = svg('svg', { width: w, height: hgt, viewBox: `0 0 ${w} ${hgt}`, class: 'strip-svg', 'aria-hidden': 'true' });
  s.append(svg('line', { x1: 0, x2: bw, y1: hgt - 0.5, y2: hgt - 0.5, class: 'base' }));
  bars.forEach((b, i) => {
    const bh = b.n > 0 ? Math.max(1.5, (b.n / max) * (hgt - 2)) : 0;
    s.append(svg('rect', { x: (i * step + 0.5).toFixed(2), y: (hgt - 1 - bh).toFixed(2), width: Math.max(1, step - 1).toFixed(2), height: bh.toFixed(2), class: 'bar' }));
  });
  if (p.other) {
    const bh = Math.max(1.5, (Math.min(p.other, max) / max) * (hgt - 2));
    s.append(svg('rect', { x: (bars.length * step + 0.5).toFixed(2), y: (hgt - 1 - bh).toFixed(2), width: Math.max(1, step - 1).toFixed(2), height: bh.toFixed(2), class: 'bar other' }));
  }
  if (missW) {
    const total = (p.count || 0) + p.missing;
    const frac = total ? p.missing / total : 0;
    const mh = Math.max(3, frac * (hgt - 2));
    s.append(svg('rect', { x: w - missW, y: hgt - 1 - mh, width: missW, height: mh, rx: 1, class: 'miss' }));
  }
  return s;
}
