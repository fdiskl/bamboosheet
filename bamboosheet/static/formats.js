// How the numbers of a column are shown (number, percent, currency, scientific): for the eye only, the data and the code stay as they are.
// The engine keeps the choice (`set_format`) and sends it back as `format` of each column; the grid writes the cells with `formatValue`.
import { h } from './util.js';
import { formatValue } from './numfmt.js';
import { mutate } from './api.js';
import { ctx, refresh } from './ctx.js';
import { modal, errorBox } from './dialogs.js';
import * as toast from './toast.js';

export const KINDS = [[null, 'Plain, as it is'], ['number', 'Number'], ['percent', 'Percent'], ['currency', 'Currency'], ['scientific', 'Scientific']];
// As in Excel: Ctrl+Shift+1 number with two decimals, +4 currency, +5 percent, +6 scientific.
export const QUICK = {
  Digit1: { kind: 'number', decimals: 2, thousands: true },
  Digit4: { kind: 'currency', decimals: 2, thousands: true, symbol: '$' },
  Digit5: { kind: 'percent', decimals: 0 },
  Digit6: { kind: 'scientific', decimals: 2 },
};

export { formatValue };

export const numberCols = (cols) => cols.filter((c) => ctx.state && sheetCols()[c]?.kind === 'number');
const sheetCols = () => (ctx.state?.sheets.find((s) => s.name === ctx.sheetName)?.columns) || [];

export async function setNumberFormat(cols, format, onError) {
  const sheet = ctx.sheetName;
  const use = numberCols(cols);
  if (!use.length) { toast.info('A number format works on number columns. Select one first.'); return false; }
  try {
    await mutate('set_format', { sheet, cols: use, format });
    await refresh();
    return true;
  } catch (e) {
    if (onError) onError(e); else toast.error(e.message);
    return false;
  }
}

// The window: kind, decimals, thousands, symbol, with the first values written as they will be shown.
export function openFormatDialog(cols, grid) {
  const use = numberCols(cols);
  if (!use.length) { toast.info('A number format works on number columns. Select one first.'); return; }
  const first = sheetCols()[use[0]];
  const was = first?.format || null;
  const st = { kind: was?.kind ?? 'number', decimals: was?.decimals ?? null, thousands: was ? !!was.thousands : false, symbol: was?.symbol ?? '$' };
  const m = modal({ title: 'Number format', sub: use.length === 1 ? first.label : `${use.length} columns`, width: 440, help: 'number_format' });
  const err = errorBox();
  const kindSel = h('select', { 'aria-label': 'Show numbers as' }, ...KINDS.map(([k, t]) => h('option', { value: k ?? '', text: t })));
  kindSel.value = was ? was.kind : 'number';
  const dec = h('input', { type: 'number', min: 0, max: 15, 'aria-label': 'Decimals', placeholder: 'Automatic', value: st.decimals ?? '' });
  const thousands = h('input', { type: 'checkbox', checked: st.thousands, 'aria-label': 'Thousands separator' });
  const symbol = h('input', { type: 'text', 'aria-label': 'Currency symbol', value: st.symbol, spellcheck: false, style: { width: '5em' } });
  const sample = h('div', { class: 'fmt-sample', role: 'note', 'aria-live': 'polite' });
  const field = (label, el) => h('div', { class: 'field' }, h('label', { class: 'flabel', text: label }), el);
  const rows = [];
  if (grid) for (let r = 0; r < Math.min(grid.rows, 60) && rows.length < 5; r++) { const v = grid.getCell(r, use[0]); if (typeof v === 'number') rows.push(v); }
  const read = () => {
    const kind = kindSel.value || null;
    if (!kind) return null;
    const n = parseInt(dec.value, 10);
    const f = { kind };
    if (Number.isFinite(n)) f.decimals = Math.min(15, Math.max(0, n));
    if (kind !== 'scientific') f.thousands = thousands.checked;
    if (kind === 'currency') f.symbol = symbol.value;
    return f;
  };
  const paint = () => {
    const f = read();
    const kind = kindSel.value;
    thousands.closest('.field').hidden = !kind || kind === 'scientific';
    symbol.closest('.field').hidden = kind !== 'currency';
    dec.closest('.field').hidden = !kind;
    sample.replaceChildren(...rows.map((v) => h('div', { class: 'fmt-row' }, h('span', { class: 'fmt-old', text: String(v) }), h('span', { class: 'fmt-new', text: (f && formatValue(v, f)) ?? String(v) }))));
    if (!rows.length) sample.textContent = '';
  };
  kindSel.addEventListener('change', () => {
    // a sensible start for the kind, so that choosing "Percent" does not need three more clicks
    if (kindSel.value === 'currency') thousands.checked = true;
    paint();
  });
  for (const el of [dec, thousands, symbol]) { el.addEventListener('input', paint); el.addEventListener('change', paint); }
  m.body.append(h('p', { class: 'plain small', text: 'Only how the numbers look changes. The data, the code and the exports keep every digit.' }),
    field('Show numbers as', kindSel), field('Decimals', dec), h('div', { class: 'field' }, h('label', { class: 'check' }, thousands, h('span', { text: 'Thousands separator' }))), field('Symbol', symbol),
    rows.length ? h('div', { class: 'field' }, h('div', { class: 'flabel', text: 'The first values' }), sample) : sample, err);
  const ok = h('button', { class: 'btn primary', onClick: async () => {
    ok.disabled = true;
    const done = await setNumberFormat(use, read(), (e) => { err.textContent = e.message; });
    ok.disabled = false;
    if (done) { m.close(); grid?.focus(); }
  } }, 'Apply');
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), ok);
  paint();
  kindSel.focus();
}
