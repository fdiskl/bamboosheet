// "Export picture": a chart as a file in the size and ratio wanted. The picture is laid out new for the size (not stretched).
// Left: the live preview in the true ratio, with handles to drag. Right: ratio and size. One row below: text, resolution, format, background.
import { h, clear, debounce, icon, downloadUrl } from './util.js';
import { call } from './ctx.js';
import * as toast from './toast.js';
import { modal } from './dialogs.js';
import { moreOptions } from './more.js';

const KEY = 'bamboosheet.export';
// Changing the unit keeps the number of pixels at the chosen resolution: 1920 px at 300 dpi = 6.4 in = 16.26 cm.
const toInches = (v, unit, dpi) => (unit === 'px' ? v / dpi : unit === 'cm' ? v / 2.54 : v);
const fromInches = (v, unit, dpi) => (unit === 'px' ? v * dpi : unit === 'cm' ? v * 2.54 : v);
const convert = (v, from, to, dpi) => fromInches(toInches(v, from, dpi), to, dpi);
const DEC = { px: 0, cm: 2, in: 2 };
const rnd = (x, u) => Number(x.toFixed(DEC[u]));
const MIME = { png: 'image/png', svg: 'image/svg+xml', pdf: 'application/pdf' };
const RATIOS = [['16:9', 16 / 9], ['4:3', 4 / 3], ['3:2', 3 / 2], ['1:1', 1], ['4:5', 4 / 5], ['9:16', 9 / 16]];
const READY = [
  ['Full HD slide, 1920 x 1080 px', { unit: 'px', w: 1920, h: 1080 }],
  ['Square post, 1080 x 1080 px', { unit: 'px', w: 1080, h: 1080 }],
  ['Story, 1080 x 1920 px', { unit: 'px', w: 1080, h: 1920 }],
  ['A4 page width, 16 cm', { unit: 'cm', w: 16 }],
  ['One journal column, 8.5 cm', { unit: 'cm', w: 8.5 }],
  ['Two journal columns, 17.5 cm', { unit: 'cm', w: 17.5 }],
];
const TEXTS = [['small', 'Small'], ['normal', 'Normal'], ['large', 'Large']];

const load = () => { try { return JSON.parse(localStorage.getItem(KEY) || '{}') || {}; } catch { return {}; } };
const save = (s) => { try { localStorage.setItem(KEY, JSON.stringify({ w: s.w, h: s.h, unit: s.unit, r: s.r, lock: s.lock })); } catch { /* ignore */ } };

// "21:9", "21/9", "2.33", "21 x 9" -> a number, or null.
export function parseRatio(t) {
  const m = /^\s*(\d+(?:[.,]\d+)?)\s*(?:[:/x]\s*(\d+(?:[.,]\d+)?))?\s*$/i.exec(t || '');
  if (!m) return null;
  const a = parseFloat(m[1].replace(',', '.')), b = m[2] ? parseFloat(m[2].replace(',', '.')) : 1;
  return a > 0 && b > 0 ? a / b : null;
}
const ratioText = (r) => {
  for (const [t, v] of RATIOS) if (Math.abs(v - r) < 0.004) return t;
  for (let b = 1; b <= 20; b++) { const a = Math.round(r * b); if (a && Math.abs(a / b - r) < 0.004) return `${a}:${b}`; }
  return String(Number(r.toFixed(3)));
};

// opts: { id | params, label, nowRatio, useSize(inches) }
export function openExportDialog(opts = {}) {
  const mem = load();
  const nowRatio = opts.nowRatio || 16 / 9;
  const s = {
    unit: ['px', 'cm', 'in'].includes(mem.unit) ? mem.unit : 'px',
    w: mem.w > 0 ? mem.w : 1600, h: mem.h > 0 ? mem.h : Math.round(1600 / nowRatio),
    lock: mem.lock !== false, r: mem.r > 0 ? mem.r : null,
    text: 'normal', dpi: 300, format: 'png', bg: 'light',   // white each time
  };
  if (!mem.w) { s.r = nowRatio; }
  if (!s.r) s.r = s.w / s.h;
  let result = null;   // the last preview reply
  let tok = 0;
  let showCode = false;

  const m = modal({ title: 'Export picture', width: 1800, className: 'xp' });
  m.body.classList.add('xp-body');

  // ---- the preview
  const img = h('img', { class: 'xp-img', alt: 'Preview of the picture' });
  const chip = h('div', { class: 'xp-chip' });
  const frame = h('div', { class: 'xp-frame' }, img, chip);
  const grip = (cls, label) => h('div', { class: 'xp-grip ' + cls, 'aria-label': label, title: label });
  const gse = grip('se', 'Drag to change the size. Hold Shift to do the opposite of the lock.'), ge = grip('e', 'Drag to change the width'), gs = grip('s', 'Drag to change the height');
  frame.append(ge, gs, gse);
  const stage = h('div', { class: 'xp-stage' }, frame);
  const hint = h('div', { class: 'xp-hint', text: 'Drag the corner or an edge to change the size. Shift does the opposite of the lock.' });

  // ---- ratio and size
  const wIn = h('input', { class: 'xp-num', type: 'text', inputmode: 'decimal', 'aria-label': 'Width', spellcheck: false });
  const hIn = h('input', { class: 'xp-num', type: 'text', inputmode: 'decimal', 'aria-label': 'Height', spellcheck: false });
  const lockBtn = h('button', { class: 'tbtn xp-lock', type: 'button', onClick: () => { ownShown = false; s.lock = !s.lock; if (s.lock) s.r = s.w / s.h; sync(); changed(); } });
  const unitSel = h('select', { 'aria-label': 'Unit' }, ...[['px', 'px'], ['cm', 'cm'], ['in', 'inches']].map(([v, t]) => h('option', { value: v, text: t })));
  // One list for what people want to say first: a ratio, or a ready-made size. The ready sizes set the unit and the size, so the list then shows their ratio.
  const ratioSel = h('select', { 'aria-label': 'Size' },
    h('optgroup', { label: 'Ratio' },
      h('option', { value: 'now', text: 'As the chart' }),
      ...RATIOS.map(([t]) => h('option', { value: t, text: t })),
      h('option', { value: 'free', text: 'Free' }), h('option', { value: 'own', text: 'Your own...' })),
    h('optgroup', { label: 'Ready sizes' }, ...READY.map(([t], i) => h('option', { value: 'ready:' + i, text: t }))));
  const ownIn = h('input', { class: 'xp-own', type: 'text', placeholder: 'e.g. 21:9', 'aria-label': 'Your own ratio', spellcheck: false });
  const err = h('div', { class: 'xp-err', role: 'alert' });
  let ownShown = false;

  const num = (t) => { const x = parseFloat(String(t).replace(',', '.')); return x > 0 && isFinite(x) ? x : null; };
  const setW = (x) => { s.w = rnd(x, s.unit); if (s.lock && s.r) s.h = rnd(s.w / s.r, s.unit); };
  const setH = (x) => { s.h = rnd(x, s.unit); if (s.lock && s.r) s.w = rnd(s.h * s.r, s.unit); };
  wIn.addEventListener('change', () => { const x = num(wIn.value); if (x) { setW(x); changed(); } sync(); });
  hIn.addEventListener('change', () => { const x = num(hIn.value); if (x) { setH(x); changed(); } sync(); });
  unitSel.addEventListener('change', () => {
    const from = s.unit;
    s.unit = unitSel.value;
    s.w = rnd(convert(s.w, from, s.unit, s.dpi), s.unit);
    s.h = rnd(convert(s.h, from, s.unit, s.dpi), s.unit);
    if (!s.w) s.w = 1; if (!s.h) s.h = 1;
    sync(); changed();
  });
  ratioSel.addEventListener('change', () => {
    const v = ratioSel.value;
    if (v.startsWith('ready:')) { ready(Number(v.slice(6))); return; }
    if (v === 'free') { s.lock = false; ownShown = false; }
    else if (v === 'own') { ownShown = true; sync(); ownIn.focus(); return; }
    else {
      ownShown = false;
      s.r = v === 'now' ? nowRatio : RATIOS.find(([t]) => t === v)[1];
      s.lock = true; s.h = rnd(s.w / s.r, s.unit);
    }
    sync(); changed();
  });
  const takeOwn = () => {
    const r = parseRatio(ownIn.value);
    ownShown = false;
    if (!r) { ownIn.classList.add('bad'); return; }
    ownIn.classList.remove('bad');
    if (s.lock && Math.abs(r - s.r) < 1e-9 * r + 0.0005) { sync(); return; }   // blur after Enter: nothing new
    s.r = r; s.lock = true; s.h = rnd(s.w / r, s.unit);
    sync(); changed();
  };
  ownIn.addEventListener('change', () => { if (!ownIn.hidden) takeOwn(); });
  ownIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); takeOwn(); } });
  const ready = (i) => {
    const p = READY[i]?.[1];
    if (!p) return;
    const keep = s.w / s.h;
    ownShown = false;
    s.unit = p.unit; s.w = p.w;
    if (p.h) { s.h = p.h; s.r = s.w / s.h; s.lock = true; }
    else { s.r = s.lock && s.r ? s.r : keep; s.h = rnd(s.w / s.r, s.unit); s.lock = true; }
    sync(); changed();
  };

  // ---- the row below
  const textSel = h('select', { 'aria-label': 'Text size' }, ...TEXTS.map(([v, t]) => h('option', { value: v, text: t })));
  const dpiSel = h('select', { 'aria-label': 'Resolution' }, ...[150, 300, 600].map((d) => h('option', { value: String(d), text: d + ' dpi' })));
  const fmtSel = h('select', { 'aria-label': 'Format' }, ...[['png', 'PNG'], ['svg', 'SVG'], ['pdf', 'PDF']].map(([v, t]) => h('option', { value: v, text: t })));
  const bgSel = h('select', { 'aria-label': 'Background' }, ...[['light', 'White'], ['dark', 'Dark'], ['transparent', 'Transparent']].map(([v, t]) => h('option', { value: v, text: t })));
  textSel.value = s.text; dpiSel.value = String(s.dpi);
  textSel.addEventListener('change', () => { s.text = textSel.value; changed(); });
  dpiSel.addEventListener('change', () => { s.dpi = Number(dpiSel.value); changed(); });
  fmtSel.addEventListener('change', () => { s.format = fmtSel.value; sync(); changed(); });
  bgSel.addEventListener('change', () => { s.bg = bgSel.value; sync(); changed(); });
  const lab = (t, el, cls = '') => h('label', { class: 'xp-f ' + cls }, h('span', { text: t }), el);
  fmtSel.setAttribute('aria-label', 'Format');
  const dpiField = lab('Resolution', dpiSel, 'xp-dpi');
  // Unit, text size and background are right for most pictures: they wait under More options
  const more = moreOptions({ id: 'dialog.export', children: [h('div', { class: 'xp-row' }, lab('Unit', unitSel), lab('Text size', textSel), lab('Background', bgSel), dpiField)] });
  const countSet = () => more.setCount([s.unit !== 'px', s.text !== 'normal', s.bg !== 'light', s.dpi !== 300 && physical() && s.format === 'png'].filter(Boolean).length);
  const row = more.el;

  const line = h('div', { class: 'xp-line', 'aria-live': 'polite' });
  const codeBox = h('pre', { class: 'code xp-code' });
  const noteBox = h('div', { class: 'xp-note' });
  const codeWrap = h('div', { class: 'xp-codewrap' }, noteBox, codeBox,
    h('button', { class: 'btn small', type: 'button', onClick: async () => { try { await navigator.clipboard.writeText(result?.code || ''); toast.info('Code copied'); } catch { toast.error('The browser did not allow copying.'); } } }, icon('copy', 12), ' Copy code'));

  const side = h('div', { class: 'xp-side' },
    h('div', { class: 'xp-sec' }, h('div', { class: 'xp-lab', text: 'Size' }), ratioSel, ownIn,
      h('div', { class: 'xp-size' }, wIn, lockBtn, hIn), err),
    h('div', { class: 'xp-sec' }, h('div', { class: 'xp-lab', text: 'Format' }), fmtSel));
  m.body.append(h('div', { class: 'xp-top' }, h('div', { class: 'xp-left' }, stage, hint), side), row, line, codeWrap);

  // ---- state to screen
  const physical = () => s.unit !== 'px';
  function sync() {
    const isPng = s.format === 'png';
    wIn.value = String(s.w); hIn.value = String(s.h); unitSel.value = s.unit;
    lockBtn.replaceChildren(icon(s.lock ? 'lock' : 'unlock', 13));
    lockBtn.title = lockBtn.ariaLabel = s.lock ? 'The ratio is kept. Click to change width and height freely.' : 'Width and height are free. Click to keep the ratio.';
    lockBtn.setAttribute('aria-pressed', String(s.lock));
    let sel = 'free';
    if (s.lock) {
      const t = ratioText(s.r);
      sel = RATIOS.some(([x]) => x === t) ? t : Math.abs(s.r - nowRatio) < 0.004 ? 'now' : 'own';
    }
    if (ownShown) sel = 'own';
    ratioSel.value = sel;
    ownIn.hidden = sel !== 'own';
    // what the person typed stays (21:9, not 7:3) as long as it is still the ratio
    if (sel === 'own' && document.activeElement !== ownIn && !(parseRatio(ownIn.value) && Math.abs(parseRatio(ownIn.value) - s.r) < 0.004)) ownIn.value = ratioText(s.r);
    dpiField.hidden = !(physical() && isPng);
    frame.classList.toggle('checker', s.bg === 'transparent');
    copyBtn.disabled = !isPng;
    countSet();
    layout();
    summary();
  }
  function summary() {
    const fmt = s.format.toUpperCase();
    let t;
    if (s.format === 'png') {
      const px = result?.pixels && result._ok ? result.pixels : [Math.round(convert(s.w, s.unit, 'px', s.dpi)), Math.round(convert(s.h, s.unit, 'px', s.dpi))];
      t = `${px[0]} x ${px[1]} pixels, ${fmt}`;
    } else t = `${s.w} x ${s.h} ${s.unit === 'in' ? 'inches' : s.unit}, ${fmt}`;
    line.textContent = t;
  }
  // The frame in the true ratio, as large as the stage allows. While dragging outwards it shrinks to stay inside; it settles when let go.
  let scale = 1;
  const room = () => ({ w: Math.max(120, stage.clientWidth - 20), h: Math.max(120, stage.clientHeight - 20) });
  function layout() {
    const a = room();
    scale = Math.min(a.w / s.w, a.h / s.h);
    frame.style.width = Math.max(40, s.w * scale) + 'px';
    frame.style.height = Math.max(30, s.h * scale) + 'px';
  }
  const ro = new ResizeObserver(() => { if (!dragging) { layout(); later(); } });
  ro.observe(stage);

  // ---- drag the corner or an edge
  let dragging = false, endDrag = null;
  const drag = (kind) => (e) => {
    e.preventDefault();
    const start = { x: e.clientX, y: e.clientY, w: s.w, h: s.h }, k = scale;   // pointer distance to size, at the scale the drag began with
    dragging = true; frame.classList.add('dragging');
    e.currentTarget.setPointerCapture?.(e.pointerId);
    const move = (ev) => {
      let w = start.w, hh = start.h;
      const dx = ev.clientX - start.x, dy = ev.clientY - start.y;
      const least = s.unit === 'px' ? 50 : s.unit === 'cm' ? 1 : 0.4;
      if (kind !== 's') w = Math.max(least, start.w + dx / k);
      if (kind !== 'e') hh = Math.max(least, start.h + dy / k);
      // The lock keeps the ratio; Shift does the opposite of the lock while it is held.
      if (s.lock !== ev.shiftKey) {
        const r = start.w / start.h;
        if (kind === 'e') hh = w / r; else if (kind === 's') w = hh * r;
        else if (Math.abs(dx) >= Math.abs(dy)) hh = w / r; else w = hh * r;
      }
      s.w = rnd(w, s.unit); s.h = rnd(hh, s.unit);
      wIn.value = String(s.w); hIn.value = String(s.h);
      layout();
      chip.textContent = `${s.w} x ${s.h} ${s.unit === 'in' ? 'in' : s.unit}`;
    };
    const cleanupDrag = () => {
      dragging = false; frame.classList.remove('dragging');
      document.removeEventListener('pointermove', move); document.removeEventListener('pointerup', up);
      endDrag = null;
    };
    const up = () => {
      cleanupDrag();
      if (s.lock) s.r = s.w / s.h;   // a Shift drag on a locked size sets a new ratio
      sync(); changed();
    };
    endDrag = cleanupDrag;
    document.addEventListener('pointermove', move); document.addEventListener('pointerup', up);
  };
  gse.addEventListener('pointerdown', drag('se')); ge.addEventListener('pointerdown', drag('e')); gs.addEventListener('pointerdown', drag('s'));

  // ---- the engine
  const body = (preview) => ({
    ...(opts.id != null ? { id: opts.id } : { params: opts.params }),
    format: s.format, theme: s.bg,
    size: { width: s.w, height: s.h, unit: s.unit, ...(physical() && s.format === 'png' ? { dpi: s.dpi } : {}), text: s.text },
    ...(preview ? { preview: true, preview_px: Math.round(Math.max(frame.clientWidth, frame.clientHeight) * (window.devicePixelRatio || 1)) } : {}),
  });
  const draw = async () => {
    const mine = ++tok;
    stage.classList.add('busy');
    try {
      const r = await call('chart_export', body(true));
      if (mine !== tok) return;
      result = { ...r, _ok: true };
      err.textContent = '';
      img.src = r.image;
      codeBox.textContent = r.code || ''; noteBox.textContent = r.note || ''; noteBox.hidden = !r.note;
    } catch (e) {
      if (mine !== tok) return;
      result = null; err.textContent = e.message;
    } finally { if (mine === tok) { stage.classList.remove('busy'); summary(); } }
  };
  const later = debounce(draw, 220);
  m.cleanup.push(() => { tok++; ro.disconnect(); later.cancel(); endDrag?.(); });
  function changed() { save(s); if (result) result._ok = false; err.textContent = ''; summary(); later(); }

  const file = async () => {
    try {
      const r = await call('chart_export', body(false));
      return r;
    } catch (e) { err.textContent = e.message; return null; }
  };
  const download = async () => {
    const r = await file(); if (!r) return;
    downloadUrl(r.filename || `${(opts.label || 'chart').replace(/[^\w.-]+/g, '_')}.${s.format}`, `data:${MIME[s.format]};base64,${r.data}`);
  };
  const copyIt = async () => {
    const r = await file(); if (!r) return;
    try {
      const blob = await (await fetch(`data:image/png;base64,${r.data}`)).blob();
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
      toast.info('Picture copied');
    } catch { toast.error('The browser did not allow copying the picture. Download it instead.'); }
  };
  const copyBtn = h('button', { class: 'btn', type: 'button', onClick: copyIt }, icon('copy', 12), ' Copy picture');
  const codeBtn = h('button', { class: 'btn', type: 'button', 'aria-expanded': 'false', onClick: () => { showCode = !showCode; codeWrap.classList.toggle('open', showCode); codeBtn.setAttribute('aria-expanded', String(showCode)); codeBtn.textContent = showCode ? 'Hide code' : 'Show code'; } }, 'Show code');
  const useBtn = opts.useSize ? h('button', { class: 'btn quiet', type: 'button', title: 'Draw the chart itself at this size (its figsize)', onClick: () => {
    const inch = result?.inches || [toInches(s.w, s.unit, s.dpi), toInches(s.h, s.unit, s.dpi)];
    opts.useSize({ width: Number(inch[0].toFixed(2)), height: Number(inch[1].toFixed(2)) });
    m.close();
  } }, 'Use this size for the chart itself') : null;
  m.foot.append(codeBtn, useBtn, h('span', { class: 'grow' }), copyBtn, h('button', { class: 'btn primary', type: 'button', onClick: download }, icon('download', 12), ' Download'));
  m.el.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.defaultPrevented || e.shiftKey) return;
    const t = e.target;
    if (t.tagName === 'BUTTON' || t.tagName === 'SELECT' || t === ownIn) return;
    e.preventDefault();
    if (t === wIn || t === hIn) t.dispatchEvent(new Event('change'));
    download();
  });

  sync();
  draw();
  wIn.focus();
  return m;
}
