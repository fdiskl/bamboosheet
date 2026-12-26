// Modal dialogs: a small form builder that drives every op dialog (with live code preview),
// plus the file browser used by Open and Save.
import { h, add, clear, icon, debounce, fmtInt, fmtNum, sortOptions, decimalsOf } from './util.js';
import { bigSelect, bigChecks, MANY } from './picker.js';
import { openImportDialog } from './import-dialog.js';
import { ctx, sheetInfo, runOp, mutation, call } from './ctx.js';
import { codeBlock } from './notebook.js';
import { ApiError } from './api.js';
import { attachAssist } from './formula.js';
import { helpButton } from './helptip.js';
import { HELP } from './help.js';
import { moreOptions, flash, revealSetting } from './more.js';
import { codeNames } from './prefs.js';

// ---- modal --------------------------------------------------------------------------------

const stack = [];

// help: the id of a tip in help.js (or a function that gives it): a small ? beside the title opens it as a card that stays.
export function modal({ title, sub, width = 440, className = '', help }) {
  const prevFocus = document.activeElement;
  const body = h('div', { class: 'modal-body' });
  const foot = h('div', { class: 'modal-foot' });
  const closeBtn = h('button', { class: 'tbtn', title: 'Close', 'aria-label': 'Close', onClick: () => api.close() }, icon('close', 13));
  const box = h('div', { class: 'modal ' + className, role: 'dialog', 'aria-modal': 'true', 'aria-label': title, style: { width: `min(${width}px, calc(100vw - 24px))` } },
    h('div', { class: 'modal-head' }, h('h2', { text: title }), sub ? h('span', { class: 'modal-sub', text: sub }) : null, closeBtn), body, foot);
  const back = h('div', { class: 'backdrop' }, box);
  const api = {
    el: box, body, foot, onClose: null, cleanup: [],
    close() {
      const i = stack.indexOf(api); if (i < 0) return;
      stack.splice(i, 1); back.remove();
      document.removeEventListener('keydown', keydown, true);
      for (const f of api.cleanup) f();
      api.onClose?.();
      if (prevFocus && document.contains(prevFocus)) prevFocus.focus?.({ preventScroll: true });
    },
  };
  const keydown = (e) => {
    if (stack[stack.length - 1] !== api) return;
    if (e.key === 'Escape') {
      if (e.defaultPrevented || document.querySelector('body > .menu, body > .big-pop') || (e.target.matches?.('.list-find') && e.target.value)) return; // an open menu or list takes the key first
      e.preventDefault(); e.stopPropagation(); api.close();
    } else if (e.key === 'Tab') {
      const f = [...box.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]')].filter((x) => x.offsetParent !== null);
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  };
  document.addEventListener('keydown', keydown, true);
  stack.push(api);
  document.body.append(back);
  if (help) box.querySelector('.modal-head h2').after(helpButton(api, help));
  return api;
}

export function confirmDialog(title, text, okLabel = 'OK', danger = false) {
  return new Promise((resolve) => {
    const m = modal({ title, width: 400 });
    let done = false;
    const fin = (v) => { if (!done) { done = true; resolve(v); } m.close(); };
    m.onClose = () => { if (!done) { done = true; resolve(false); } };
    m.body.append(h('p', { class: 'plain', text }));
    const ok = h('button', { class: 'btn primary' + (danger ? ' danger' : ''), onClick: () => fin(true) }, okLabel);
    m.foot.append(h('button', { class: 'btn', onClick: () => fin(false) }, 'Cancel'), ok);
    ok.focus();
  });
}

// The browser may not let a page read the clipboard on its own; a paste into this box always works.
export function pasteDialog(onText, done) {
  const m = modal({ title: 'Paste as new sheet', width: 480 });
  const box = h('textarea', { class: 'paste-box', rows: 8, spellcheck: false, placeholder: 'Press Ctrl+V here', 'aria-label': 'Pasted cells' });
  const ok = h('button', { class: 'btn primary', disabled: true, onClick: async () => { ok.disabled = true; if (await onText(box.value)) { m.close(); done?.(); } else ok.disabled = false; } }, 'Make a sheet');
  box.addEventListener('input', () => { ok.disabled = !box.value.trim(); });
  m.body.append(h('p', { class: 'plain', text: 'Copy cells in Excel, click the box below and paste. They become a new sheet, the first row as the column names.' }), box);
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), ok);
  box.focus();
}

export const errorBox = () => h('div', { class: 'form-error', role: 'alert' });

// ---- form controls ------------------------------------------------------------------------

const columns = (sheet) => (sheet ? sheet.columns : []);

// Many choices (the columns of a very wide sheet): a button with a searched list, never one <option> per choice
function bigSelectControl(options, value, onChange) {
  const split = (o) => ({ none: o[0] && o[0][0] === null ? o[0][1] : undefined, items: o.filter(([v]) => v !== null).map(([v, label]) => ({ value: v, label })) });
  const { none, items } = split(options);
  const el = bigSelect({ items, value, none });
  el.addEventListener('change', onChange);
  const get = () => (el.value === '' ? null : Number(el.value));
  return { el, get, set: (v) => { el.value = v; }, setOptions: (next) => { el.setItems(split(next).items); } };
}

function selectControl(options, value, onChange) {
  if (options.length > MANY) return bigSelectControl(options, value, onChange);
  const el = h('select', {});
  const fill = () => { clear(el); options.forEach(([, label, kind], i) => el.append(h('option', { value: String(i), text: label, 'data-kind': kind || null }))); };
  fill();
  const set = (v) => { const i = options.findIndex((o) => o[0] === v); el.selectedIndex = i < 0 ? 0 : i; };
  set(value);
  el.addEventListener('change', onChange);
  // Same choices, other words (A to Z / smallest first / oldest first): keep what is picked.
  const setOptions = (next) => { if (JSON.stringify(next) === JSON.stringify(options)) return; const cur = options[el.selectedIndex]?.[0]; options = next; fill(); set(cur); };
  return { el, get: () => options[el.selectedIndex]?.[0], set, setOptions };
}

function control(f, scope) {
  const change = () => scope.change();
  const sheetFor = () => (f.from ? scope.sheetByName(scope.valueOf(f.from)) : scope.sheet);
  switch (f.type) {
    case 'text': case 'number': {
      const el = h('input', { type: 'text', value: f.value ?? '', placeholder: f.placeholder || '', spellcheck: false, 'aria-label': f.label || f.key });
      if (f.type === 'number') el.inputMode = 'numeric';
      if (f.formula) attachAssist(el, { bare: f.bare });
      el.addEventListener('input', change);
      return { el, get: () => (f.type === 'number' ? (el.value.trim() === '' ? null : Number(el.value)) : el.value), set: (v) => { el.value = v ?? ''; } };
    }
    case 'note': {
      const el = h('p', { class: 'unpivot-note' });
      return { el, bare: true, get: () => null, set: () => {}, update: (v) => { const r = f.text(v); el.textContent = r?.text || ''; el.classList.toggle('warn', !!r?.warn); el.style.display = r ? '' : 'none'; } };
    }
    case 'steps': {
      // Several steps at once, applied in the order listed; a group is a set of steps that exclude each other.
      const on = new Set(f.value || []);
      const boxes = {};
      const el = h('div', { class: 'check-list short fit', role: 'group', 'aria-label': f.label }); // a few choices: all of them in sight
      for (const [k, label] of f.options) {
        const cb = h('input', { type: 'checkbox', checked: on.has(k) });
        cb.addEventListener('change', () => {
          if (cb.checked) { on.add(k); for (const g of f.exclusive || []) if (g.includes(k)) for (const o of g) if (o !== k) { on.delete(o); boxes[o].checked = false; } } else on.delete(k);
          change();
        });
        boxes[k] = cb;
        el.append(h('label', { class: 'check' }, cb, h('span', { text: label })));
      }
      return { el, get: () => f.options.map((o) => o[0]).filter((k) => on.has(k)), set: (v) => { on.clear(); (v || []).forEach((k) => on.add(k)); for (const k in boxes) boxes[k].checked = on.has(k); } };
    }
    case 'check': {
      const el = h('input', { type: 'checkbox', checked: !!f.value, 'aria-label': f.text || f.label });
      el.addEventListener('change', change);
      return { el: h('label', { class: 'check' }, el, h('span', { text: f.text || f.label })), get: () => el.checked, set: (v) => { el.checked = !!v; }, bare: true };
    }
    case 'select': {
      const c = selectControl(f.options, f.value ?? f.options[0][0], change);
      c.el.setAttribute('aria-label', f.aria || f.label || f.key);
      return c;
    }
    case 'sheet': {
      const cur = scope.sheet?.name ?? ctx.sheetName;
      const names = ctx.state.sheets.map((s) => s.name).filter((n) => !f.exclude || n !== cur);
      const c = selectControl(names.map((n) => [n, n]), f.value ?? names[0], change);
      c.el.setAttribute('aria-label', f.label || f.key);
      return c;
    }
    case 'col': {
      const cols = columns(sheetFor());
      const opts = cols.map((c, i) => [i, c.label, c.kind]);
      if (f.optional) opts.unshift([null, '(none)']);
      const c = selectControl(opts, f.value ?? (f.optional ? null : 0), change);
      c.el.setAttribute('aria-label', f.label || f.key);
      c.rebuild = () => {
        const cs = columns(sheetFor()), o = cs.map((x, i) => [i, x.label, x.kind]); if (f.optional) o.unshift([null, '(none)']); c.setOptions(o);
        const mine = f.matchWith ? columns(scope.sheet)[scope.valueOf(f.matchWith)] : null;
        const at = mine ? cs.findIndex((x) => x.label === mine.label) : -1;
        const kind = mine && at < 0 ? cs.findIndex((x) => x.kind === mine.kind) : -1;
        c.set(at >= 0 ? at : kind >= 0 ? kind : f.optional ? null : 0);
      };
      return c;
    }
    case 'sheets': {
      const cur = scope.sheet?.name ?? ctx.sheetName;
      const others = ctx.state.sheets.map((s) => s.name).filter((n) => n !== cur);
      const sel = new Set(f.value || []);
      const list = h('div', { class: 'check-list short', role: 'group', 'aria-label': f.label });
      for (const n of others) {
        const cb = h('input', { type: 'checkbox', checked: sel.has(n) });
        cb.addEventListener('change', () => { cb.checked ? sel.add(n) : sel.delete(n); change(); });
        list.append(h('label', { class: 'check' }, cb, h('span', { text: n })));
      }
      if (!others.length) list.append(h('div', { class: 'pv-hint', text: 'There is no other sheet. Open a file or add a sheet first.' }));
      return { el: list, get: () => others.filter((n) => sel.has(n)), set: () => {} };
    }
    case 'values': {
      // A list of real values, one chip each: a value may hold commas or spaces, and blank is an entry of its own.
      const vals = [];
      const chips = h('div', { class: 'vchips' });
      const input = h('input', { type: 'text', spellcheck: false, placeholder: f.placeholder || 'Press Enter to add', 'aria-label': f.label || 'Values' });
      const show = (v) => (v === null ? '(blank)' : String(v));
      const same = (a, b) => a === b;
      const draw = () => {
        clear(chips);
        vals.forEach((v, i) => chips.append(h('span', { class: 'vchip' + (v === null ? ' blank' : '') },
          h('span', { class: 'vtext', title: JSON.stringify(v), text: v === '' ? '(empty text)' : show(v).replace(/^ | $/g, (m) => '\u00b7') }),
          h('button', { type: 'button', class: 'vx', title: 'Remove ' + show(v), 'aria-label': 'Remove ' + show(v), onClick: () => { vals.splice(i, 1); draw(); change(); } }, icon('close', 9)))));
        chips.style.display = vals.length ? '' : 'none';
      };
      const addMany = (list) => { for (const v of list) if (!vals.some((x) => same(x, v))) vals.push(v); draw(); change(); };
      input.addEventListener('keydown', (e) => {
        if (e.isComposing || e.keyCode === 229) return; // an input method is still composing: Enter and Tab belong to it
        if (e.key === 'Enter' && input.value !== '') { e.preventDefault(); e.stopPropagation(); addMany([input.value]); input.value = ''; }
        else if (e.key === 'Backspace' && input.value === '' && vals.length) { vals.pop(); draw(); change(); }
      });
      input.addEventListener('paste', (e) => {
        const t = e.clipboardData?.getData('text/plain') || '';
        if (!/[\r\n\t]/.test(t)) return;
        e.preventDefault();
        const parts = t.split(/\r\n|\n|\r|\t/);
        while (parts.length && parts[parts.length - 1] === '') parts.pop();
        addMany(parts.filter((x) => x !== ''));
      });
      input.addEventListener('input', change);
      const blank = h('button', { type: 'button', class: 'link', onClick: () => { addMany([null]); } }, '+ blank');
      const el = h('div', { class: 'values' }, chips, h('div', { class: 'vadd' }, input, blank));
      const set = (v) => { vals.length = 0; (v || []).forEach((x) => vals.push(x)); draw(); };
      set(f.value);
      // what is typed but not yet entered counts too, so that pressing the button never loses it
      return { el, get: () => (input.value !== '' ? [...vals, input.value] : [...vals]), set };
    }
    case 'pairs': {
      // "region = region": a column of this sheet and the column of the other sheet it is matched with.
      const rows = h('div', { class: 'pairs' });
      const items = [];
      const lopts = () => columns(scope.sheet).map((c, i) => [i, c.label, c.kind]);
      const ropts = () => columns(sheetFor()).map((c, i) => [i, c.label, c.kind]);
      const addItem = (v) => {
        const l = selectControl(lopts(), v?.l ?? 0, change), r = selectControl(ropts(), v?.r ?? 0, change);
        l.el.setAttribute('aria-label', 'Column of this sheet'); r.el.setAttribute('aria-label', 'Column of the other sheet');
        const row = h('div', { class: 'pair-row' }, h('div', { class: 'rep-cell grow' }, l.el), h('span', { class: 'pair-eq', text: '=' }), h('div', { class: 'rep-cell grow' }, r.el));
        const it = { row, l, r };
        row.append(h('button', { type: 'button', class: 'tbtn', title: 'Remove this pair', 'aria-label': 'Remove this pair', onClick: () => { if (items.length > 1) { items.splice(items.indexOf(it), 1); row.remove(); change(); } } }, icon('close', 12)));
        items.push(it); rows.append(row);
      };
      (f.value?.length ? f.value : [{ l: 0, r: 0 }]).forEach(addItem);
      const addB = h('button', { type: 'button', class: 'link', onClick: () => {
        const used = new Set(items.map((x) => x.l.get()));
        const l = Math.max(0, columns(scope.sheet).findIndex((_, i) => !used.has(i)));
        const rc = columns(sheetFor()), name = columns(scope.sheet)[l]?.label;
        addItem({ l, r: Math.max(0, rc.findIndex((x) => x.label === name)) }); change();
      } }, '+ Match another pair of columns');
      return { el: h('div', { class: 'slot' }, rows, addB), get: () => items.map((x) => ({ l: x.l.get(), r: x.r.get() })), set: () => {},
        // Another sheet: keep the pairs, pointing at the column of the same name where there is one.
        rebuild: () => { const ps = pairKeys(columns(scope.sheet), columns(sheetFor()), f.c0); items.length = 0; clear(rows); ps.forEach(addItem); } };
    }
    case 'cols': {
      const box = h('div', { class: 'checks' });
      const sel = new Set(f.value || []);
      if (columns(sheetFor()).length > MANY) { // a very wide sheet: chips and a searched list
        const items = () => columns(sheetFor()).map((c, i) => ({ value: i, label: c.label, kind: c.kind }));
        let bc = bigChecks({ items: items(), selected: sel, onChange: change, label: f.label });
        const all = h('button', { type: 'button', class: 'link', onClick: () => { columns(sheetFor()).forEach((_, i) => sel.add(i)); bc.redraw(); change(); } }, 'All');
        const none = h('button', { type: 'button', class: 'link', onClick: () => { sel.clear(); bc.redraw(); change(); } }, 'None');
        box.append(h('div', { class: 'check-tools' }, all, none), bc.el);
        const remake = () => { const old = bc.el; bc = bigChecks({ items: items(), selected: sel, onChange: change, label: f.label }); old.replaceWith(bc.el); };
        return { el: box, get: () => [...sel].sort((a, b) => a - b), set: (v) => { sel.clear(); (v || []).forEach((x) => sel.add(x)); bc.redraw(); }, rebuild: () => { sel.clear(); if (!f.empty) sel.add(0); remake(); } };
      }
      const list = h('div', { class: 'check-list', role: 'group', 'aria-label': f.label });
      const boxes = [];
      const build = () => {
        clear(list); boxes.length = 0;
        columns(sheetFor()).forEach((col, i) => {
          const cb = h('input', { type: 'checkbox', checked: sel.has(i) });
          cb.addEventListener('change', () => { cb.checked ? sel.add(i) : sel.delete(i); change(); });
          boxes.push(cb);
          list.append(h('label', { class: 'check' }, cb, h('span', { text: col.label }), h('span', { class: 'kind', text: col.kind })));
        });
      };
      build();
      const all = h('button', { type: 'button', class: 'link', onClick: () => { boxes.forEach((b, i) => { b.checked = true; sel.add(i); }); change(); } }, 'All');
      const none = h('button', { type: 'button', class: 'link', onClick: () => { boxes.forEach((b, i) => { b.checked = false; }); sel.clear(); change(); } }, 'None');
      box.append(h('div', { class: 'check-tools' }, all, none), list);
      return { el: box, get: () => [...sel].sort((a, b) => a - b), set: (v) => { sel.clear(); (v || []).forEach((x) => sel.add(x)); build(); }, rebuild: () => { sel.clear(); if (!f.empty) sel.add(0); build(); } };
    }
    case 'list': {
      const rows = h('div', { class: 'rep' });
      const items = [];
      const addItem = (vals) => {
        const itemScope = { ...scope, valueOf: (k) => it.get()[k] };
        const ctrls = f.item.map((sf) => ({ f: sf, c: control(sf, itemScope), wrap: null }));
        const row = h('div', { class: 'rep-row' });
        const refresh = () => { const v = it.get(); ctrls.forEach((x) => { if (x.f.show) x.wrap.style.display = x.f.show(v) ? '' : 'none'; if (x.f.optionsFor) x.c.setOptions?.(x.f.optionsFor(v)); }); };
        const it = {
          row,
          get: () => Object.fromEntries(ctrls.map((x) => [x.f.key, x.c.get()])),
        };
        ctrls.forEach((x) => {
          const tid = `${scope.op}.${f.key}.${x.f.key}`;
          x.wrap = h('div', { class: 'rep-cell ' + (x.f.cls || ''), 'data-help': HELP[tid] ? tid : null }, x.c.el);
          const orig = x.c.el;
          orig.addEventListener('change', refresh); orig.addEventListener('input', refresh);
          row.append(x.wrap);
          if (vals && vals[x.f.key] !== undefined) x.c.set(vals[x.f.key]);
        });
        const rm = h('button', { type: 'button', class: 'tbtn', title: 'Remove', 'aria-label': 'Remove', onClick: () => { if (items.length > (f.min ?? 1)) { items.splice(items.indexOf(it), 1); row.remove(); change(); } } }, icon('close', 12));
        row.append(rm);
        items.push(it); rows.append(row); refresh();
      };
      (f.value ? f.value : [f.blank ? f.blank() : {}]).forEach(addItem);
      const addB = h('button', { type: 'button', class: 'link', onClick: () => { addItem(f.blank ? f.blank() : {}); change(); } }, '+ ' + (f.add || 'Add'));
      return { el: h('div', { class: 'slot' }, rows, addB), get: () => items.map((i) => i.get()), set: () => {} };
    }
  }
  throw new Error('unknown field type ' + f.type);
}

export function resultTable(res, error, known) {
  const box = h('div', { class: 'rtable-wrap' });
  if (!res) { box.append(h('div', { class: 'pv-hint', text: error || 'The result appears here once the choices are complete.' })); return box; }
  const t = h('table', { class: 'rtable' });
  // Columns the sheet does not have yet are marked, and brought into view when the table is wide.
  const have = new Set(known || []);
  const kept = res.columns.filter((c) => have.has(c)).length;
  const isNew = res.columns.map((c) => have.size > 0 && kept >= have.size / 2 && !have.has(c));
  t.append(h('thead', {}, h('tr', {}, ...res.columns.map((c, i) => h('th', { class: (res.kinds[i] === 'number' ? 'num' : '') + (isNew[i] ? ' new' : ''), text: c })))));
  const dec = res.columns.map((_, i) => (res.kinds[i] !== 'number' ? 0 : res.decimals?.[i] ?? decimalsOf(res.rows.map((r) => r[i]))));
  const show = (v, i) => (typeof v === 'number' ? (Number.isFinite(v) && Math.abs(v) < 1e15 && res.kinds[i] === 'number' ? v.toFixed(dec[i]) : fmtNum(v)) : typeof v === 'object' ? v.text : String(v));
  t.append(h('tbody', {}, ...res.rows.map((r) => h('tr', {}, ...r.map((v, i) => h('td', { class: (res.kinds[i] === 'number' ? 'num' : '') + (v == null ? ' nul' : '') + (isNew[i] ? ' new' : ''),
    text: v == null ? '' : show(v, i) }))))));
  if (res.last_row && res.total_rows > res.rows.length + 1) {
    // The rows in between are left out; the last one (often a Total) stays visible.
    const tb = t.querySelector('tbody');
    tb.append(h('tr', { class: 'gap' }, h('td', { colspan: res.columns.length, text: `${fmtInt(res.total_rows - res.rows.length - 1)} more rows` })));
    tb.append(h('tr', { class: 'last' }, ...res.last_row.map((v, i) => h('td', { class: (res.kinds[i] === 'number' ? 'num' : '') + (v == null ? ' nul' : ''), text: v == null ? '' : show(v, i) }))));
  }
  const scroll = h('div', { class: 'rtable-scroll' }, t);
  box.append(h('div', { class: 'rtable-title', text: `${fmtInt(res.total_rows)} rows, ${res.columns.length} columns` + (isNew.some(Boolean) ? `, new: ${res.columns.filter((_, i) => isNew[i]).join(', ')}` : '') }), scroll);
  // A new column that is out of sight is brought into view. The table moves by whole columns, so that no column is cut in half at the
  // left edge, and says how many are out of sight on that side.
  const first = isNew.indexOf(true);
  if (first >= 0) requestAnimationFrame(() => {
    const ths = [...t.querySelectorAll('th')], th = ths[first];
    if (!th || scroll.scrollWidth <= scroll.clientWidth) return;
    const need = th.offsetLeft + th.offsetWidth - scroll.clientWidth;
    const from = ths.find((x) => x.offsetLeft >= need - 1 && x.offsetLeft <= th.offsetLeft) || th;
    scroll.scrollLeft = from.offsetLeft;
    const hidden = ths.filter((x) => x.offsetLeft < from.offsetLeft).length;
    if (hidden) { scroll.classList.add('scrolled'); box.querySelector('.rtable-title').append(h('span', { class: 'rtable-more', text: ` (${hidden} column${hidden === 1 ? '' : 's'} to the left: scroll)` })); }
  });
  return box;
}

// ---- generic op form ----------------------------------------------------------------------

const OPHELP = { flag_outliers: 'outliers' };
// The tip of a field: "pivot.rows", or one that every window shares ("*.into").
const fieldTip = (op, key) => [`${op}.${key}`, `*.${key}`].find((k) => HELP[k]) || null;

export function formDialog({ title, sub, fields, op, sheet = undefined, build, primary = 'Apply', width = 460, extra = {}, hint, noPreview, table, step, shape, check, ready, outcome, said, reveal, grey }) {
  const sh = shape || (step ? ctx.state.sheets.find((s) => s.name === step.sheet) || sheetInfo() : sheetInfo());
  const m = modal({ title, sub: codeNames() ? sub : undefined, width, help: HELP[op] ? op : OPHELP[op] });
  m.code = sub;
  const scope = {
    op,
    sheet: sh,
    sheetByName: (n) => (shape && n === shape.name ? shape : ctx.state.sheets.find((s) => s.name === n) || null),
    valueOf: (k) => ctrls.find((x) => x.f.key === k)?.c.get(),
    change: () => { refresh(); previewSoon(); },
  };
  let tried = false;
  const ctrls = [];
  const groups = {};
  const form = h('form', { class: 'form', onSubmit: (e) => { e.preventDefault(); apply(); } });
  const more = moreOptions({ id: 'dialog.' + op });
  for (const f of fields) {
    const c = control(f, scope);
    const wrap = h('div', { class: 'field' + (c.bare ? ' bare' : ''), 'data-help': fieldTip(op, f.key), 'data-setting': f.more ? f.key : null });
    if (f.label && !c.bare) wrap.append(h('label', { class: 'flabel', text: f.label }));
    wrap.append(c.el);
    if (f.help) wrap.append(h('div', { class: 'fhelp', text: f.help }));
    if (f.more) more.body.append(wrap);
    else if (f.group) { let g = groups[f.group]; if (!g) { g = groups[f.group] = h('div', { class: 'slotrow' }); form.append(g); } g.append(wrap); } else form.append(wrap);
    // what a setting is at the start of a new window (when a step is edited: what it would be without the step's own values)
    let start = JSON.stringify(c.get());
    if (f.more && f.base) { try { start = JSON.stringify(control(f.base, scope).get()); } catch { /* the saved value is taken as the start */ } }
    ctrls.push({ f, c, wrap, _from: f.from ? scope.valueOf(f.from) : undefined, start: f.more ? start : undefined });
  }
  // Settings most people leave alone wait in a closed "More options"; it says when something in it is set.
  if (more.body.childElementCount) form.append(more.el);
  const refresh = () => {
    const v = Object.fromEntries(ctrls.map((x) => [x.f.key, x.c.get()]));
    const nSet = ctrls.filter((x) => x.f.more && x.start !== JSON.stringify(x.c.get()) && (!x.f.show || x.f.show(v))).length;
    more.setCount(nSet);
    ctrls.forEach((x) => {
      if (x.f.show) x.wrap.style.display = x.f.show(v) ? '' : 'none';
      if (x.c.update) x.c.update(v);
      if (x.f.from && x.c.rebuild && x._from !== v[x.f.from]) { x._from = v[x.f.from]; x.c.rebuild(); }
    });
  };
  const values = () => Object.fromEntries(ctrls.map((x) => [x.f.key, x.c.get()]));
  const params = () => ({ ...(build ? build(values()) : values()), ...extra });
  const err = errorBox();
  const pvLabel = h('div', { class: 'pv-label' });
  const pvNote = h('div', { class: 'pv-note' });   // what the engine says about the step before it is made (blanks, rows that go)
  const pvCode = h('div', { class: 'pv-code' });
  const pv = h('div', { class: 'preview' + (table ? ' table' : ''), 'aria-live': 'polite' }, pvLabel, pvNote, pvCode);
  const matchLine = h('div', { class: 'match-line', 'aria-live': 'polite' });
  const pvTitle = h('div', { class: 'pv-title', text: 'Preview' });
  add(m.body, [form, ...(check || outcome ? [matchLine] : []), ...(noPreview ? [] : [pvTitle, pv]), err]);
  form.append(h('button', { type: 'submit', class: 'sr-only', tabindex: -1, 'aria-hidden': 'true' }));
  if (hint) form.prepend(h('p', { class: 'plain', text: hint }));
  if (said) form.prepend(h('p', { class: 'plain said', role: 'note', text: said }));

  let seq = 0, touched = false;
  form.addEventListener('input', () => { touched = true; }); form.addEventListener('change', () => { touched = true; });
  const doPreview = async () => {
    const my = ++seq;
    // Settings that are not complete yet are not sent: the engine could only answer with an error
    let incomplete = false; try { incomplete = !!ready && !ready(values()); } catch { incomplete = true; }
    if (incomplete) {
      clear(pvCode); err.textContent = ''; pv.classList.remove('loading', 'bad'); pv.classList.add('idle');
      pvLabel.textContent = touched ? 'Fill in the settings above to see the result.' : '';
      pv.hidden = pvTitle.hidden = !touched;   // nothing to say yet: not an empty box
      okBtn.disabled = true; if (outcome) matchLine.textContent = '';
      say('Fill in the settings above first.', null);
      return;
    }
    let p;
    try { p = params(); } catch (e) { setPv(null, e.message); return; }
    pv.hidden = pvTitle.hidden = false;
    pv.classList.add('loading');
    try {
      const r = await call('op_preview', { op, sheet: step ? step.sheet : sheet !== undefined ? sheet : ctx.sheetName, params: p, ...(table ? { result: true } : {}), ...(step ? { before_step: step.id } : {}) });
      if (my === seq) setPv(r, null);
    } catch (e) { if (my === seq) setPv(null, e.message); }
  };
  const setPv = (r, e) => {
    pv.hidden = pvTitle.hidden = false;
    clear(pvCode); err.textContent = '';
    pv.classList.remove('loading');
    pv.classList.toggle('bad', !!e);
    pv.classList.toggle('idle', !tried);
    okBtn.disabled = !!e; // an error the preview shows would only come back when the button is pressed
    say(e || '', e || null);
    pvNote.textContent = e ? '' : r.notice || '';
    if (e) { pvLabel.textContent = ''; pvCode.append(h('div', { class: 'pv-err', text: e })); if (outcome) matchLine.textContent = ''; return; }
    pvLabel.textContent = r.label;
    if (outcome) { const o = r.result ? outcome(r.result, step ? null : sh, values()) : null; matchLine.textContent = o?.text || ''; matchLine.classList.toggle('warn', !!o?.warn); }
    if (table) pvCode.append(resultTable(r.result, r.result_error, sh?.columns.map((c) => String(c.label))));
    pvCode.append(showCode(r.code));
  };
  // The code the step will run: a closed part that is remembered, so the people who read it have it open every time
function showCode(code) {
  let on = false; try { on = localStorage.getItem('bamboosheet.showcode') === '1'; } catch { /* closed */ }
  const d = h('details', { class: 'pv-show', ...(on ? { open: '' } : {}) }, h('summary', { text: 'Show code' }), codeBlock(code));
  d.addEventListener('toggle', () => { try { localStorage.setItem('bamboosheet.showcode', d.open ? '1' : '0'); } catch { /* ignore */ } });
  return d;
}
  // How many rows find a partner, before anything is done.
  let cseq = 0;
  const doCheck = async () => {
    if (!check) return;
    const my = ++cseq;
    let q; try { q = check(values()); } catch { q = null; }
    if (!q) { matchLine.textContent = ''; return; }
    try {
      const r = await call('join_check', { sheet: step ? step.sheet : sheet !== undefined ? sheet : ctx.sheetName, params: q.params });
      if (my !== cseq) return;
      matchLine.classList.remove('warn');
      const parts = [`${fmtInt(r.matched)} of ${fmtInt(r.left_rows)} rows have a match` + (r.left_only ? `, ${fmtInt(r.left_only)} have none.` : '.')];
      if (r.right_only) parts.push(`${fmtInt(r.right_only)} rows of the other sheet are not used.`);
      if (r.repeats_left_rows) { parts.push(q.lookup ? 'Some keys repeat in the other sheet: the first match is used.' : 'Some keys repeat in the other sheet, so rows of this sheet are repeated.'); matchLine.classList.add('warn'); }
      matchLine.textContent = parts.join(' ');
    } catch { if (my === cseq) matchLine.textContent = ''; }
  };
  const previewSoon = debounce(() => { doPreview(); doCheck(); }, 160);
  m.cleanup.push(() => { seq++; cseq++; previewSoon.cancel(); });

  const okBtn = h('button', { class: 'btn primary', type: 'button', onClick: () => apply() }, primary);
  // Why the button is grey, beside it. `grey(values, error)` of a window may name a setting in More options that solves it: that is opened.
  const why = h('span', { class: 'ok-why', role: 'status', 'aria-live': 'polite' });
  let opened = false;
  const say = (text, error) => {
    let r = { text };
    try { r = { ...r, ...(grey ? grey(values(), error) : {}) }; } catch { /* the plain reason stays */ }
    why.textContent = r.text || ''; why.title = r.text || '';
    if (r.open && !opened) { const x = ctrls.find((c) => c.f.key === r.open); if (x?.f.more) { opened = true; more.reveal(); flash(x.wrap, `${x.f.short || x.f.label || x.f.text}, in More options`); } }
  };
  m.foot.append(why, h('button', { class: 'btn', type: 'button', onClick: () => m.close() }, 'Cancel'), okBtn);
  let busy = false;   // a second Enter must not apply twice; the disabled button does not stop the form's submit
  async function apply() {
    if (busy) return;
    err.textContent = ''; tried = true;
    let p; try { p = params(); } catch (e) { err.textContent = e.message; return; }
    busy = true; okBtn.disabled = true;
    const onError = (e) => { err.textContent = e.message; };
    let st;
    try { st = step ? await mutation('step_update', { id: step.id, params: p }, { onError }) : await runOp(op, p, { sheet: sheet !== undefined ? sheet : ctx.sheetName, onError }); }
    finally { busy = false; okBtn.disabled = false; }
    if (st) {
      m.close(); ctx.grid?.focus();
      if (op === 'compare' && !step) { // the counts are in the label of the step, which is out of sight in the panel
        const mine = (st.steps || []).reduce((a, x) => (!a || x.id > a.id ? x : a), null);
        if (mine?.label) (await import('./toast.js')).info(mine.label, 8000);
      }
    }
  }
  refresh();
  if (step && more.el.classList.contains('set')) more.reveal(); // a step that uses a hidden setting shows it
  if (!noPreview) doPreview();
  doCheck();
  const target = reveal ? ctrls.find((x) => x.f.key === reveal) : null;
  if (target) {
    if (target.f.more) more.reveal();
    flash(target.wrap, `${target.f.short || target.f.label || target.f.text}, in More options`);
    (target.wrap.querySelector('input, select, textarea, button') || okBtn).focus({ preventScroll: true });
  } else {
    const first = form.querySelector('input[type=text], textarea') || form.querySelector('select, input');
    (first || okBtn).focus();
  }
  return m;
}

// ---- op specs -----------------------------------------------------------------------------

function selInfo(name, shape, cols) {
  const s = shape || (name ? ctx.state.sheets.find((x) => x.name === name) || sheetInfo() : sheetInfo());
  const sel = cols && cols.length ? { c0: cols[0], c1: cols[cols.length - 1], r0: 0, r1: 0, cols } : ctx.selection || { c0: 0, c1: 0, r0: 0, r1: 0 };
  const top = Math.max(0, (s?.columns.length || 1) - 1);
  const c0 = Math.min(sel.c0, top);
  const c1 = Math.min(sel.c1, top);
  // Every selected column, also from separate ranges.
  const span = (sel.cols && sel.cols.length ? sel.cols : Array.from({ length: c1 - c0 + 1 }, (_, n) => c0 + n)).filter((c) => c <= top);
  const kinds = (s?.columns || []).map((c) => c.kind);
  return { s, c0, c1, span, kinds, keys: kinds.map((k, n) => (k !== 'number' ? n : -1)).filter((n) => n >= 0), firstNum: Math.max(0, kinds.indexOf('number')), firstKey: Math.max(0, kinds.findIndex((k) => k !== 'number')) };
}

// Key pairs for combining: every id-like column both sheets have by name, otherwise the first pair of the same kind.
function pairKeys(L, R, c0 = 0) {
  if (!L || !R) return [{ l: c0, r: 0 }];
  const named = [];
  L.forEach((c, l) => { const r = R.findIndex((x) => x.label === c.label); if (r >= 0) named.push({ l, r }); });
  // Only columns that look like an id are keys: whole numbers, text, dates, not measured decimals (temp). None left: the first shared one.
  const idLike = (c) => c.kind !== 'number' || /^u?int/i.test(c.dtype || '');
  const ids = named.filter(({ l, r }) => idLike(L[l]) && idLike(R[r]));
  if (named.length) return ids.length ? ids : [named[0]];
  const order = [c0, ...L.map((_, n) => n).filter((n) => n !== c0)];
  // the column that is selected, of whatever type, comes first: a number key gets a number key
  const at = L[c0] ? R.findIndex((x) => x.kind === L[c0].kind) : -1;
  if (at >= 0) return [{ l: c0, r: at }];
  for (const wantKey of [true, false]) for (const l of order) {
    if (!L[l] || (wantKey && L[l].kind === 'number')) continue;
    const r = R.findIndex((x) => x.kind === L[l].kind);
    if (r >= 0) return [{ l, r }];
  }
  return [{ l: c0, r: 0 }];
}
function sharedKeys(i) {
  const other = ctx.state.sheets.find((s) => s.name !== (i.s?.name ?? ctx.sheetName));
  return pairKeys(i.s?.columns, other?.columns, i.c0);
}
// Turn columns into rows: keep every column that is not a number, melt the numbers, so that nothing is dropped.
function unpivotDefaults(i) {
  const nums = i.kinds.map((k, n) => (k === 'number' ? n : -1)).filter((n) => n >= 0);
  const ids = i.kinds.map((k, n) => (k !== 'number' ? n : -1)).filter((n) => n >= 0);
  if (!nums.length) return { ids: ids.slice(0, 1), values: ids.slice(1) };
  return { ids, values: nums };
}
// The type a column most likely should have, from what is in it, and never one that would blank a value.
function guessType(i) {
  const g = ctx.grid, c = i.span[0] ?? i.c0, col = i.s?.columns[c];
  if (!g || !col) return 'text';
  const vals = [];
  for (let r = 0; r < Math.min(200, i.s.rows); r++) { const v = g.getCell(r, c); if (v === undefined) break; if (v !== null) vals.push(v); }
  if (!vals.length) return 'text';
  const strs = vals.every((v) => typeof v === 'string');
  if (strs) {
    const t = vals.map((v) => v.trim()).filter((x) => x !== '');
    if (!t.length) return 'text';
    // numbers written as text: money ($608.89, 1,234.50 EUR), "1 234,5", 12%, (5) for -5
    const bare = t.map((x) => x.replace(/^\((.*)\)$/, '-$1').replace(/[$\u20ac\u00a3\u00a5%]/g, '').replace(/\s*(EUR|USD|GBP)\s*$/i, '').trim());
    const plain = /^[-+]?(\d+|\d{1,3}(,\d{3})+|\d{1,3}(\.\d{3})+|\d{1,3}( \d{3})+)([.,]\d+)?([eE][-+]?\d+)?$|^[-+]?[.,]\d+$/;
    if (bare.every((x) => plain.test(x))) {
      const decimals = bare.some((x) => /[.,]\d{1,2}$/.test(x) || /[.,]\d+[eE]/.test(x) || /^[-+]?[.,]\d/.test(x)) || t.some((x) => /%/.test(x));
      const whole = bare.every((x) => /^[-+]?[1-9]?\d*$/.test(x) && !/^[-+]?0\d/.test(x));
      return whole && !decimals && t.every((x) => !/[$\u20ac\u00a3\u00a5%]/.test(x)) ? 'integer' : 'number';
    }
    if (t.every((x) => /^\d{4}-\d{1,2}-\d{1,2}([ T]\d{1,2}:\d{2}(:\d{2})?)?$/.test(x) || /^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$/.test(x))) return 'date';
    if (t.every((x) => /^(yes|no|true|false|y|n)$/i.test(x))) return 'boolean';
    if (col.kind !== 'text') return 'text';
    const distinct = g.profile?.(c)?.unique ?? new Set(vals).size;   // the profile counts the whole column; else the rows loaded
    return distinct <= 50 && distinct <= Math.max(2, Math.floor(i.s.rows / 2)) ? 'category' : 'text';
  }
  if (col.kind === 'number' && vals.every((v) => Number.isInteger(v))) return 'integer';
  return 'text';
}
const BY = [['day', 'by day'], ['week', 'by week'], ['month', 'by month'], ['quarter', 'by quarter'], ['year', 'by year'], ['weekday', 'by weekday']];
// A sensible period for a date column from the span of its data.
function smartBy(c) {
  const p = ctx.grid?.profile(c);
  const a = Date.parse(p?.min), b = Date.parse(p?.max);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 'month';
  const days = (b - a) / 864e5;
  return days >= 1460 ? 'year' : days >= 150 ? 'month' : days >= 21 ? 'week' : 'day';
}
// A column slot that offers a period when the column holds dates.
const keyItem = (i) => [{ key: 'col', type: 'col', cls: 'grow' },
  { key: 'by', type: 'select', options: BY, show: (v) => i.kinds[v.col] === 'date' }];
const keyBlank = (i, col) => ({ col, by: smartBy(col) });
const pickKey = (i) => (list) => list.map((x) => (i.kinds[x.col] === 'date' && x.by ? { col: x.col, by: x.by } : x.col));
const keyInv = (list, i) => (list || []).map((k) => (typeof k === 'object' && k ? { col: k.col, by: k.by } : { col: k, by: i.kinds[k] === 'date' ? smartBy(k) : undefined }));
const FILTER_OPS = [['eq', 'is'], ['ne', 'is not'], ['gt', 'is greater than'], ['ge', 'is at least'], ['lt', 'is less than'], ['le', 'is at most'],
  ['contains', 'contains'], ['not_contains', 'does not contain'], ['starts', 'starts with'], ['ends', 'ends with'], ['in', 'is one of'], ['not_in', 'is none of'],
  ['between', 'is between'], ['blank', 'is blank'], ['not_blank', 'is not blank'], ['formula', 'a formula is true']];
const FN = [['sum', 'Sum'], ['mean', 'Average'], ['median', 'Median'], ['min', 'Minimum'], ['max', 'Maximum'], ['count', 'Count'], ['nunique', 'Distinct count'], ['std', 'Std deviation'], ['first', 'First'], ['last', 'Last']];
const SHOW = [[null, 'The value'], ['percent_total', '% of the grand total'], ['percent_row', '% of its row'], ['percent_column', '% of its column'], ['percent_first', '% of the first column']];
const SHOW_GROUP = [[null, 'The value'], ['percent_total', '% of the grand total']];
const dropNull = (vals) => vals.map((v) => { const o = { ...v }; if (o.show_as == null) delete o.show_as; return o; });
const INTO = { key: 'into', type: 'text', short: 'Result sheet', label: 'Put the result in a new sheet named', placeholder: 'Automatic name', more: true };
const noEmpty = (o) => { for (const k of Object.keys(o)) if (o[k] === '' || o[k] === null || o[k] === undefined) delete o[k]; return o; };
const colItem = [{ key: 'col', type: 'col', cls: 'grow' }];
const pick = (list) => list.map((x) => x.col);


// "Learn from": figures such as a median or a mean come from these rows only, then apply to all rows (so test rows leak nothing).
const LEARN = 'Figures such as the average or the median are worked out from these rows only, and then used for every row. Choose the training rows, so that nothing of the validation or test rows leaks into what you prepare.';
function fitFields(i, when) {
  const split = (i.s?.columns || []).findIndex((c) => String(c.label).toLowerCase() === 'split');
  const on = (v) => v.fit_mode === 'part' && (!when || when(v));
  return [
    { key: 'fit_mode', type: 'select', label: 'Learn from', more: true, show: when, help: LEARN, options: [['all', 'All rows'], ['part', 'Only the rows where a column has one value']] },
    { key: 'fit_col', type: 'col', label: 'The column', more: true, value: split >= 0 ? split : i.firstKey, show: on },
    { key: 'fit_value', type: 'text', label: 'has the value', more: true, value: 'train', show: on }];
}
const fitOf = (v) => (v.fit_mode === 'part' ? { fit: { col: v.fit_col, value: v.fit_value } } : {});
const fitInv = (p) => (p.fit ? { fit_mode: 'part', fit_col: p.fit.col, fit_value: p.fit.value } : { fit_mode: 'all' });
// A sheet that already has a column "split" (made by Split into train, validation and test): said, not assumed.
const splitNote = (i) => ({ key: 'splitnote', type: 'note', text: () => ((i.s?.columns || []).some((c) => String(c.label).toLowerCase() === 'split')
  ? { text: 'This sheet has a column \u201csplit\u201d. To learn only from the training rows, open More options and choose \u201cOnly the rows where split has the value train\u201d.' } : null) });

// A window that takes rows away says how many before it does: a warning when it would take every row or more than half of them.
function goneNote(res, shape, advice) {
  if (!shape) return null;
  const total = shape?.rows ?? 0, gone = total - res.total_rows;
  if (total > 0 && res.total_rows === 0) return { warn: true, text: `This removes every row (${fmtInt(total)} of ${fmtInt(total)}). ${advice}` };
  if (total > 1 && gone > total / 2) return { warn: true, text: `This removes more than half of the rows (${fmtInt(gone)} of ${fmtInt(total)}). ${advice}` };
  return { text: `Removes ${fmtInt(gone)} of ${fmtInt(total)} rows.` };
}

// The column to split: the one that is selected when it holds text, else the first column of text
const textStart = (i) => { if (['text', 'category'].includes(i.kinds[i.c0])) return i.c0; const t = i.kinds.indexOf('text'); return t >= 0 ? t : i.c0; };

const SPECS = {
  sort: (i, o) => ({
    title: 'Sort', sub: 'sort_values', primary: 'Sort',
    fields: [{ key: 'by', type: 'list', label: 'Sort by', add: 'Then by', value: o.by ?? [{ col: o.col ?? i.c0, asc: o.asc ?? true }], blank: () => ({ col: 0, asc: true }),
      item: [{ key: 'col', type: 'col', cls: 'grow' }, { key: 'asc', type: 'select', options: sortOptions('text'), optionsFor: (v) => sortOptions(i.s?.columns[v.col]?.kind) }] },
    { key: 'match_case', type: 'check', short: 'Upper and lower case sort separately', text: 'Upper and lower case sort separately', value: !!o.match_case, more: true }],
    build: (v) => noEmpty({ by: v.by, match_case: v.match_case ? true : undefined }),
  }),
  filter: (i, o) => ({
    title: 'Filter rows', primary: 'Filter', width: 580,
    ready: (v) => v.conditions.every((c) => (c.op === 'formula' ? String(c.formula || '').trim() !== '' : ['in', 'not_in'].includes(c.op) ? (c.values || []).length > 0
      : ['blank', 'not_blank'].includes(c.op) ? true : c.op === 'between' ? c.value !== '' && c.value2 !== '' : c.value !== '')),
    fields: [
      { key: 'conditions', type: 'list', label: 'Keep rows where', add: 'Add a condition', blank: () => ({ col: i.c0, op: 'contains', value: '' }),
        value: [{ col: o.col ?? i.c0, op: o.op ?? 'contains', value: o.value ?? '' }],
        item: [{ key: 'col', type: 'col', cls: 'grow', show: (v) => v.op !== 'formula' }, { key: 'op', type: 'select', options: FILTER_OPS },
          { key: 'formula', type: 'text', formula: true, bare: true, placeholder: 'price * quantity > 100', show: (v) => v.op === 'formula', cls: 'grow wide' },
          { key: 'value', type: 'text', placeholder: 'Value', show: (v) => !['blank', 'not_blank', 'formula', 'in', 'not_in'].includes(v.op), cls: 'grow' },
          { key: 'values', type: 'values', show: (v) => v.op === 'in' || v.op === 'not_in', cls: 'grow wide' },
          { key: 'value2', type: 'text', placeholder: 'and', show: (v) => v.op === 'between', cls: 'grow' },
          { key: 'match_case', type: 'check', text: 'Match upper and lower case', show: (v) => ['eq', 'ne', 'in', 'not_in'].includes(v.op), cls: 'grow wide' }] },
      { key: 'match', type: 'select', label: 'Keep rows that match', options: [['all', 'All of the conditions'], ['any', 'Any of the conditions']], show: (v) => v.conditions.length > 1 },
      { ...INTO, short: 'Result sheet', label: 'Put matching rows in a new sheet named', placeholder: 'Leave empty to filter this sheet' },
    ],
    inv: (p) => ({
      conditions: (p.conditions || []).map((c) => c.formula != null ? { col: i.c0, op: 'formula', formula: c.formula } : ({ col: c.col, op: c.op,
        value: c.op === 'between' ? c.value?.[0] ?? '' : Array.isArray(c.value) ? '' : c.value ?? '',
        values: (c.op === 'in' || c.op === 'not_in') ? (Array.isArray(c.value) ? c.value : c.value == null ? [] : [c.value]) : [],
        value2: c.op === 'between' ? c.value?.[1] ?? '' : '', match_case: !!c.match_case })),
      match: p.match, into: p.into,
    }),
    build: (v) => noEmpty({
      conditions: v.conditions.map((c) => {
        if (c.op === 'formula') return { formula: String(c.formula ?? '').trim() };
        const o2 = { col: c.col, op: c.op };
        if (c.op === 'between') o2.value = [c.value, c.value2 ?? ''];
        else if (c.op === 'in' || c.op === 'not_in') o2.value = c.values;
        else if (c.op !== 'blank' && c.op !== 'not_blank') o2.value = c.value;
        if (c.match_case && ['eq', 'ne', 'in', 'not_in'].includes(c.op)) o2.match_case = true;
        return o2;
      }), match: v.conditions.length > 1 ? v.match : 'all', into: v.into,
    }),
  }),
  drop_duplicates: () => ({ title: 'Remove duplicates', sub: 'drop_duplicates', primary: 'Remove', table: true, width: 560, fields: [
    { key: 'cols', type: 'cols', label: 'Rows count as duplicates when these columns match', help: 'Tick nothing to compare whole rows.' },
    { key: 'keep', type: 'select', label: 'Keep', options: [['first', 'The first of each'], ['last', 'The last of each']] }],
    outcome: (res, shape) => goneNote(res, shape, 'Look at fewer columns, or tick nothing to compare whole rows.') }),
  drop_missing: (i, o) => {
    const some = i.span.length < (i.s?.columns.length || 0); // columns picked on the sheet: look at those; nothing picked: only rows that are empty everywhere
    return { title: 'Remove rows with empty cells', sub: 'dropna', primary: 'Remove', table: true, width: 560, fields: [
      { key: 'cols', type: 'cols', label: 'Look at these columns', value: o.cols ?? (some ? i.span : []), help: 'Tick nothing to look at all columns.' },
      { key: 'how', type: 'select', label: 'Remove a row when', value: o.how ?? (some ? 'any' : 'all'), options: [['any', 'Any of them is empty'], ['all', 'All of them are empty']] }],
      outcome: (res, shape) => goneNote(res, shape, 'Look at fewer columns, or choose “All of them are empty”.') };
  },
  fill_missing: (i) => ({ title: 'Fill empty cells', sub: 'fillna', primary: 'Fill', fields: [
    { key: 'cols', type: 'cols', label: 'Columns', value: i.span },
    { key: 'method', type: 'select', label: 'Fill with', options: [['value', 'A value'], ['mean', 'The average'], ['median', 'The median'], ['mode', 'The most common value'], ['ffill', 'The value above'], ['bfill', 'The value below'], ['interpolate', 'A value between the ones around it'], ['zero', 'Zero']] },
    { key: 'value', type: 'text', label: 'Value', show: (v) => v.method === 'value' },
    { key: 'by', type: 'list', label: 'Separately for each', more: true, add: 'Add a column', min: 0, value: [], blank: () => ({ col: i.keys[0] ?? 0 }), item: colItem,
      help: 'The average, median, most common value or the rows above are taken inside each group, for example inside each city.' },
    ...fitFields(i, (v) => ['mean', 'median', 'mode'].includes(v.method)),
    { key: 'flag', type: 'check', more: true, text: 'Add a column that marks which cells were empty (0 or 1)', value: false }],
    ready: (v) => v.method !== 'value' || v.value !== '',
    inv: (p) => ({ ...p, by: (p.by || []).map((col) => ({ col })), ...fitInv(p) }),
    build: (v) => noEmpty({ cols: v.cols, method: v.method, value: v.method === 'value' ? v.value : undefined, by: v.by.length ? pick(v.by) : undefined, ...fitOf(v), flag: v.flag ? true : undefined }) }),
  change_type: (i, o) => ({ title: 'Change data type', sub: 'astype', primary: 'Change', fields: [
    { key: 'cols', type: 'cols', label: 'Columns', value: i.span },
    { key: 'to', type: 'select', label: 'Convert to', value: o.to ?? guessType(i), options: [['number', 'Number'], ['integer', 'Whole number'], ['text', 'Text'], ['date', 'Date'], ['category', 'Category'], ['boolean', 'True / false']] },
    { key: 'day_first', type: 'select', label: 'Dates such as 03/04/2024 are', show: (v) => v.to === 'date', value: o.day_first ?? null,
      options: [[null, 'Worked out from the data (automatic)'], [true, 'Day first: 3 April'], [false, 'Month first: March 4']] }],
    build: (v) => noEmpty({ cols: v.cols, to: v.to, day_first: v.to === 'date' ? v.day_first : undefined }) }),
  text: (i, o) => ({ title: 'Clean text', sub: 'str.strip, str.lower, ...', primary: 'Apply', fields: [
    { key: 'cols', type: 'cols', label: 'Columns', value: i.span },
    { key: 'how', type: 'steps', label: 'Make it (tick one or more)', value: [].concat(o.how ?? 'trim'), exclusive: [['lower', 'upper', 'title']],
      options: [['trim', 'Trimmed (no spaces at the ends)'], ['tidy', 'Tidy (trimmed, and repeated spaces made single)'], ['lower', 'lower case'], ['upper', 'UPPER CASE'], ['title', 'Title Case']] }],
    inv: (p) => ({ cols: p.cols, how: [].concat(p.how ?? []) }),
    build: (v) => ({ cols: v.cols, how: v.how.length === 1 ? v.how[0] : v.how }) }),
  replace: (i) => ({ title: 'Find and replace', sub: 'replace', primary: 'Replace', ready: (v) => v.find !== '',
    grey: (v, e) => (v.find === '' ? { text: 'Type what to find first.' } : e && !v.whole_cell && /no text column|cannot occur/.test(e) ? { open: 'whole_cell' } : {}), fields: [
    { key: 'find', type: 'text', label: 'Find' }, { key: 'replace', type: 'text', label: 'Replace with' },
    { key: 'whole_cell', type: 'check', text: 'Match the whole cell only', value: false, more: true },
    { key: 'cols', type: 'cols', label: 'Look in', value: i.span.length > 1 || i.s?.columns.length === 1 ? i.span : [], help: 'Tick nothing to look in all columns.' }] }),
  tidy_names: () => ({ title: 'Tidy column names', sub: 'columns.str.strip', primary: 'Tidy', width: 560, table: true, fields: [
    { key: 'case', type: 'select', label: 'Names become', options: [['keep', 'The same, without spaces at the ends or doubled spaces'], ['snake', 'snake_case: lower case, words joined by underscores']] }],
    hint: 'Formulas and later steps follow the new names.' }),
  split_column: (i) => ({ title: 'Split a column', sub: 'str.split', primary: 'Split', width: 560, table: true, fields: [
    { key: 'col', type: 'col', label: 'Column', value: textStart(i) }, { key: 'separator', type: 'text', label: 'Separator', value: ',' }] }),
  group: (i, o = {}) => ({ title: 'Summarize by group', sub: 'groupby', primary: 'Group', width: 620, table: true, fields: [
    { key: 'keys', type: 'list', label: 'Rows: one line per', add: 'Add a column', min: 1, value: o.keys ?? [keyBlank(i, i.firstKey)], blank: () => keyBlank(i, i.keys[1] ?? 0), item: keyItem(i) },
    { key: 'aggs', type: 'list', label: 'Values: calculate', add: 'Add a value', blank: () => ({ col: i.firstNum, fn: 'sum' }), value: o.aggs ?? [{ col: i.firstNum, fn: 'sum' }],
      item: [{ key: 'col', type: 'col', cls: 'grow' }, { key: 'fn', type: 'select', options: FN, aria: 'Combine with' }, { key: 'show_as', type: 'select', options: SHOW_GROUP, aria: 'Show as' }] }, INTO],
    inv: (p) => ({ keys: keyInv(p.keys, i), aggs: p.aggs, into: p.into }),
    build: (v) => noEmpty({ keys: pickKey(i)(v.keys), aggs: dropNull(v.aggs), into: v.into }) }),
  pivot: (i, o = {}) => ({ title: 'Pivot table', sub: 'pivot_table', primary: 'Pivot', width: 720, table: true, fields: [
    { key: 'rows', type: 'list', label: 'Rows', add: 'Add', min: 1, group: 'a', value: o.rows ?? [keyBlank(i, i.firstKey)], blank: () => keyBlank(i, i.keys[2] ?? 0), item: keyItem(i) },
    { key: 'columns', type: 'list', label: 'Columns (optional)', add: 'Add', min: 0, group: 'a', value: o.columns ?? [], blank: () => keyBlank(i, i.keys[1] ?? i.keys[0] ?? 0), item: keyItem(i) },
    { key: 'values', type: 'list', label: 'Values', add: 'Add', blank: () => ({ col: i.firstNum, fn: 'sum' }), value: o.values ?? [{ col: i.firstNum, fn: 'sum' }],
      item: [{ key: 'col', type: 'col', cls: 'grow' }, { key: 'fn', type: 'select', options: FN, aria: 'Combine with' }, { key: 'show_as', type: 'select', options: SHOW, aria: 'Show as' }] },
    { key: 'totals', type: 'check', text: 'Totals (add a Total row and column)', value: false }, INTO],
    inv: (p) => ({ rows: keyInv(p.rows, i), columns: keyInv(p.columns, i), values: p.values || (p.value != null ? [{ col: p.value, fn: p.fn || 'sum' }] : undefined), totals: !!p.totals, into: p.into }),
    build: (v) => noEmpty({ rows: pickKey(i)(v.rows), columns: pickKey(i)(v.columns), values: dropNull(v.values), totals: v.totals ? true : undefined, into: v.into }) }),
  unpivot: (i) => {
    const n = i.s?.columns.length || 0;
    const rest = (v, drop) => Array.from({ length: n }, (_, c) => c).filter((c) => !v.includes(c) && !drop.includes(c));
    return { title: 'Turn columns into rows', sub: 'melt', primary: 'Turn into rows', width: 600, table: true, ready: (v) => v.values.some((c) => !v.drop.includes(c)), fields: [
      { key: 'values', type: 'cols', label: 'Tick the columns to turn into rows. The others stay as they are.', value: unpivotDefaults(i).values },
      { key: 'drop', type: 'cols', short: 'Columns to leave out of the result', label: 'Leave these columns out of the result', value: [], empty: true, more: true },
      { key: 'var_name', type: 'text', short: 'Names column', label: 'Names column: holds the old column names', placeholder: 'variable', more: true },
      { key: 'value_name', type: 'text', short: 'Values column', label: 'Values column: holds the values', placeholder: 'value', more: true }, INTO],
      inv: (p) => ({ values: p.values, drop: (() => { const kept = [...(p.ids || []), ...(p.values || [])]; return Array.from({ length: n }, (_, c) => c).filter((c) => !kept.includes(c)); })(), var_name: p.var_name, value_name: p.value_name, into: p.into }),
      build: (v) => noEmpty({ ids: rest(v.values, v.drop), values: v.values.filter((c) => !v.drop.includes(c)), var_name: v.var_name, value_name: v.value_name, into: v.into }) };
  },
  transpose: () => ({ title: 'Rotate rows and columns', sub: 'transpose', primary: 'Rotate', width: 520, table: true,
    hint: 'Swaps every row with every column. The original row names become the new column names.',
    fields: [INTO], build: (v) => noEmpty({ ...v }) }),
  join: (i) => ({ title: 'Combine two sheets', sub: 'merge', primary: 'Combine', width: 620, table: true, fields: [
    { key: 'other', type: 'sheet', label: 'Combine this sheet with', exclude: true, group: 'a' },
    { key: 'how', type: 'select', label: 'Rows to keep', group: 'a', options: [['left', 'All rows of this sheet'], ['inner', 'Only rows found in both'], ['right', 'All rows of the other sheet'], ['outer', 'All rows of both']] },
    { key: 'pairs', type: 'pairs', label: 'Rows match when', from: 'other', c0: i.c0, value: sharedKeys(i) },
    { key: 'validate', type: 'select', label: 'Expect the match to be', more: true, options: [[null, 'Anything'], ['one_to_one', 'One row to one row'], ['one_to_many', 'One row here to many there'], ['many_to_one', 'Many rows here to one there']] },
    { ...INTO, label: 'Result in a new sheet' },
    { key: 'indicator', type: 'check', short: 'Add a column that says where each row came from', text: 'Add a column that says where each row came from', value: false, more: true }],
    inv: (p) => ({ other: p.other, how: p.how, pairs: (p.left_on || []).map((l, n) => ({ l, r: (p.right_on || [])[n] ?? 0 })), validate: p.validate ?? null, indicator: !!p.indicator, into: p.into }),
    check: (v) => (v.pairs.length ? { params: { other: v.other, left_on: v.pairs.map((x) => x.l), right_on: v.pairs.map((x) => x.r) } } : null),
    build: (v) => noEmpty({ other: v.other, how: v.how, left_on: v.pairs.map((x) => x.l), right_on: v.pairs.map((x) => x.r), validate: v.validate, indicator: v.indicator ? true : undefined, into: v.into }) }),
  lookup: (i, o = {}) => ({ title: 'Look up from another sheet', sub: 'lookup', primary: 'Look up', width: 620, table: true, ready: (v) => !!v.other && v.cols.length > 0,
    hint: 'Adds columns from the other sheet to the rows you have. No rows are added or removed.', fields: [
    { key: 'key', type: 'col', label: 'Match this column of this sheet', value: sharedKeys(i)[0].l },
    { key: 'other', type: 'sheet', label: 'with the other sheet', exclude: true },
    { key: 'other_key', type: 'col', label: 'and this column of the other sheet', from: 'other', matchWith: 'key', value: sharedKeys(i)[0].r },
    { key: 'cols', type: 'cols', label: 'Bring these columns over', from: 'other', value: [], empty: true },
    { key: 'match', type: 'select', label: 'A key that is not found', more: true, value: o.match ?? 'exact',
      options: [['exact', 'Matches exactly (otherwise left empty)'], ['next_smaller', 'Takes the next smaller value (tiers, brackets)'], ['next_larger', 'Takes the next larger value']] }],
    check: (v) => (v.cols && v.other ? { lookup: true, params: { other: v.other, left_on: [v.key], right_on: [v.other_key] } } : null),
    build: (v) => noEmpty({ ...v, match: v.match === 'exact' ? undefined : v.match }) }),
  stack: () => ({ title: 'Append sheets', sub: 'concat', primary: 'Append', width: 560, table: true, ready: (v) => v.others.length > 0,
    hint: 'Puts the rows of other sheets under the rows of this one. Columns with the same name line up.', fields: [
    { key: 'others', type: 'sheets', label: 'Add the rows of', value: [] },
    { key: 'source_column', type: 'text', short: 'Column that says which sheet a row came from', label: 'Name of a column that says which sheet a row came from (optional)', placeholder: 'No such column', more: true }, INTO],
    build: (v) => noEmpty({ ...v }) }),
  compare: (i, o = {}) => {
    const cols = i.s?.columns || [];
    const at = (names) => (names || []).map((n) => cols.findIndex((c) => String(c.label) === String(n))).filter((n) => n >= 0);
    const label = (list) => list.map((c) => cols[c]?.label).filter((n) => n !== undefined);
    const other = likeSheet(i.s);
    return { title: 'Compare two sheets', sub: 'compare', primary: 'Compare', width: 720, table: true, ready: (v) => !!v.other && v.keys.length > 0,
      hint: 'This sheet is the older one. The result lists the rows that were added or removed, and the cells that changed, in a new sheet.', fields: [
      { key: 'other', type: 'sheet', label: 'Compare it with the newer sheet', exclude: true, value: o.other ?? other?.name },
      { key: 'keys', type: 'cols', label: 'Rows are the same row when these match', group: 'a', value: o.keys ?? [], help: 'Choose columns that name a row, such as an id. Row order does not matter.' },
      { key: 'ignore', type: 'cols', short: 'Columns to leave out of the comparison', label: 'Leave out of the comparison (optional)', value: [], more: true },
      { key: 'tolerance', type: 'number', short: 'Tolerance for numbers', label: 'Numbers may differ by up to (optional)', placeholder: '0', more: true },
      { key: 'as_text', type: 'check', short: 'Compare numbers and text as text', text: 'Compare numbers and text as text, so that 1 and "1" are the same', value: false, more: true }],
      inv: (p) => ({ other: p.other, keys: at(p.keys), ignore: at(p.ignore), tolerance: p.tolerance ?? '', as_text: !!p.as_text }),
      build: (v) => noEmpty({ other: v.other, keys: label(v.keys), ignore: v.ignore.length ? label(v.ignore) : undefined, tolerance: v.tolerance || undefined, as_text: v.as_text ? true : undefined }) };
  },
  running: (i) => ({ title: 'Running total or moving average', sub: 'cumsum, rolling, rank', primary: 'Add column', width: 620, table: true, fields: [
    { key: 'col', type: 'col', label: 'Column', value: i.firstNum },
    { key: 'how', type: 'select', label: 'Calculate', options: [['sum', 'Running total'], ['mean', 'Moving average'], ['max', 'Highest so far'], ['rank', 'Rank (1 = highest)'], ['previous', 'Value of the row before'], ['change', 'Change from the row before'], ['percent_change', '% change from the row before']] },
    { key: 'window', type: 'number', label: 'Average over how many rows', placeholder: 'All rows so far', show: (v) => v.how === 'mean' },
    { key: 'back', type: 'number', label: 'How many rows before', placeholder: '1', value: null, help: '1 is the row just above, 12 is a year back in monthly data.', show: (v) => ['change', 'percent_change', 'previous'].includes(v.how) },
    { key: 'by', type: 'list', label: 'Start again for each (optional)', add: 'Add a column', min: 0, value: [], blank: () => ({ col: i.keys[0] ?? 0 }), item: colItem },
    { key: 'order', type: 'col', label: 'In the order of (optional)', optional: true, help: 'Leave empty to use the rows as they are.' }],
    inv: (p) => ({ ...p, back: p.window, by: (p.by || []).map((c) => ({ col: c })) }),
    build: (v) => noEmpty({ col: v.col, how: v.how, window: v.how === 'mean' ? v.window : ['change', 'percent_change', 'previous'].includes(v.how) && v.back > 1 ? v.back : undefined, by: v.by.length ? pick(v.by) : undefined, order: v.order }) }),
  flag_outliers: (i) => ({ title: 'Flag unusual values', sub: 'IQR, z-score', primary: 'Flag', width: 560, table: true,
    hint: 'Adds a column that says True where a value is far from the others. Nothing is removed.', fields: [
    { key: 'col', type: 'col', label: 'Column', value: i.firstNum },
    { key: 'method', type: 'select', label: 'Unusual means', options: [['iqr', 'Far outside the middle half of the values (IQR)'], ['zscore', 'More than 3 standard deviations from the average']] }],
    build: (v) => ({ ...v }) }),
  describe: () => ({ title: 'Summary statistics', sub: 'describe', primary: 'Create', fields: [INTO], hint: 'Makes a new sheet with the count, the average, the spread and the range of every number column.', build: (v) => noEmpty({ ...v }) }),
  value_counts: (i) => ({ title: 'Count values', sub: 'value_counts', primary: 'Count', fields: [{ key: 'col', type: 'col', label: 'Column', value: i.c0 }, INTO], build: (v) => noEmpty({ ...v }) }),
  correlation: () => ({ title: 'Correlation', sub: 'corr', primary: 'Create', fields: [INTO], hint: 'Correlation of all numeric columns.', build: (v) => noEmpty({ ...v }) }),
  reset_index: () => ({ title: 'Renumber the rows', sub: 'reset_index', primary: 'Renumber', fields: [{ key: 'drop', type: 'check', text: 'Throw away the old row labels', value: true }] }),
  split_rows: (i, o = {}) => ({ title: 'Split into train, validation and test', primary: 'Split', width: 580, table: true,
    ready: (v) => Math.abs((v.train || 0) + (v.val || 0) + (v.test || 0) - 100) < 0.1 && v.train > 0 && (v.method === 'random' || v.col != null),
    fields: [
      { key: 'method', type: 'select', label: 'Split', options: [['random', 'At random'], ['stratified', 'At random, with the same share of every class in each part'], ['time', 'By time: the oldest rows train, the newest test'], ['group', 'By id: all rows of one id stay together']] },
      { key: 'col', type: 'col', label: 'Column: the class, the time or the id', value: i.firstKey, show: (v) => v.method !== 'random' },
      { key: 'train', type: 'number', label: 'Train %', value: 70, group: 'shares' }, { key: 'val', type: 'number', label: 'Validation %', value: 15, group: 'shares' }, { key: 'test', type: 'number', label: 'Test %', value: 15, group: 'shares' },
      { key: 'sum', type: 'note', text: (v) => { const t = (v.train || 0) + (v.val || 0) + (v.test || 0); return Math.abs(t - 100) < 0.1 ? null : { warn: true, text: `The shares add up to ${t} %. They must add up to 100 %. Leave validation at 0 to have two parts.` }; } },
      { key: 'name', type: 'text', label: 'Name of the new column', placeholder: 'split', more: true },
      { key: 'seed', type: 'number', label: 'Seed: the same number gives the same split again', value: 42, more: true, show: (v) => v.method !== 'time' }],
    inv: (p) => ({ ...p, train: Math.round((p.parts?.train || 0) * 10000) / 100, val: Math.round((p.parts?.val || 0) * 10000) / 100, test: Math.round((p.parts?.test || 0) * 10000) / 100 }),
    build: (v) => noEmpty({ method: v.method, col: v.method === 'random' ? undefined : v.col,
      parts: Object.fromEntries([['train', v.train], ['val', v.val], ['test', v.test]].filter(([, x]) => x > 0).map(([k, x]) => [k, x / 100])), seed: v.seed ?? 42, name: v.name }) }),
  transform: (i, o = {}) => ({ title: 'Scale or limit values', primary: 'Apply', width: 580, table: true,
    ready: (v) => v.cols.length > 0 && (v.how !== 'clip' || (v.low !== null && v.high !== null && v.low < v.high)),
    fields: [
      splitNote(i),
      { key: 'cols', type: 'cols', label: 'Columns', value: i.span.filter((c) => i.kinds[c] === 'number') },
      { key: 'how', type: 'select', label: 'Do this', options: [['clip', 'Cut off extreme values'], ['standardize', 'Standardize: average 0, spread 1'], ['minmax', 'Scale to between 0 and 1'], ['robust', 'Robust scale: median 0, middle half 1'], ['log1p', 'Logarithm of 1 + the value'], ['rank', 'Rank, as a share between 0 and 1']] },
      { key: 'low', type: 'number', label: 'Cut off below the point where this % of the values are lower', value: 1, show: (v) => v.how === 'clip' },
      { key: 'high', type: 'number', label: 'Cut off above the point where this % of the values are lower', value: 99, show: (v) => v.how === 'clip' },
      { key: 'into', type: 'select', label: 'Put the result', options: [['new', 'In new columns, next to the old ones'], ['same', 'Over the old values']] },
      { key: 'by', type: 'list', label: 'Separately for each', more: true, add: 'Add a column', min: 0, value: [], blank: () => ({ col: i.keys[0] ?? 0 }), item: colItem,
        help: 'The figures are worked out inside each group. This cannot be combined with learning from some rows only.' },
      ...fitFields(i, (v) => v.how !== 'log1p' && v.how !== 'rank')],
    inv: (p) => ({ ...p, low: p.low != null ? Math.round(p.low * 10000) / 100 : 1, high: p.high != null ? Math.round(p.high * 10000) / 100 : 99, by: (p.by || []).map((col) => ({ col })), ...fitInv(p) }),
    build: (v) => noEmpty({ cols: v.cols, how: v.how, low: v.how === 'clip' ? v.low / 100 : undefined, high: v.how === 'clip' ? v.high / 100 : undefined, into: v.into,
      by: v.by.length ? pick(v.by) : undefined, ...fitOf(v) }) }),
  encode: (i, o = {}) => ({ title: 'Categories to numbers', primary: 'Apply', width: 600, table: true,
    ready: (v) => v.cols.length > 0 && (v.how !== 'ordinal' || v.order.trim() !== '') && (v.how !== 'rare' || v.min_count > 0),
    fields: [
      splitNote(i),
      { key: 'cols', type: 'cols', label: 'Columns', value: i.span.filter((c) => i.kinds[c] !== 'number') },
      { key: 'how', type: 'select', label: 'Turn each category into', options: [['onehot', 'One column per category, 0 or 1'], ['ordinal', 'A number in an order you give: 0, 1, 2...'], ['frequency', 'The share of rows that have the category'], ['target', 'The average of a number column for the category'], ['rare', 'Keep the common ones, call the rare ones \u201cOther\u201d']] },
      { key: 'order', type: 'text', label: 'The categories in order, first to last, separated by commas', placeholder: 'small, medium, large', show: (v) => v.how === 'ordinal' },
      { key: 'target', type: 'col', label: 'Number column to average', value: i.firstNum, show: (v) => v.how === 'target' },
      { key: 'min_count', type: 'number', label: 'A category with fewer rows than this is rare', value: 10, show: (v) => v.how === 'rare' },
      { key: 'smoothing', type: 'number', label: 'Smoothing: how many rows a category needs before its own average is trusted', value: 10, more: true, show: (v) => v.how === 'target' },
      { key: 'other', type: 'text', label: 'Name for the rare ones', value: 'Other', more: true, show: (v) => v.how === 'rare' },
      { key: 'drop_first', type: 'check', text: 'Leave out the first category (it is then 0 in every other column)', value: false, more: true, show: (v) => v.how === 'onehot' },
      ...fitFields(i, (v) => v.how !== 'ordinal')],
    inv: (p) => ({ ...p, order: Array.isArray(p.order) ? p.order.join(', ') : (p.order || ''), ...fitInv(p) }),
    build: (v) => noEmpty({ cols: v.cols, how: v.how, order: v.how === 'ordinal' ? v.order.split(',').map((x) => x.trim()).filter(Boolean) : undefined,
      target: v.how === 'target' ? v.target : undefined, smoothing: v.how === 'target' && v.smoothing !== 10 ? v.smoothing : undefined,
      min_count: v.how === 'rare' ? v.min_count : undefined, other: v.how === 'rare' && v.other !== 'Other' ? v.other : undefined,
      drop_first: v.how === 'onehot' && v.drop_first ? true : undefined, ...fitOf(v) }) }),
  sample_rows: (i) => ({ title: 'Random sample', primary: 'Take the sample', width: 520, table: true,
    ready: (v) => (v.mode === 'n' ? v.n > 0 : v.share > 0 && v.share <= 100),
    fields: [
      { key: 'mode', type: 'select', label: 'Take', options: [['n', 'A number of rows'], ['frac', 'A share of the rows']] },
      { key: 'n', type: 'number', label: 'How many rows', value: Math.min(100, i.s?.rows || 100), show: (v) => v.mode === 'n' },
      { key: 'share', type: 'number', label: 'Percent of the rows', value: 10, show: (v) => v.mode === 'frac' },
      // A new sheet is the start: the rows that are not taken are not thrown away unless the person says so
      { key: 'where', type: 'select', label: 'Put the sample', options: [['new', 'In a new sheet. This sheet stays as it is.'], ['replace', 'Replace this sheet. The other rows are removed from it.']] },
      { key: 'by', type: 'list', label: 'The same share from each group', more: true, add: 'Add a column', min: 0, value: [], blank: () => ({ col: i.keys[0] ?? 0 }), item: colItem },
      { key: 'shuffle', type: 'check', short: 'Shuffle the order of the rows', text: 'Shuffle the order of the rows (otherwise they keep their order)', value: false, more: true },
      { key: 'seed', type: 'number', short: 'Seed for the random choice', label: 'Seed: the same number gives the same rows again', value: 42, more: true },
      { ...INTO, label: 'Name of the new sheet', placeholder: 'Automatic name', show: (v) => v.where === 'new' }],
    inv: (p) => ({ mode: p.frac != null ? 'frac' : 'n', n: p.n ?? Math.min(100, i.s?.rows || 100), share: p.frac != null ? Math.round(p.frac * 10000) / 100 : 10, where: p.into ? 'new' : 'replace', by: (p.by || []).map((col) => ({ col })),
      shuffle: !!p.shuffle, seed: p.seed ?? 42, into: p.into }),
    build: (v) => noEmpty({ n: v.mode === 'n' ? v.n : undefined, frac: v.mode === 'frac' ? v.share / 100 : undefined, by: v.by.length ? pick(v.by) : undefined,
      seed: v.seed ?? 42, shuffle: v.shuffle ? true : undefined, into: v.where === 'new' ? (v.into || uniqueSheetName(`${i.s?.name || 'sheet'}_sample`)) : undefined }) }),
  relation: (i) => ({ title: 'What goes with a column', primary: 'Make the sheet', width: 560, table: true,
    hint: 'Makes a new sheet that says how strongly each other column goes with the one you choose, the strongest first. It tells you about links, not about causes.',
    fields: [
      { key: 'target', type: 'col', label: 'The column to explain', value: i.c0 },
      { key: 'cols', type: 'cols', label: 'Look only at these columns (none ticked: all of them)', value: [], empty: true, more: true },
      { ...INTO, more: true }],
    build: (v) => noEmpty({ target: v.target, cols: v.cols.length ? v.cols : undefined, into: v.into }) }),
  add_column: (i, o) => ({ title: 'Add column', primary: 'Add', width: 480, ready: (v) => v.name.trim() !== '', fields: [
    { key: 'name', type: 'text', label: 'Name', value: o.name ?? '' },
    { key: 'formula', type: 'text', formula: true, label: 'Formula (optional)', value: o.formula ?? '', placeholder: '=price * quantity', help: 'A formula fills the whole column. Leave empty for a blank column.' }],
    build: (v) => noEmpty({ name: v.name, formula: v.formula.trim() ? (v.formula.trim().startsWith('=') ? v.formula.trim() : '=' + v.formula.trim()) : undefined, at: o.at ?? o.step?.params?.at }) }),
  new_sheet: () => ({ title: 'New blank sheet', primary: 'Create', sheet: null, fields: [
    { key: 'name', type: 'text', label: 'Name', value: uniqueSheetName('sheet') },
    { key: 'rows', type: 'number', label: 'Rows', value: 20 }, { key: 'cols', type: 'number', label: 'Columns', value: 5 }] }),
  rename_sheet: () => ({ title: 'Rename sheet', primary: 'Rename', ready: (v) => v.name.trim() !== '' && v.name !== ctx.sheetName, fields: [{ key: 'name', type: 'text', label: 'New name', value: ctx.sheetName }] }),
  duplicate_sheet: () => ({ title: 'Duplicate sheet', primary: 'Duplicate', fields: [{ key: 'name', type: 'text', label: 'Name of the copy', placeholder: 'Automatic name' }], build: (v) => noEmpty({ ...v }) }),
};

export function uniqueSheetName(base) {
  const names = new Set(ctx.state?.sheets.map((s) => s.name) || []);
  if (!names.has(base)) return base;
  for (let n = 2; ; n++) if (!names.has(base + n)) return base + n;
}

export const hasDialog = (op) => !!SPECS[op];

// The settings that wait in "More options" of the windows, for the search: built from the windows themselves, so that the two never differ.
let hiddenCache = null;
export function dialogSettings() {
  if (hiddenCache) return hiddenCache;
  if (!ctx.state?.sheets?.length) return [];
  const out = [];
  let info;
  try { info = selInfo(null, null, null); } catch { return out; }
  for (const op of Object.keys(SPECS)) {
    let spec;
    try { spec = SPECS[op](info, {}); } catch { continue; }
    for (const f of spec.fields || []) {
      const name = f.short || f.label || f.text;
      if (f.more && name) out.push({ op, key: f.key, title: spec.title, name: name.replace(/\s*\(optional\)$/, ''), help: f.help || '' });
    }
  }
  return (hiddenCache = out);
}

// Keys to start with for two sheets: columns both have that tell one row from another (no blanks, every value once); an id of
// whole numbers or text before a measured decimal. When no single column does, the columns of text, dates and whole numbers both have.
// The other sheet that has the most column names in common with this one: the likeliest one to compare with.
function likeSheet(mine) {
  const names = new Set((mine?.columns || []).map((c) => String(c.label)));
  let best = null, most = -1;
  for (const x of ctx.state.sheets) {
    if (x.name === mine?.name) continue;
    const n = x.columns.filter((c) => names.has(String(c.label))).length;
    if (n > most) { best = x; most = n; }
  }
  return best;
}
async function compareKeys() {
  const mine = sheetInfo();
  const other = likeSheet(mine);
  if (!mine || !other) return [];
  const idLike = (c) => c.kind !== 'number' || /^u?int/i.test(c.dtype || '');
  const common = mine.columns.map((c, l) => [l, c]).filter(([, c]) => other.columns.some((x) => x.label === c.label));
  let facts = new Map();
  try {
    const ask = common.slice(0, 500);
    for (let tries = 0; tries < 8; tries++) {
      const r = await call('columns_table', { sheet: mine.name, sort: 'c', offset: 0, limit: 500 });
      facts = new Map(r.rows.map((x) => [x.c, x]));
      if (r.ready || !ask.length) break;
      await new Promise((ok) => setTimeout(ok, 250));
    }
  } catch { /* the choice below falls back on the types */ }
  const unique = common.filter(([l]) => { const f = facts.get(l); return f && f.blanks === 0 && f.distinct === mine.rows; });
  const best = unique.find(([, c]) => idLike(c)) || unique[0];
  if (best) return [best[0]];
  return common.filter(([, c]) => idLike(c) && c.kind !== 'bool').map(([l]) => l).slice(0, 3);
}

// opts.step = a step with op, sheet and params: the same dialog, filled in, applying with step_update.
export async function openOpDialog(op, opts = {}) {
  const step = opts.step || null;
  // Editing a step: the columns are those of the sheet as it was before that step.
  let shape = null;
  if (step) {
    try {
      const base = ctx.state.sheets.find((s) => s.name === step.sheet);
      const r = await call('columns', { sheet: step.sheet, before_step: step.id });
      if (base && r?.columns) shape = { ...base, columns: r.columns };
    } catch { /* the current sheet is a fair guess */ }
  }
  if (op === 'compare' && !step && !opts.keys) opts = { ...opts, keys: await compareKeys() };
  const spec = SPECS[op]?.(selInfo(step?.sheet, shape, opts.cols), opts);
  if (!spec) throw new Error('No dialog for ' + op);
  if (step) {
    const ov = spec.inv ? spec.inv(step.params || {}) : step.params || {};
    spec.fields = spec.fields.map((f) => (f.key in ov ? { ...f, value: ov[f.key], base: f } : f));
    spec.primary = 'Update';
    spec.title = 'Edit: ' + spec.title;
  }
  return formDialog({ ...spec, op, sheet: step ? step.sheet : spec.sheet, extra: step ? undefined : opts.extra, step, shape, said: step ? undefined : opts.said, reveal: opts.reveal });
}

// ---- file browser, open and save ----------------------------------------------------------

const LAST = 'bamboosheet.lastdir';
const rememberDir = (p) => { try { localStorage.setItem(LAST, p); } catch { /* storage blocked */ } };
const lastDir = () => { try { return localStorage.getItem(LAST) || undefined; } catch { return undefined; } };
const isFullPath = (name) => name.startsWith('/') || /^[A-Za-z]:[\\/]/.test(name);
export const joinPath = (dir, name) => (isFullPath(name) ? name : dir.replace(/[\\/]+$/, '') + '/' + name);
const fmtSize = (n) => (n == null ? '' : n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : (n / 1048576).toFixed(1) + ' MB');

const DRIVES = '::drives';
export const NO_FOLDER = 'The folder could not be listed. Choose another folder, or type a full path.';
export function browser({ onFile, onActivate, onDrives, mode }) {
  let cur = '', parent = null, drives = false, pending = null, asked = 0;
  const pathIn = h('input', { class: 'path', spellcheck: false, 'aria-label': 'Folder' });
  const up = h('button', { type: 'button', class: 'btn small', title: 'Parent folder', onClick: () => parent && go(parent) }, icon('up', 12));
  const list = h('div', { class: 'files', role: 'listbox', 'aria-label': 'Files' });
  const msg = h('div', { class: 'files-msg' });
  const el = h('div', { class: 'browser' }, h('div', { class: 'browser-bar' }, up, pathIn), list, msg);
  // typing in the file name box narrows the list to the names that contain it
  let narrow = '';
  const applyNarrow = () => {
    const q = narrow.trim().toLowerCase();
    let shown = 0;
    for (const row of list.children) { const hit = !q || row.querySelector('.fname')?.textContent.toLowerCase().includes(q); row.hidden = !hit; if (hit) shown++; }
    msg.textContent = q && !shown && list.children.length ? 'No file here has this in its name.' : '';
  };
  function go(path) {
    const my = ++asked;
    pending = load(path, my).then((listed) => { if (my === asked) pending = null; return listed; });
    return pending;
  }
  // For OK / Enter: wait for the listing that is on its way. False: there is no folder to put this name in.
  async function folderFor(name) {
    let listed = true;
    while (pending) listed = await pending;
    return isFullPath(name) || (listed && !!cur);
  }
  async function load(path, my) {
    msg.textContent = '';
    try {
      const r = await call('ls', path ? { path } : {});
      if (my !== asked) return true; // another folder was asked for since
      cur = r.path; parent = r.parent; drives = !!r.drives || r.path === DRIVES;
      pathIn.value = drives ? 'This PC' : cur; if (!drives) rememberDir(cur);
      onDrives?.(drives);
      up.disabled = !parent || parent === cur;
      clear(list);
      for (const e of r.entries) {
        const usable = e.dir || mode === 'save' || e.openable;
        const row = h('div', { class: 'file' + (e.dir ? ' dir' : '') + (usable ? '' : ' dim'), role: 'option', tabindex: usable ? 0 : -1 },
          icon(e.dir ? 'folder' : 'file', 14), h('span', { class: 'fname', text: e.name }), h('span', { class: 'fsize', text: e.dir ? '' : fmtSize(e.size) }));
        const pick = () => {
          if (e.dir) go(e.path);
          else if (usable) { list.querySelectorAll('.file.on').forEach((x) => x.classList.remove('on')); row.classList.add('on'); onFile(e); }
        };
        row.addEventListener('click', pick);
        row.addEventListener('dblclick', () => { if (!e.dir && usable) onActivate?.(e); });
        row.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); pick(); if (!e.dir) onActivate?.(e); } });
        list.append(row);
      }
      if (!r.entries.length) msg.textContent = 'This folder is empty.';
      narrow = ''
      return true;
    } catch (e) { if (my === asked) msg.textContent = e.message; return false; }
  }
  pathIn.addEventListener('keydown', (e) => { if (e.isComposing) return; if (e.key === 'Enter') { e.preventDefault(); go(pathIn.value.trim() === 'This PC' ? DRIVES : pathIn.value.trim()); } });
  go(lastDir());
  return { el, go, folderFor, narrow: (q) => { narrow = q; applyNarrow(); }, get cur() { return cur; }, get drives() { return drives; } };
}

export function openFileDialog({ reveal } = {}) {
  const m = modal({ title: 'Open', width: 560 });
  const name = h('input', { class: 'path', spellcheck: false, placeholder: 'File name or full path', 'aria-label': 'File' });
  const hasDocs = ctx.state?.sheets.length > 0;
  const replace = h('input', { type: 'checkbox' });
  const err = errorBox();
  const br = browser({ mode: 'open', onFile: (e) => { name.value = e.name; }, onActivate: () => go() });
  const more = moreOptions({ id: 'dialog.open', children: [
    hasDocs ? h('label', { class: 'check', 'data-setting': 'replace' }, replace, h('span', { text: 'Replace the current document instead of adding sheets to it' })) : null,
    h('p', { class: 'plain small', text: 'CSV, TSV, Excel, JSON, Parquet and Feather files add sheets. A Jupyter notebook (.ipynb) or Python script replaces the document.' })] });
  replace.addEventListener('change', () => more.setCount(replace.checked ? 1 : 0));
  add(m.body, [br.el, h('div', { class: 'field' }, h('label', { class: 'flabel', text: 'File' }), name), more.el, err]);
  name.addEventListener('input', () => br.narrow(name.value));
  if (reveal) revealSetting(more, m.el, reveal, 'Replace the current document');
  const ok = h('button', { class: 'btn primary', onClick: () => go() }, 'Open');
  const withSettings = h('button', { class: 'btn', title: 'See the lines of the file and choose how it is read', onClick: () => go(true) }, 'Open with settings\u2026');
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), withSettings, ok);
  name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go(); } });
  let busy = false;
  async function go(settings = false) {
    if (busy) return;
    if (!name.value.trim()) { err.textContent = 'Pick a file first.'; return; }
    err.textContent = ''; busy = true; ok.disabled = true;
    const listed = await br.folderFor(name.value.trim());
    if (!m.el.isConnected) return; // closed while the folder was still being listed
    const stop = br.drives ? 'Open a drive and pick a file in it.' : !listed ? NO_FOLDER : !name.value.trim() ? 'Pick a file first.' : '';
    if (stop) { err.textContent = stop; busy = false; ok.disabled = false; return; }
    const path = joinPath(br.cur, name.value.trim());
    if (settings === true) { m.close(); openImportDialog({ path, replace: replace.checked }); return; }
    const st = await mutation('open', { path, replace: replace.checked, ask: true }, { onError: (e) => {
      if (e.body?.large) { m.close(); largeDialog(e, path, replace.checked); }
      else if (e.body?.import) { m.close(); openImportDialog({ path, replace: replace.checked, reason: e.message }); }
      else err.textContent = e.message;
    } }).finally(() => { busy = false; });
    ok.disabled = false;
    if (st) { m.close(); ctx.grid?.focus(); }
  }
  name.focus();
}

export function saveDialog(kind, { reveal } = {}) {
  const isData = kind === 'data';
  const m = modal({ title: isData ? 'Save data' : 'Save script', width: 560 });
  const sheets = ctx.state.sheets;
  const sheetSel = isData && sheets.length > 1 ? h('select', { 'aria-label': 'Sheet' }, ...sheets.map((s) => h('option', { value: s.name, text: s.name, selected: s.name === ctx.sheetName }))) : null;
  const name = h('input', { class: 'path', spellcheck: false, 'aria-label': 'File name', value: isData ? (ctx.sheetName || 'data') + '.csv' : 'analysis.py' });
  const err = errorBox();
  let overwrite = false, confirmPart = false, loadFirst = null;   // confirmPart: it was said that only a part of the file is in the sheet
  const withData = h('input', { type: 'checkbox' });
  const dataOpt = !isData && ctx.state?.has_inputs ? h('div', { class: 'field' }, h('label', { class: 'check' }, withData, h('span', { text: 'Include the data' })),
    h('div', { class: 'fhelp', text: 'Some data was passed in from Python, so the script cannot rebuild it. The data is saved next to the script and the script loads it.' })) : null;
  const br = browser({ mode: 'save', onFile: (e) => { name.value = e.name; reset(); }, onDrives: (d) => { ok.disabled = d; } });
  const ok = h('button', { class: 'btn primary', onClick: () => go() }, 'Save');
  let csvShow = () => {};
  const reset = () => { overwrite = false; confirmPart = false; loadFirst?.remove(); loadFirst = null; ok.classList.add('primary'); ok.textContent = 'Save'; err.textContent = ''; csvShow(); };
  name.addEventListener('input', reset);
  if (sheetSel) sheetSel.addEventListener('change', () => { name.value = sheetSel.value + (name.value.match(/\.\w+$/)?.[0] || '.csv'); reset(); showCsv(); });
  // CSV only: separator, decimal sign and encoding. "Excel in Europe" is the quick choice for the usual case.
  const CSV_QUICK = [['standard', 'Standard: comma, point, utf-8', { sep: ',', decimal: '.', encoding: 'utf-8' }], ['europe', 'Excel in Europe: semicolon, comma, utf-8-sig', { sep: ';', decimal: ',', encoding: 'utf-8-sig' }]];
  const sel = (label, options) => { const el = h('select', { 'aria-label': label }, ...options.map(([v, t]) => h('option', { value: v, text: t }))); return el; };
  const quickSel = sel('Ready-made settings', [...CSV_QUICK.map(([k, t]) => [k, t]), ['own', 'Own choice']]);
  const sepSel = sel('Separator', [[',', 'Comma ,'], [';', 'Semicolon ;'], ['\t', 'Tab'], ['|', 'Bar |']]);
  const decSel = sel('Decimal sign', [['.', 'Point  1.5'], [',', 'Comma  1,5']]);
  const encSel = sel('Encoding', [['utf-8', 'utf-8'], ['utf-8-sig', 'utf-8-sig (Excel reads accents)'], ['cp1252', 'cp1252 (Windows)']]);
  const fld = (label, el, key) => h('div', { class: 'field', 'data-setting': key }, h('label', { class: 'flabel', text: label }), el);
  const csvBox = moreOptions({ id: 'dialog.save', children: [fld('Ready-made settings', quickSel, 'preset'),
    h('div', { class: 'frow' }, fld('Separator', sepSel, 'separator'), fld('Decimal sign', decSel, 'decimal')), fld('Encoding', encSel, 'encoding')] });
  const csvCount = () => csvBox.setCount([sepSel.value !== ',', decSel.value !== '.', encSel.value !== 'utf-8'].filter(Boolean).length);
  for (const el of [sepSel, decSel, encSel, quickSel]) el.addEventListener('change', csvCount);
  const csvNow = () => isData && /\.csv$/i.test(name.value.trim());
  const showCsv = () => { csvBox.el.hidden = !csvNow(); };
  csvShow = showCsv;
  const matchQuick = () => { const k = CSV_QUICK.find(([, , o]) => o.sep === sepSel.value && o.decimal === decSel.value && o.encoding === encSel.value); quickSel.value = k ? k[0] : 'own'; };
  quickSel.addEventListener('change', () => { const k = CSV_QUICK.find(([id]) => id === quickSel.value); if (k) { sepSel.value = k[2].sep; decSel.value = k[2].decimal; encSel.value = k[2].encoding; } });
  for (const el of [sepSel, decSel, encSel]) el.addEventListener('change', matchQuick);
  name.addEventListener('input', showCsv);
  add(m.body, [br.el, dataOpt,
    sheetSel ? h('div', { class: 'field' }, h('label', { class: 'flabel', text: 'Sheet' }), sheetSel) : null,
    h('div', { class: 'field' }, h('label', { class: 'flabel', text: 'File name' }), name,
      h('div', { class: 'fhelp', text: isData ? 'The format follows the extension: .csv, .xlsx, .parquet or .json.' : 'A .py file with # %% cells. Use .ipynb from Export code for a notebook.' })), isData ? csvBox.el : null, err]);
  showCsv();
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), ok);
  name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); if (!e.repeat && !confirmPart) go(); } });   // once a part was asked about, only a click on the button confirms
  let busy = false;
  async function go() {
    if (busy) return;
    if (!name.value.trim()) { err.textContent = 'Type a file name.'; return; }
    busy = true; ok.disabled = true;
    const listed = await br.folderFor(name.value.trim());
    if (!m.el.isConnected) return; // closed while the folder was still being listed
    const stop = br.drives ? 'Open a drive and a folder first. Files cannot be saved in This PC.' : !listed ? NO_FOLDER : !name.value.trim() ? 'Type a file name.' : '';
    if (stop) { err.textContent = stop; busy = false; ok.disabled = br.drives; return; }
    const path = joinPath(br.cur, name.value.trim());
    const onError = (e) => {
      if (e.body?.part) {   // the sheet holds only a part of its file: said before anything is written, and asked again
        confirmPart = true; err.textContent = e.message;
        ok.textContent = e.body.replace_source ? 'Replace the file with this part' : 'Save only these rows';
        ok.classList.remove('primary');   // the safe choice is the highlighted one and has the focus
        if (!loadFirst) {
          loadFirst = h('button', { class: 'btn primary', onClick: async () => { m.close(); const { loadAll } = await import('./big.js'); loadAll(sheetSel ? sheetSel.value : ctx.sheetName); } }, 'Load all rows first');
          ok.before(loadFirst);
          loadFirst.focus();
        }
        return;
      }
      if (e.status === 409 || e.exists) { overwrite = true; ok.textContent = 'Replace'; err.textContent = 'A file with this name already exists. Press Replace to overwrite it.'; }
      else err.textContent = e.message;
    };
    let r;
    try {
      if (isData) r = await mutation('save_data', { sheet: sheetSel ? sheetSel.value : ctx.sheetName, path, overwrite, ...(confirmPart ? { confirm_part: true } : {}), ...(csvNow() ? { options: { sep: sepSel.value, decimal: decSel.value, encoding: encSel.value } } : {}) }, { onError });
      else r = await mutation('save_script', { path, overwrite, ...(dataOpt && withData.checked ? { with_data: true } : {}) }, { onError });
    } finally { busy = false; ok.disabled = false; }
    if (r) {
      m.close();
      const t = await import('./toast.js');
      const saved = 'Saved ' + path + (r.data?.length ? ` and ${r.data.length} data file${r.data.length === 1 ? '' : 's'}` : '');
      // What the file could not keep is said with it, and stays long enough to be read (this takes the place of the notice mutation showed).
      if (r.notice) t.info(`${saved}. Warning: ${r.notice}`, 60000, { label: 'OK', run: () => {} });
      else t.info(saved);
    }
  }
  name.focus(); name.select();
  if (reveal) revealSetting(csvBox, m.el, reveal, { separator: 'Separator', decimal: 'Decimal sign', encoding: 'Encoding', preset: 'Ready-made settings' }[reveal] || reveal);
}

const fmtGB = (g) => (g >= 10 ? g.toFixed(0) : g >= 0.1 ? g.toFixed(1) : g.toFixed(2)) + ' GB';
export const fmtBytes = (n) => (n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : n < 1073741824 ? (n / 1048576).toFixed(1) + ' MB' : (n / 1073741824).toFixed(2) + ' GB');

// The file would fill most of the free memory: let the person pick columns and rows, or open it anyway.
export function largeDialog(e, path, replaceDoc, options = null) {
  const b = e.body;
  const names = b.columns || [], sizes = b.sizes_gb || [];
  const m = modal({ title: 'This file is large', width: 560 });
  const on = new Set(names);
  const note = h('div', { class: 'large-note' });
  const rows = h('input', { type: 'text', inputMode: 'numeric', placeholder: b.rows ? `All ${fmtInt(b.rows)}` : 'All', spellcheck: false, 'aria-label': 'Only the first rows' });
  const err = errorBox();
  const estimate = () => {
    const n = parseInt(rows.value, 10);
    const frac = b.rows && n > 0 ? Math.min(1, n / b.rows) : 1;
    const gb = names.reduce((t, c, i) => t + (on.has(c) ? sizes[i] || 0 : 0), 0) * frac;
    note.textContent = names.length ? `With this choice: about ${fmtGB(gb)} of memory. ${fmtGB(b.free_gb)} are free.` : '';
    note.classList.toggle('warn', gb > 0.6 * b.free_gb);
    go.disabled = names.length > 0 && !on.size;
  };
  const list = h('div', { class: 'check-list', role: 'group', 'aria-label': 'Columns' });
  names.forEach((c, i) => {
    const cb = h('input', { type: 'checkbox', checked: true });
    cb.addEventListener('change', () => { cb.checked ? on.add(c) : on.delete(c); estimate(); });
    list.append(h('label', { class: 'check' }, cb, h('span', { text: c }), h('span', { class: 'kind', text: sizes[i] != null ? fmtGB(sizes[i]) : '' })));
  });
  const setAll = (v) => { list.querySelectorAll('input').forEach((x, i) => { x.checked = v; v ? on.add(names[i]) : on.delete(names[i]); }); estimate(); };
  const open = async (force) => {
    err.textContent = '';
    const body = { path, replace: replaceDoc };
    if (options && Object.keys(options).length) body.options = options;
    if (force) body.force = true;
    else {
      if (names.length && on.size < names.length) body.columns = names.filter((c) => on.has(c));
      const n = parseInt(rows.value, 10); if (n > 0) body.nrows = n;
    }
    go.disabled = anyway.disabled = true;
    const st = await mutation('open', body, { onError: (x) => { err.textContent = x.message; } });
    go.disabled = anyway.disabled = false;
    if (st) { m.close(); ctx.grid?.focus(); }
  };
  const go = h('button', { class: 'btn primary', onClick: () => open(false) }, 'Open this selection');
  const anyway = h('button', { class: 'btn', title: 'Open everything, whatever it takes', onClick: () => open(true) }, 'Open it all anyway');
  add(m.body, [h('p', { class: 'plain', text: e.message }),
    names.length ? h('div', { class: 'field' }, h('div', { class: 'flabel', text: 'Columns to open' }),
      h('div', { class: 'checks' }, h('div', { class: 'check-tools' },
        h('button', { type: 'button', class: 'link', onClick: () => setAll(true) }, 'All'), h('button', { type: 'button', class: 'link', onClick: () => setAll(false) }, 'None')), list)) : null,
    h('div', { class: 'field' }, h('label', { class: 'flabel', text: 'Only the first rows (optional)' }), rows), note, err]);
  rows.addEventListener('input', estimate);
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), anyway, go);
  estimate(); go.focus();
}

// Per column: what is missing, how many different values, how much memory.
export async function openOverview() {
  const sheetName = ctx.sheetName;
  const m = modal({ title: 'Overview', sub: sheetName, width: 720, help: 'overview' });
  m.body.append(h('div', { class: 'pv-hint', text: 'Looking at every column…' }));
  const foot = h('button', { class: 'btn primary', onClick: () => m.close() }, 'Close');
  m.foot.append(foot);
  try {
    const r = await call('overview', { sheet: sheetName });
    clear(m.body);
    const maxMem = Math.max(1, ...r.columns.map((c) => c.memory));
    const t = h('table', { class: 'rtable ov' },
      h('thead', {}, h('tr', {}, h('th', { text: 'Column' }), h('th', { class: 'num', text: 'Missing' }), h('th', { class: 'num', text: 'Different values' }), h('th', { text: 'Memory' }))),
      h('tbody', {}, ...r.columns.map((c) => h('tr', {},
        h('td', { text: c.name }),
        h('td', { class: 'num' }, h('span', { class: 'ov-n' + (c.missing ? '' : ' zero'), text: c.missing ? `${fmtInt(c.missing)} (${r.rows ? Math.max(0.1, c.missing / r.rows * 100).toFixed(c.missing / r.rows >= 0.1 ? 0 : 1) : 0}%)` : 'none' })),
        h('td', { class: 'num', text: fmtInt(c.distinct) }),
        h('td', {}, h('span', { class: 'ov-bar', style: { width: Math.max(2, c.memory / maxMem * 90) + 'px' } }), h('span', { class: 'ov-mem', text: fmtBytes(c.memory) }))))));
    const together = (r.missing_together || []).map((g) => h('li', { text: g.map((j) => r.columns[j]?.name ?? j).join(', ') }));
    add(m.body, [h('p', { class: 'plain', text: `${fmtInt(r.rows)} rows, ${r.columns.length} columns, ${fmtBytes(r.memory)} in memory.` }),
      h('div', { class: 'rtable-scroll tall' }, t),
      together.length ? h('div', { class: 'ov-together' }, h('div', { class: 'flabel', text: 'Empty in exactly the same rows' }), h('ul', {}, ...together)) : null]);
    m.foot.prepend(h('button', { class: 'btn', title: 'Store columns in smaller types. The values stay the same.', onClick: () => { m.close(); runOp('reduce_memory', {}); } }, 'Use less memory'));
  } catch (e) { clear(m.body); m.body.append(h('div', { class: 'form-error', text: e.message })); }
}

export { fmtInt };
