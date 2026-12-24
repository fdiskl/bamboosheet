// Pickers for sheets with very many columns: a searched list of at most LIMIT entries, never one element per column.
import { h, clear, icon, fmtInt } from './util.js';

export const LIMIT = 200;
export const MANY = 200; // above this many choices a plain <select> or checklist is replaced

// Entries whose label contains the words typed, those that start with them first; at most `limit`.
export function find(items, q, limit = LIMIT) {
  const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return { shown: items.slice(0, limit), total: items.length };
  const starts = [], inside = [];
  for (const it of items) {
    const l = String(it.label).toLowerCase();
    const hay = it.kind ? l + ' ' + String(it.kind).toLowerCase() : l;   // the type word counts too: "number" finds the number columns
    if (!words.every((w) => hay.includes(w))) continue;
    (l.startsWith(words[0]) ? starts : inside).push(it);
    if (starts.length >= limit) break;
  }
  const all = starts.concat(inside);
  return { shown: all.slice(0, limit), total: all.length + (starts.length >= limit ? 1 : 0), more: starts.length >= limit };
}

// A popup with a search box and a list; `pick(item)` is called with the chosen entry. Returns {el, close}.
export function popup(anchor, items, { pick, checked, multi, placeholder = 'Type to search', onClose, extra, aria = 'Search the list', initial = '', current }) {
  const input = h('input', { type: 'text', class: 'big-search', spellcheck: false, placeholder, 'aria-label': aria, role: 'combobox', 'aria-expanded': 'true', 'aria-autocomplete': 'list' });
  const list = h('div', { class: 'big-list', role: 'listbox' });
  const note = h('div', { class: 'big-note' });
  const el = h('div', { class: 'big-pop' }, input, list, note);
  let active = 0, shown = [], placed = false, first = true;
  input.value = initial;
  const paint = () => {
    const r = find(items, input.value);
    shown = (extra ? extra(input.value) : []).concat(r.shown);
    if (first && current != null) { const k = shown.findIndex((x) => String(x.value) === String(current)); if (k >= 0 && !input.value) active = k; }
    first = false;
    clear(list);
    if (active >= shown.length) active = Math.max(0, shown.length - 1);
    shown.forEach((it, i) => {
      const on = checked?.(it);
      const row = h('div', { class: 'big-item' + (i === active ? ' on' : '') + (it.disabled ? ' off' : ''), role: 'option', 'aria-selected': String(i === active), 'aria-disabled': it.disabled ? 'true' : null,
        onMousedown: (e) => { e.preventDefault(); if (!it.disabled) choose(it); } },
      multi ? h('span', { class: 'big-box' + (on ? ' on' : ''), text: on ? '✓' : '' }) : null, h('span', { class: 'big-label', text: String(it.label) }), it.kind ? h('span', { class: 'kind', text: it.kind }) : null);
      list.append(row);
    });
    if (!r.shown.length && !shown.length) list.append(h('div', { class: 'big-empty', text: 'Nothing matches.' }));
    note.textContent = r.total > r.shown.length || r.more ? `Showing ${fmtInt(r.shown.length)} of ${fmtInt(items.length)}. Type to narrow the list.` : '';
    list.querySelector('.on')?.scrollIntoView({ block: 'nearest' });
    if (el.isConnected && placed) place();
  };
  const choose = (it) => { pick(it); if (multi) paint(); else close(); };
  const key = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); active = Math.min(shown.length - 1, active + 1); paint(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); active = Math.max(0, active - 1); paint(); }
    else if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); if (shown[active] && !shown[active].disabled) choose(shown[active]); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
  };
  const down = (e) => { if (!el.contains(e.target) && e.target !== anchor) close(); };
  function close() { document.removeEventListener('mousedown', down, true); el.remove(); onClose?.(); }
  input.addEventListener('keydown', key);
  input.addEventListener('input', () => { active = 0; paint(); });
  document.body.append(el);
  // Below the button when the list fits there, else above it, else on the side with more room; the list shrinks to the room it has.
  const place = () => {
    const a = anchor.getBoundingClientRect();
    const room = { below: window.innerHeight - a.bottom - 10, above: a.top - 10 };
    const frame = el.offsetHeight - list.offsetHeight;   // search box, note and padding
    const want = Math.min(280, list.scrollHeight) + frame;
    const side = room.below >= Math.min(want, 300) || room.below >= room.above ? 'below' : 'above';
    list.style.maxHeight = Math.max(90, Math.min(280, room[side] - frame)) + 'px';
    const r = el.getBoundingClientRect();
    el.style.minWidth = Math.max(220, a.width) + 'px';
    el.style.left = Math.max(6, Math.min(a.left, window.innerWidth - r.width - 6)) + 'px';
    el.style.top = Math.max(6, side === 'below' ? a.bottom + 2 : a.top - el.offsetHeight - 2) + 'px';
  };
  paint(); place(); placed = true;
  document.addEventListener('mousedown', down, true);
  input.focus();
  return { el, close };
}

// A button that looks like a select. `.value` is the chosen value as text ('' for none); a 'change' event follows a choice.
export function bigSelect({ items, value, none, label }) {
  const btn = h('button', { type: 'button', class: 'big-select', 'aria-haspopup': 'listbox', 'aria-label': label || 'Column' });
  let list = none ? [{ value: '', label: none }, ...items] : items, cur = value == null ? '' : String(value), open = null;
  const paint = () => { const it = list.find((x) => String(x.value) === cur); btn.textContent = it ? it.label : (none || ''); btn.append(icon('chevron', 10)); };
  Object.defineProperty(btn, 'value', { get: () => cur, set: (v) => { cur = v == null ? '' : String(v); paint(); } });
  btn.setItems = (next) => { list = none ? [{ value: '', label: none }, ...next] : next; paint(); };
  btn.addEventListener('click', () => {
    if (open) { open.close(); return; }
    open = popup(btn, list, { pick: (it) => { cur = String(it.value); paint(); btn.dispatchEvent(new Event('change', { bubbles: true })); }, onClose: () => { open = null; btn.focus(); } });
  });
  btn.addEventListener('keydown', (e) => { if (!open && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); btn.click(); } });
  paint();
  return btn;
}

// A checklist of many entries: what is ticked as chips, a search box that opens the searched list.
export function bigChecks({ items, selected, onChange, label }) {
  const sel = selected;
  const chips = h('div', { class: 'big-chips' });
  const btn = h('button', { type: 'button', class: 'big-select', 'aria-haspopup': 'listbox', 'aria-label': label || 'Columns', text: 'Search and tick columns' });
  const byValue = new Map(items.map((it) => [it.value, it]));
  const draw = () => {
    clear(chips);
    const ticked = [...sel].sort((a, b) => a - b);
    if (ticked.length > 40) { chips.append(h('span', { class: 'big-note', text: `${fmtInt(ticked.length)} columns chosen` })); chips.style.display = ''; return; }
    for (const v of ticked) chips.append(h('span', { class: 'vchip' }, h('span', { class: 'vtext', text: byValue.get(v)?.label ?? String(v) }),
      h('button', { type: 'button', class: 'vx', 'aria-label': 'Remove ' + (byValue.get(v)?.label ?? v), onClick: () => { sel.delete(v); draw(); onChange(); } }, icon('close', 9))));
    chips.style.display = ticked.length ? '' : 'none';
  };
  let open = null;
  btn.addEventListener('click', () => {
    if (open) { open.close(); return; }
    open = popup(btn, items, { multi: true, checked: (it) => sel.has(it.value), pick: (it) => { sel.has(it.value) ? sel.delete(it.value) : sel.add(it.value); draw(); onChange(); }, onClose: () => { open = null; } });
  });
  draw();
  const el = h('div', { class: 'big-checks' }, chips, btn);
  return { el, redraw: draw };
}

// What a row to go to can be typed as: "2503", "price 2503" or "price2503". Returns {row: 0-based position, label?, cols: [column numbers to offer], text}.
// A column name is only used when it is clear which column is meant; otherwise every column that fits is offered.
export function parseRowQuery(text, cols) {
  const t = text.trim();
  if (!t) return null;
  const lower = t.toLowerCase();
  if (cols.some((c) => String(c.label).toLowerCase() === lower)) return null;   // a column called exactly that
  const num = (x) => +x.replace(/[,\s_]/g, '');
  const plain = /^#?\s*(\d[\d,\s_]*)$/.exec(t);
  if (plain) return { row: num(plain[1]), cols: [] };
  const m = /^(.*?[^\d,\s_:#])[\s:#]*(\d[\d,_]*)$/.exec(t) || /^(.*?[^\d,\s_:#])\s+(\d[\d,\s_]*)$/.exec(t);
  if (!m) return null;
  const name = m[1].trim().toLowerCase();
  const exact = cols.map((c, i) => (String(c.label).toLowerCase() === name ? i : -1)).filter((i) => i >= 0);
  const found = exact.length ? exact : cols.map((c, i) => (String(c.label).toLowerCase().startsWith(name) ? i : -1)).filter((i) => i >= 0);
  const any = found.length ? found : cols.map((c, i) => (String(c.label).toLowerCase().includes(name) ? i : -1)).filter((i) => i >= 0);
  return any.length ? { row: num(m[2]), cols: any.slice(0, 6) } : null;
}

// Go to a column by typing part of its name, or to a row by typing its number (Ctrl+G, or a click on the name box).
// onRow(row, col|null) gets a 0-based row; the number typed is what the grid shows in its row headers.
export function goToColumn(grid, onPick, onRow) {
  const cols = grid.info?.columns || [];
  const anchor = document.querySelector('.namebox') || document.body;
  const items = cols.map((c, i) => ({ value: i, label: c.label, kind: c.kind }));
  const extra = onRow ? (q) => {
    const p = parseRowQuery(q, cols);
    if (!p || !(p.row >= 1)) return [];
    const total = grid.rows;
    // the row the person means: the one with that label in the row headers when the sheet shows its own index, else that position
    let r = p.row - 1;
    if (!grid.showsPositions()) for (let i = 0; i < Math.min(grid.loadedRows, 20000); i++) if (grid.indexLabel(i) === String(p.row)) { r = i; break; }
    if (r >= total) return [{ label: `There is no row ${fmtInt(p.row)}. The sheet has ${fmtInt(total)} rows${grid.disk && !grid.disk.done ? ' so far' : ''}.`, disabled: true, value: -1 }];
    const rowLabel = grid.showsPositions() ? fmtInt(p.row) : String(p.row);
    if (!p.cols.length) return [{ label: `Go to row ${rowLabel}`, kind: r >= grid.loadedRows && grid.disk ? 'from the file' : '', go: { row: r, col: null }, value: -1 }];
    return p.cols.map((c) => ({ label: `Go to ${cols[c].label}, row ${rowLabel}`, kind: r >= grid.loadedRows && grid.disk ? 'from the file' : '', go: { row: r, col: c }, value: c }));
  } : null;
  return popup(anchor, items, { placeholder: onRow ? 'Go to: part of a column name, or a row number' : 'Go to column: type part of its name', extra,
    pick: (it) => (it.go ? onRow(it.go.row, it.go.col) : onPick(it.value)) });
}
