// Menus (toolbar dropdowns, context menus) and the column details popover.
import { allHints } from './shortcuts.js';
import { h, add, svg, clear, icon, fmtInt, fmtStat, clamp, debounce, sortWords, filterText } from './util.js';
import { ctx, runOp, call, mutation } from './ctx.js';
import { moreOptions } from './more.js';

let current = null;

export function closeMenu() {
  if (!current) return;
  const c = current; current = null;
  c.el.remove();
  document.removeEventListener('mousedown', c.down, true);
  document.removeEventListener('keydown', c.key, true);
  window.removeEventListener('blur', c.blur);
  c.onClose?.();
  if (c.restore && document.contains(c.restore)) c.restore.focus?.({ preventScroll: true });
}

// items: {label, action, shortcut, disabled, sep, checked, help}  (help: the id of a tip in help.js, shown beside the menu)
// The key shown on a menu item comes from the one list of shortcuts: `sc: 'id'` or `sc: 'id:2'` for its second way.
function menuKey(it) {
  if (!it.sc) return it.shortcut || '';
  const [id, n] = it.sc.split(':');
  return allHints(id)[n ? Number(n) : 0] || '';
}

export function showMenu(items, { x, y, anchor, onClose } = {}) {
  closeMenu();
  const restore = document.activeElement;
  const el = h('div', { class: 'menu', role: 'menu', tabindex: -1 });
  const btns = [];
  const ticks = items.some((it) => it.checked !== undefined);
  for (const it of items) {
    if (it.sep) { el.append(h('div', { class: 'msep', role: 'separator' })); continue; }
    if (it.heading) { el.append(h('div', { class: 'mhead', role: 'presentation', text: it.heading })); continue; }
    const b = h('button', { class: 'mi' + (it.danger ? ' danger' : ''), role: it.checked !== undefined ? (it.checkbox ? 'menuitemcheckbox' : 'menuitemradio') : 'menuitem', 'data-help': it.help || null, 'data-code': it.code || null, 'aria-checked': it.checked === undefined ? null : String(!!it.checked), disabled: !!it.disabled, title: it.why || null, tabindex: -1,
      onClick: () => { closeMenu(); it.action?.(); } },
    h('span', { class: 'mi-label' }, ticks ? h('span', { class: 'tick' }, it.checked ? icon('check', 12) : null) : null, it.label, it.sub ? h('span', { class: 'mi-sub' + (it.plain ? ' plain' : ''), text: it.sub }) : null), menuKey(it) ? h('span', { class: 'mi-key', text: menuKey(it) }) : null);
    btns.push(b); el.append(b);
  }
  document.body.append(el);
  const r = el.getBoundingClientRect();
  if (anchor) { const a = anchor.getBoundingClientRect(); x = a.left; y = a.bottom + 2; if (y + r.height > window.innerHeight - 4) y = a.top - r.height - 2; }
  el.style.left = clamp(x, 4, window.innerWidth - r.width - 4) + 'px';
  el.style.top = clamp(y, 4, window.innerHeight - r.height - 4) + 'px';
  const enabled = () => btns.filter((b) => !b.disabled);
  const move = (d) => {
    const list = enabled(); if (!list.length) return;
    const i = list.indexOf(document.activeElement);
    list[(i + d + list.length) % list.length].focus();
  };
  const down = (e) => { if (!el.contains(e.target)) closeMenu(); };
  const key = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeMenu(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); move(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
    else if (e.key === 'Home') { e.preventDefault(); enabled()[0]?.focus(); }
    else if (e.key === 'End') { e.preventDefault(); enabled().at(-1)?.focus(); }
    else if (e.key === 'Tab') { e.preventDefault(); move(e.shiftKey ? -1 : 1); }
  };
  const blur = () => closeMenu();
  document.addEventListener('mousedown', down, true);
  document.addEventListener('keydown', key, true);
  window.addEventListener('blur', blur);
  current = { el, down, key, blur, onClose, restore: anchor ? restore : restore };
  if (anchor) (btns.find((b) => b.getAttribute('aria-checked') === 'true') || enabled()[0])?.focus(); else el.focus({ preventScroll: true });
  return el;
}

// ---- column popover: the Excel filter menu -------------------------------------------------

let pop = null;
export function closePopover() {
  if (!pop) return;
  for (const f of pop.cleanup || []) f();
  pop.el.remove();
  document.removeEventListener('mousedown', pop.down, true);
  document.removeEventListener('keydown', pop.key, true);
  pop = null;
}

export function openPopover(grid, c, anchor) {
  closePopover();
  const col = grid.info && grid.info.columns[c];
  if (!col) return;
  const sheet = grid.info.name;
  const isRange = col.kind === 'number' || col.kind === 'date';
  // A filtered column shows the values of the data before its filter, with the ones that are in ticked.
  const flt = (grid.info.filters || []).find((f) => f.col === c) || null;
  const fstep = flt ? ctx.state.steps.find((s) => s.id === flt.id && s.params) || null : null;
  const beforeStep = fstep ? fstep.id : undefined;
  const body = h('div', { class: 'pop-body' });
  const el = h('div', { class: 'popover', role: 'dialog', 'aria-label': 'Filter ' + col.label },
    h('div', { class: 'pop-head' }, h('div', {}, h('div', { class: 'pop-title', text: col.label }), h('div', { class: 'pop-sub', text: fstep ? `${col.kind}, filtered` : col.kind })),
      h('button', { class: 'tbtn', title: 'Close', 'aria-label': 'Close', onClick: () => { closePopover(); grid.focus(); } }, icon('close', 12))),
    body);
  document.body.append(el);
  const a = anchor.getBoundingClientRect();
  const place = () => {
    const r = el.getBoundingClientRect();
    el.style.left = clamp(a.left, 6, window.innerWidth - r.width - 6) + 'px';
    el.style.top = clamp(a.bottom + 4, 6, window.innerHeight - r.height - 6) + 'px';
  };
  const down = (e) => { if (!el.contains(e.target) && !e.target.closest?.('.menu')) closePopover(); };
  const key = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closePopover(); grid.focus(); }
    else if (e.key === 'Enter' && (el.contains(e.target) || e.target === document.body) && !['BUTTON', 'SUMMARY'].includes(e.target.tagName)) { e.preventDefault(); e.stopPropagation(); apply(); }
  };
  document.addEventListener('mousedown', down, true);
  document.addEventListener('keydown', key, true);
  const cleanup = [];
  pop = { el, down, key, cleanup };

  // Checklist state: what is switched off, so "everything" is the cheap default.
  const off = new Set();
  let blankOff = false, loaded = [], allValues = null, distinct = 0, missing = 0, full = null, seq = 0;
  const known = new Map();
  const words = sortWords(col.kind);
  const sortBtn = (asc) => h('button', { class: 'btn small', onClick: () => { closePopover(); runOp('sort', { by: [{ col: c, asc }] }); } },
    icon('sort', 12), ' ' + words[asc ? 0 : 1]);
  const search = h('input', { type: 'text', class: 'pop-search', placeholder: 'Search values', spellcheck: false, 'aria-label': 'Search values' });
  const list = h('div', { class: 'pop-list', role: 'group', 'aria-label': 'Values' });
  // Dates and numbers are listed by value, text by how often it occurs; the small switch changes it.
  const byValueDefault = col.kind === 'number' || col.kind === 'date';
  const orderSel = h('select', { class: 'pop-order', 'aria-label': 'Order of the values' },
    h('option', { value: 'count', text: 'Most frequent first' }), h('option', { value: 'value', text: col.kind === 'text' ? 'A to Z' : 'By value' }));
  orderSel.value = byValueDefault ? 'value' : 'count';
  orderSel.addEventListener('change', () => paintList());
  const ordered = (vs) => {
    if (orderSel.value === 'count') return [...vs].sort((a, b) => (b.n ?? 0) - (a.n ?? 0));
    const num = col.kind === 'number';
    return [...vs].sort((a, b) => (num && Number.isFinite(parseFloat(a.text)) && Number.isFinite(parseFloat(b.text)) ? parseFloat(a.text) - parseFloat(b.text) : String(a.text).localeCompare(String(b.text), undefined, { numeric: true })));
  };
  const note = h('div', { class: 'pop-note' });
  const err = h('div', { class: 'form-error' });
  const fromIn = h('input', { type: 'text', placeholder: 'From', spellcheck: false, 'aria-label': 'From' });
  const toIn = h('input', { type: 'text', placeholder: 'To', spellcheck: false, 'aria-label': 'To' });

  const row = (label, n, checked, onChange, cls = '') => {
    const cb = h('input', { type: 'checkbox', checked });
    cb.addEventListener('change', () => onChange(cb.checked));
    const r = h('label', { class: 'pv-row ' + cls }, cb, h('span', { class: 'pv-text', text: label, title: label }), n != null ? h('span', { class: 'pv-n', text: fmtInt(n) }) : null);
    r._cb = cb;
    return r;
  };
  const paintList = () => {
    const fi = [...list.querySelectorAll('input')].indexOf(document.activeElement);
    clear(list);
    const q = search.value.trim();
    const showBlank = missing > 0 && (!q || '(blanks)'.includes(q.toLowerCase()));
    const pickable = loaded.filter((v) => !v.cut); // a value over 2,000 characters arrives cut: it cannot stand for itself in a filter
    const visOn = pickable.filter((v) => !off.has(v.text)).length + (showBlank && !blankOff ? 1 : 0);
    const visAll = pickable.length + (showBlank ? 1 : 0);
    const all = row('(Select all)', null, visAll > 0 && visOn === visAll, (on) => {
      for (const v of pickable) on ? off.delete(v.text) : off.add(v.text);
      if (showBlank) blankOff = !on;
      paintList();
    }, 'all');
    all._cb.indeterminate = visOn > 0 && visOn < visAll;
    list.append(all);
    if (showBlank) list.append(row('(Blanks)', missing, !blankOff, (on) => { blankOff = !on; paintList(); }, 'blank'));
    for (const v of ordered(loaded)) {
      if (v.cut) {
        const r = row(v.text + '\u2026', v.n, false, () => {}, 'cut');
        r._cb.disabled = true; r.title = 'Too long to pick as a value (over 2,000 characters)';
        r.querySelector('.pv-text').title = r.title;
        list.append(r);
      } else list.append(row(v.text === '' ? '(empty text)' : v.text, v.n, !off.has(v.text), (on) => { on ? off.delete(v.text) : off.add(v.text); paintList(); }));
    }
    if (!loaded.length && !showBlank) list.append(h('div', { class: 'pop-wait', text: q ? 'No values match.' : 'No values.' }));
    if (fi >= 0) list.querySelectorAll('input')[fi]?.focus();
    note.textContent = distinct > loaded.length ? `Showing ${fmtInt(loaded.length)} of ${fmtInt(distinct)} values. Search to find others.` : '';
  };
  const load = async () => {
    const my = ++seq;
    const q = search.value.trim();
    try {
      const r = await call('unique', { sheet, col: c, search: q || undefined, limit: 1000, ...(beforeStep ? { before_step: beforeStep } : {}) });
      if (my !== seq || pop?.el !== el) return;
      loaded = r.values; distinct = r.distinct; missing = r.missing;
      for (const v of loaded) known.set(v.text, v);
      if (!q && r.distinct <= r.values.length) { full = true; allValues = r.values; }
      else if (full === null && !q) full = false;
      err.textContent = ''; paintList(); place();
    } catch (e) { if (my === seq && pop?.el === el) { list.textContent = ''; err.textContent = e.message; } }
  };
  const onSearch = debounce(load, 160);
  cleanup.push(() => onSearch.cancel());
  search.addEventListener('input', onSearch);

  const apply = () => {
    err.textContent = '';
    const conds = [];
    const colIdx = fstep?.params?.conditions?.[0]?.col ?? c;
    const source = full && allValues ? allValues : loaded;
    const hasCut = source.some((v) => v.cut);
    const total = (full && allValues ? allValues.filter((v) => !v.cut).length : distinct) + (missing > 0 ? 1 : 0);
    const nOff = off.size + (blankOff ? 1 : 0);
    if (nOff) {
      const offList = [...off, ...(blankOff ? [null] : [])];
      if (full && allValues && total - nOff === 0) { err.textContent = 'Tick at least one value.'; return; }
      if (full && allValues && !hasCut && total - nOff <= nOff) {
        const on = allValues.filter((v) => !off.has(v.text)).map((v) => v.text);
        if (missing > 0 && !blankOff) on.push(null);
        conds.push({ col: colIdx, op: 'in', value: on, match_case: true });
      } else conds.push({ col: colIdx, op: 'not_in', value: offList, match_case: true });
    }
    const f = fromIn.value.trim(), t = toIn.value.trim();
    if (isRange && (f || t)) {
      if (f && t) conds.push({ col: colIdx, op: 'between', value: [f, t] });
      else if (f) conds.push({ col: colIdx, op: 'ge', value: f });
      else conds.push({ col: colIdx, op: 'le', value: t });
    }
    if (!conds.length) {
      if (fstep) { closePopover(); mutation('step_delete', { id: fstep.id }).then(() => grid.focus()); return; }
      closePopover(); grid.focus(); return;
    }
    closePopover();
    if (fstep) mutation('step_update', { id: fstep.id, params: { ...fstep.params, conditions: conds, match: 'all' } }).then(() => grid.focus());
    else runOp('filter', { conditions: conds, match: 'all' }).then(() => grid.focus());
  };

  const stats = h('dl', { class: 'stats' });
  const statsBox = h('div', { class: 'pop-stats' });
  const renderStats = (p) => {
    clear(statsBox); clear(stats);
    if (!p) return;
    const rowS = (k, val) => { if (val === undefined || val === null) return; stats.append(h('dt', { text: k }), h('dd', { text: typeof val === 'number' ? fmtStat(val) : String(val) })); };
    rowS('Count', p.count); rowS('Missing', p.missing); rowS('Distinct', p.unique);
    rowS('Min', p.min); rowS('Max', p.max); rowS('Mean', p.mean); rowS('Median', p.median); rowS('Std dev', p.std);
    const bars = p.bars || [];
    if (isRange && bars.length) {
      const W = 292, H = 44, bw = W / bars.length, max = Math.max(1, ...bars.map((b) => b.n));
      const sv = svg('svg', { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: 'hist', role: 'img', 'aria-label': 'Histogram of ' + col.label });
      sv.setAttribute('preserveAspectRatio', 'none'); sv.style.width = '100%'; sv.style.height = H + 'px';
      bars.forEach((b, i) => {
        const bh = b.n ? Math.max(2, (b.n / max) * (H - 2)) : 0;
        const g = svg('g', { class: 'hbar' }, svg('title', {}), svg('rect', { x: i * bw, y: 0, width: bw, height: H, class: 'hit' }),
          svg('rect', { x: i * bw + 1, y: H - bh, width: Math.max(1, bw - 2), height: bh, class: 'bar' }));
        g.firstChild.textContent = `${b.lo !== undefined ? b.lo + ' to ' + b.hi : b.label}: ${fmtInt(b.n)} rows. Click to filter`;
        if (b.lo !== undefined) g.addEventListener('click', () => { closePopover(); runOp('filter', { conditions: [{ col: c, op: 'between', value: [String(b.lo), String(b.hi)] }], match: 'all' }); });
        sv.append(g);
      });
      statsBox.append(sv);
    }
    statsBox.append(stats);
    if (p.sampled) statsBox.append(h('div', { class: 'pop-note', text: 'Based on a sample of the rows.' }));
    place();
  };

  function viewButtons() {
    const box = h('div', { class: 'pop-actions' });
    const mk = (mode, label) => {
      const b = h('button', { class: 'btn small', type: 'button', 'aria-pressed': String(grid.getFormat(c) === mode), onClick: () => {
        grid.setFormat(c, grid.getFormat(c) === mode ? null : mode);
        for (const x of box.children) x.setAttribute('aria-pressed', String(x.dataset.mode === grid.getFormat(c)));
      } }, label);
      b.dataset.mode = mode;
      return b;
    };
    box.append(mk('scale', 'Colour scale'), mk('bars', 'Data bars'));
    return box;
  }

  // Statistics and the colour views are not what a filter is for: they wait under More
  const moreDetails = moreOptions({ id: 'popover.column', label: 'More', children: [
    col.kind === 'number' ? h('div', { class: 'pop-sec', text: 'View' }) : null, col.kind === 'number' ? viewButtons() : null,
    h('div', { class: 'pop-sec', text: 'Statistics' }), statsBox] });
  moreDetails.el.addEventListener('toggle', () => place());
  add(body, [
    h('div', { class: 'pop-actions' }, sortBtn(true), sortBtn(false)),
    fstep ? h('div', { class: 'pop-note', text: `Showing rows where ${filterText(flt, fstep, grid.info)}. Change the ticks and press Apply.` }) : null,
    h('div', { class: 'pop-sec', text: 'Filter' }),
    search, orderSel, list, note,
    isRange ? h('div', { class: 'pop-range' }, h('span', { text: 'From' }), fromIn, h('span', { text: 'to' }), toIn) : null,
    err,
    h('div', { class: 'pop-foot' }, h('button', { class: 'btn small', onClick: () => { closePopover(); grid.focus(); } }, 'Cancel'), h('button', { class: 'btn small primary', onClick: apply }, 'Apply')),
    moreDetails.el]);
  paintList(); place();
  if (fstep) {
    // What is in now = what the current data still has; everything else of the earlier data is switched off.
    (async () => {
      try {
        const [now, was] = await Promise.all([call('unique', { sheet, col: c, limit: 1000 }), call('unique', { sheet, col: c, limit: 1000, before_step: beforeStep })]);
        if (pop?.el !== el) return;
        if (was.distinct <= was.values.length && now.distinct <= now.values.length) {
          const inNow = new Set(now.values.map((v) => v.text));
          for (const v of was.values) if (!inNow.has(v.text)) off.add(v.text);
          if (was.missing > 0 && now.missing === 0) blankOff = true;
        }
        for (const cnd of fstep.params?.conditions || []) {
          if (cnd.op === 'between' && Array.isArray(cnd.value)) { fromIn.value = cnd.value[0] ?? ''; toIn.value = cnd.value[1] ?? ''; }
          else if (cnd.op === 'ge') fromIn.value = cnd.value ?? '';
          else if (cnd.op === 'le') toIn.value = cnd.value ?? '';
        }
      } catch { /* the list still works without it */ }
      if (pop?.el === el) load();
    })();
  } else load();
  renderStats(grid.profile(c));
  if (!grid.profile(c)) {
    const t = setInterval(() => { const p = grid.profile(c); if (p || pop?.el !== el) { clearInterval(t); if (p && pop?.el === el) renderStats(p); } }, 150);
    cleanup.push(() => clearInterval(t));
  }
  search.focus();
}
