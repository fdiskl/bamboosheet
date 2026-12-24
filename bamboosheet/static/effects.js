// What a step did, in one quiet line: "340 → 328 rows, 12 removed; blanks 40 → 0; new column total".
// It stands out only when something may be wrong. The numbers come from `effect` of the answer; the page adds a look at the column types.
const fmt = (n) => Number(n).toLocaleString('en-US');
const list = (names) => (names.length <= 3 ? names.join(', ') : `${names.slice(0, 3).join(', ')} and ${names.length - 3} more`);

// Ops whose work can turn values into blanks without saying so.
const MAY_BLANK = new Set(['change_type', 'replace', 'text', 'set_column', 'merge_values', 'transform', 'by_example', 'fill']);

export function effectText(e) {
  if (!e) return '';
  const bits = [];
  const { rows_before: a, rows_after: b } = e;
  if (e.new_sheet) { // a result in its own sheet: its rows and columns, not a comparison with the source
    const n = (e.columns_added || []).length;
    return `new sheet ${e.sheet}: ${fmt(b)} rows` + (n ? `, ${n} column${n > 1 ? 's' : ''}` : '');
  }
  if (a === b) bits.push(`${fmt(b)} rows`);
  else bits.push(`${fmt(a)} → ${fmt(b)} rows` + (b < a ? `, ${fmt(a - b)} removed` : `, ${fmt(b - a)} added`));
  if (e.blanks_before != null && e.blanks_after != null && e.blanks_before !== e.blanks_after) bits.push(`blanks ${fmt(e.blanks_before)} → ${fmt(e.blanks_after)}`);
  if (e.columns_added?.length) bits.push(`new column${e.columns_added.length > 1 ? 's' : ''} ${list(e.columns_added)}`);
  if (e.columns_removed?.length) bits.push(`removed column${e.columns_removed.length > 1 ? 's' : ''} ${list(e.columns_removed)}`);
  return bits.join('; ');
}

// What may be wrong, in plain words; empty when nothing.
export function effectWarnings(e, op, was, now) {
  if (!e) return [];
  const out = [];
  if (e.rows_before > 0 && e.rows_after === 0) out.push('No rows are left.');
  if (op === 'join' && e.rows_after > e.rows_before) out.push(`The result has more rows than before (${fmt(e.rows_before)} → ${fmt(e.rows_after)}): some keys occur more than once in the other sheet.`);
  if (e.blanks_before != null && e.blanks_after > e.blanks_before && !(e.columns_added || []).length && e.rows_after <= e.rows_before && MAY_BLANK.has(op)) {
    out.push(`${fmt(e.blanks_after - e.blanks_before)} cells are blank that were not.`);
  }
  if (was && now) for (const [label, kind] of now) if (['text', 'category'].includes(kind) && ['number', 'date'].includes(was.get(label))) out.push(`“${label}” is text now; it was ${was.get(label)}s.`);
  return out;
}

// The kinds of a sheet's columns by name, for the comparison before and after.
export const kindsOf = (sheet) => (sheet ? new Map(sheet.columns.map((c) => [String(c.label), c.kind])) : null);

export const stepOf = (oldIds, st) => (st.steps || []).find((s) => !oldIds.has(s.id)) || (st.steps || []).at(-1) || null;
