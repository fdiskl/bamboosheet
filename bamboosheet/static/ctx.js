// Shared application state and the one place where document-changing calls go through.
import { mutate, upload, call, ApiError } from './api.js';
import * as toast from './toast.js';
import { effectText, effectWarnings, kindsOf, stepOf } from './effects.js';

export const ctx = { state: null, sheetName: null, functions: [], grid: null, selection: null, effects: new Map() };

const listeners = {};
export function on(evt, fn) { (listeners[evt] ||= []).push(fn); }
export function emit(evt, data) { for (const fn of listeners[evt] || []) fn(data); }

export const sheetInfo = () => ctx.state?.sheets.find((s) => s.name === ctx.sheetName) || null;

export function applyState(st, fromMutation) {
  if (!fromMutation && ctx.state?.rev != null && st?.rev != null && st.rev < ctx.state.rev) return;
  const prevSheet = ctx.sheetName;
  ctx.state = st;
  const names = st.sheets.map((s) => s.name);
  if (fromMutation && st.select && names.includes(st.select)) ctx.sheetName = st.select;
  else if (!names.includes(ctx.sheetName)) { if (ctx.sheetName) ctx.lostSheet = ctx.sheetName; ctx.sheetName = names[0] ?? null; }
  else if (ctx.lostSheet && names.includes(ctx.lostSheet) && fromMutation) { ctx.sheetName = ctx.lostSheet; ctx.lostSheet = null; }
  emit('state', { state: st, sheetChanged: prevSheet !== ctx.sheetName, fromMutation });
}

export function setSheet(name) {
  if (name === ctx.sheetName) return;
  ctx.grid?.commitEdit(null); // an open cell editor belongs to the sheet it was typed in: kept, while sheetName still names that sheet
  ctx.sheetName = name; ctx.lostSheet = null;
  emit('state', { state: ctx.state, sheetChanged: true, fromMutation: false });
}

// Run any mutating call. Resolves with the new State, or null after showing the error.
export async function mutation(name, body, opts = {}) {
  // What the sheet looked like before an op, so that the selection can follow what the op did.
  const was = name === 'op' ? (ctx.state?.sheets.find((x) => x.name === (body.sheet ?? ctx.sheetName)) || null) : null;
  const before = name === 'op' ? { sheet: was?.name ?? null, labels: was ? was.columns.map((c) => c.label) : null } : null;
  const oldSteps = name === 'undo' || name === 'redo' ? (ctx.state?.steps || []).map((x) => ({ id: x.id, label: x.label, code: x.code })) : null;
  const oldCursor = ctx.state?.cursor;
  const oldIds = new Set((ctx.state?.steps || []).map((x) => x.id));
  const wasKinds = name === 'op' || name === 'freeze_columns' || name === 'keep_formula_values' ? kindsOf(ctx.state?.sheets.find((x) => x.name === (body.sheet ?? ctx.sheetName))) : null;
  try {
    const st = await mutate(name, body);
    ctx.lastMutation = name;
    if (st && st.sheets) {
      if (st.effect) noteEffect(name === 'op' ? body.op : name, st, oldIds, wasKinds); // before the state, so that the step list can show it
      applyState(st, true); toast.clearError();
      if (st.notice) {
        const acts = name === 'undo' || name === 'redo' ? [] : [{ label: 'Undo', run: () => mutation('undo', {}) }];
        // formula columns that were worked out again: the old values can be kept
        // "3,50" typed in a number column: the engine offers the same edit with a point. One click = undo, then that edit: one step is left.
        if (st.offer?.kind === 'decimal_comma' && name === 'op') {
          const o = st.offer;
          acts.unshift({ label: o.label, run: async () => { if (o.undo_first && !(await mutation('undo', {}))) return; await mutation('op', { op: o.op, sheet: o.sheet, params: o.params }); } });
        }
        if (st.recalculated?.length) acts.unshift({ label: 'Keep the old values', run: () => mutation('keep_formula_values', {}) });
        toast.info(st.notice, st.recalculated?.length ? 14000 : 10000, acts);
      }
      if (before) ctx.afterOp?.(body, before, st);
      if (oldSteps && !st.notice) toast.info(undoText(name, oldSteps, oldCursor, st));
    }
    return st;
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    if (e.message === 'Stopped.') { toast.info('Stopped. Nothing was changed.'); return null; }
    if (opts.onError) opts.onError(e); else toast.error(e.message);
    return null;
  }
}

// onImport: gets the answer when the file needs a look at its settings first or is too large.
export async function uploadFile(file, onImport) {
  try {
    const st = await upload(file, !!onImport);
    if (st && st.sheets) { applyState(st, true); toast.clearError(); }
    return st;
  } catch (e) {
    if (!(e instanceof ApiError)) throw e;
    if (onImport && (e.body?.import || e.body?.large)) onImport(e); else toast.error(e.message);
    return null;
  }
}

export function runOp(op, params, opts = {}) {
  return mutation('op', { op, sheet: opts.sheet !== undefined ? opts.sheet : ctx.sheetName, params }, opts);
}

export async function refresh() { applyState(await call('state'), false); }
export { call };

// "Undid: Sort by price (step 5)": which step the undone action touched, found by comparing the steps before and after.
function undoText(name, old, oldCursor, st) {
  const verb = name === 'undo' ? 'Undid' : 'Redid';
  const now = st.steps || [];
  const had = new Map(old.map((x, i) => [x.id, [x, i]]));
  const has = new Map(now.map((x, i) => [x.id, [x, i]]));
  const short = (l) => String(l || 'a step').replace(/^Code: /, '').slice(0, 48);
  const gone = old.map((x, i) => [x, i]).find(([x]) => !has.has(x.id));
  const added = now.map((x, i) => [x, i]).find(([x]) => !had.has(x.id));
  const [step, i] = (name === 'undo' ? gone || added : added || gone) || [null, -1];
  if (step) return `${verb}: ${short(step.label)} (step ${i + 1})`;
  const edited = now.map((x, i) => [x, i]).find(([x, i]) => had.get(x.id) && (had.get(x.id)[0].code !== x.code || had.get(x.id)[0].label !== x.label));
  if (edited) return `${verb}: a change to ${short(edited[0].label)} (step ${edited[1] + 1})`;
  if (st.cursor != null && st.cursor !== oldCursor) return `${verb}: moving the marker (now after step ${st.cursor})`;
  return `${verb} the last change.`;
}

// The quiet line about a step: kept for the step list, and shown for a moment at the bottom.
function noteEffect(op, st, oldIds, wasKinds) {
  const e = st.effect;
  const sheet = st.sheets.find((x) => x.name === e.sheet);
  const warn = effectWarnings(e, op, wasKinds, kindsOf(sheet));
  const text = effectText(e);
  const step = stepOf(oldIds, st);
  const rec = { text, warn };
  if (step) { ctx.effects.set(step.id, rec); emit('effect', step.id); }
  ctx.lastEffect = rec;
  toast.effect(warn.length ? `${text}. ${warn.join(' ')}` : text, warn.length > 0);
}
