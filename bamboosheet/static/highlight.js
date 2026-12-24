// "Highlight cells": a view-only colour rule for one column (nothing in the data or the code changes).
// Rules that need the whole column (repeats, largest, smallest) use exact facts from the engine, or say they cannot.
import { h, clear } from './util.js';
import { modal, errorBox } from './dialogs.js';

const COMMON = [['empty', 'is empty'], ['dups', 'is repeated in the column']];
const RULES = {
  number: [['gt', 'is greater than'], ['lt', 'is less than'], ['between', 'is between'], ['eq', 'is equal to'], ['top', 'is among the largest 10'], ['bottom', 'is among the smallest 10'], ...COMMON],
  date: [['gt', 'is after'], ['lt', 'is before'], ['between', 'is between'], ['eq', 'is on'], ...COMMON],
  text: [['contains', 'contains'], ['eq', 'is'], ...COMMON],
};
const COLORS = [[1, 'Yellow'], [2, 'Green'], [3, 'Pink']];
const NOTES = {
  dups: 'Looks at every value of the column, and marks the ones that appear more than once.',
  top: 'Marks the 10 largest cells. Cells equal to the 10th are marked too.',
  bottom: 'Marks the 10 smallest cells. Cells equal to the 10th are marked too.',
};

export function openHighlightDialog(grid, c) {
  const col = grid.info.columns[c];
  const rules = RULES[col.kind] || RULES.text;
  const cur = grid.getHighlight(c);
  const m = modal({ title: 'Highlight cells', sub: col.label, width: 420, help: 'highlight' });
  const rule = h('select', { 'aria-label': 'Highlight cells that' }, ...rules.map(([k, t]) => h('option', { value: k, text: t })));
  if (cur && rules.some(([k]) => k === cur.rule)) rule.value = cur.rule;
  const a = h('input', { type: 'text', spellcheck: false, 'aria-label': 'Value', placeholder: col.kind === 'date' ? '2024-06-30' : 'Value', value: cur?.a ?? '' });
  const b = h('input', { type: 'text', spellcheck: false, 'aria-label': 'and', placeholder: 'and', value: cur?.b ?? '' });
  const note = h('p', { class: 'hl-note' });
  const err = errorBox();
  let color = cur?.color || 1;
  const swatches = h('div', { class: 'hl-swatches', role: 'radiogroup', 'aria-label': 'Colour' }, ...COLORS.map(([n, name]) => {
    const r = h('input', { type: 'radio', name: 'hl-color', value: String(n), checked: n === color, 'aria-label': name });
    r.addEventListener('change', () => { color = n; });
    return h('label', { class: 'hl-swatch' }, r, h('i', { style: { background: `var(--hl-${n})` } }), name);
  }));
  const sync = () => {
    const k = rule.value;
    a.style.display = ['gt', 'lt', 'between', 'eq', 'contains'].includes(k) ? '' : 'none';
    b.style.display = k === 'between' ? '' : 'none';
    const cutNote = col.kind === 'text' && k !== 'empty' ? 'Texts over 300 characters are not marked: the sheet only has the start of them.' : '';
    note.textContent = [NOTES[k], cutNote].filter(Boolean).join(' ');
    note.style.display = note.textContent ? '' : 'none';
    err.textContent = '';
  };
  rule.addEventListener('change', sync);
  const ok = h('button', { class: 'btn primary', onClick: () => apply() }, 'Highlight');
  const remove = h('button', { class: 'btn', onClick: async () => { await grid.setHighlight(c, null); m.close(); grid.focus(); } }, 'Remove highlight');
  m.body.append(h('div', { class: 'field' }, h('label', { class: 'flabel', text: 'Highlight cells that' }), rule),
    h('div', { class: 'field hl-sel' }, a, b), note,
    h('div', { class: 'field' }, h('div', { class: 'flabel', text: 'Colour' }), swatches), err,
    h('p', { class: 'hl-note', text: 'This only changes how the sheet looks. The data and the code stay as they are.' }));
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), ...(cur ? [remove] : []), ok);
  async function apply() {
    const k = rule.value, r = { rule: k, color };
    if (['gt', 'lt', 'between', 'eq', 'contains'].includes(k)) {
      if (!a.value.trim()) { err.textContent = 'Type a value to compare with.'; return; }
      r.a = a.value.trim();
      if (k === 'between') { if (!b.value.trim()) { err.textContent = 'Type both ends.'; return; } r.b = b.value.trim(); }
      if (col.kind === 'number' && (!Number.isFinite(Number(r.a)) || (r.b != null && !Number.isFinite(Number(r.b))))) { err.textContent = 'This column holds numbers: type a number.'; return; }
    }
    ok.disabled = true; err.textContent = '';
    const res = await grid.setHighlight(c, r);
    ok.disabled = false;
    if (!res.ok) { await grid.setHighlight(c, cur); err.textContent = res.error; return; }
    m.close(); grid.focus();
  }
  sync(); (a.style.display === 'none' ? rule : a).focus();
}
