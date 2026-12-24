// "Run the same steps on a new file": choose the file, read what is the same and what is not, then run every step on it.
import { h, add, clear, fmtInt } from './util.js';
import { ctx, mutation, call, runOp } from './ctx.js';
import { modal, errorBox, browser, joinPath } from './dialogs.js';
import * as toast from './toast.js';

const opens = () => (ctx.state?.steps || []).filter((s) => s.op === 'open' && s.params?.path);
const base = (p) => String(p).split(/[\\/]/).pop();
const stem = (p) => base(p).replace(/\.[^.]+$/, '');

export function canNewFile() {
  return opens().length ? '' : 'Needs a step that opened a file. A pasted or typed sheet has no file to replace.';
}

const list = (items) => items.map((x) => `“${x}”`).join(', ');

export async function openNewFile({ step, goStep }) {
  const sources = opens();
  if (!sources.length) { toast.info(canNewFile()); return null; }
  let src = step && step.op === 'open' && step.params?.path ? step : sources[0];
  const nSteps = ctx.state.steps.length;
  const m = modal({ title: 'Run the same steps on a new file', width: 640, help: 'new_file' });
  const err = errorBox();
  const cancel = h('button', { class: 'btn', type: 'button', onClick: () => m.close() }, 'Cancel');
  const go = h('button', { class: 'btn primary', type: 'button' }, 'Compare');
  m.foot.append(cancel, go);

  // ---- 1. choose the file
  const chooseView = () => {
    clear(m.body); clear(err); err.textContent = '';
    m.foot.replaceChildren(cancel, go);
    go.textContent = 'Compare'; go.disabled = false;
    const name = h('input', { class: 'path', spellcheck: false, placeholder: 'File name or full path', 'aria-label': 'The new file' });
    const br = browser({ mode: 'open', onFile: (e) => { name.value = e.name; }, onActivate: () => go.click() });
    const pickSrc = sources.length > 1 ? h('div', { class: 'field' }, h('label', { class: 'flabel', text: 'Replace this file' }),
      (() => { const sel = h('select', { 'aria-label': 'The file to replace' }, ...sources.map((s) => h('option', { value: String(s.id), text: base(s.params.path), selected: s.id === src.id })));
        sel.addEventListener('change', () => { src = sources.find((s) => String(s.id) === sel.value); intro.textContent = introText(); }); return sel; })()) : null;
    const introText = () => `Your ${nSteps} step${nSteps === 1 ? '' : 's'} will run on another file in place of ${base(src.params.path)}. Choose the new file. You see what is the same and what is different before anything changes.`;
    const intro = h('p', { class: 'plain', text: introText() });
    add(m.body, [intro, pickSrc, br.el, h('div', { class: 'field' }, h('label', { class: 'flabel', text: 'File' }), name), err]);
    go.onclick = async () => {
      if (br.drives || !name.value.trim()) { err.textContent = 'Pick a file first.'; return; }
      err.textContent = ''; go.disabled = true;
      const path = joinPath(br.cur, name.value.trim());
      try { await compareView(path); } catch (e) { err.textContent = e.message; } finally { go.disabled = false; }
    };
    name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go.click(); } });
    name.focus();
  };

  // columns of a sheet right after the file was read: what "the same" means
  const oldColumns = async (sheet) => {
    const k = ctx.state.steps.findIndex((s) => s.id === src.id);
    const next = ctx.state.steps[k + 1];
    try { const r = await call('columns', { sheet, ...(next ? { before_step: next.id } : {}) }); return (r.columns || []).map((c) => String(c.label)); } catch { return null; }
  };

  // ---- 2. what the new file is like
  async function compareView(path) {
    const r = await call('replace_source_check', { id: src.id, path });
    const known = {};
    for (const s of r.sheets) if (!s.missing_sheet) known[s.sheet] = await oldColumns(s.sheet);
    clear(m.body); clear(err);
    const ticks = new Map(); // new name -> checkbox: a column that is probably an old one renamed
    const body = [h('p', { class: 'plain nf-head', text: r.text || 'The new file looks like the old one.' })];
    for (const s of r.sheets) {
      const box = h('section', { class: 'nf-sheet', 'aria-label': 'Sheet ' + s.sheet });
      if (s.missing_sheet) {
        box.append(h('h3', { text: s.sheet }), h('p', { class: 'nf-line warn', text: `The new file has no sheet called “${s.sheet}”, so steps that use it cannot run.` }));
        body.push(box); continue;
      }
      const same = known[s.sheet] ? known[s.sheet].filter((n) => !(s.missing || []).includes(n) && !(s.renamed || []).some((x) => x.old === n)).length : null;
      const change = s.rows_after - s.rows_before;
      box.append(h('h3', {}, s.sheet, h('span', { class: 'nf-rows', text: `${fmtInt(s.rows_before)} rows before, ${fmtInt(s.rows_after)} in the new file` + (change ? ` (${change > 0 ? '+' : '−'}${fmtInt(Math.abs(change))})` : '') })));
      const line = (cls, text) => box.append(h('p', { class: 'nf-line ' + cls, text }));
      if (same != null) line('ok', same === 0 ? 'No column is the same in both.' : `${fmtInt(same)} column${same === 1 ? ' is' : 's are'} the same in both.`);
      if (s.missing?.length) line('warn', `Missing from the new file: ${list(s.missing)}. A step that uses ${s.missing.length === 1 ? 'it' : 'them'} will stop.`);
      if (s.new?.length) line('', `New in the new file: ${list(s.new)}. No step uses ${s.new.length === 1 ? 'it' : 'them'}; ${s.new.length === 1 ? 'it' : 'they'} will be in the sheet.`);
      for (const x of s.renamed || []) {
        const cb = h('input', { type: 'checkbox', checked: true, 'aria-label': `Treat “${x.new}” as “${x.old}”` });
        ticks.set(x.new, { cb, old: x.old });
        box.append(h('label', { class: 'nf-line nf-rename' }, cb, h('span', { text: `Probably renamed: “${x.old}” is now “${x.new}”. Tick to use it as “${x.old}”.` })));
      }
      for (const k of s.kind_changed || []) line('warn', `“${k.name}” was ${k.was} and is now ${k.now}.`);
      for (const v of s.values || []) {
        const used = v.used || [], others = (v.vanished || []).filter((x) => !used.includes(x));
        if (used.length) line('warn', `In “${v.name}” these values are gone, and a step mentions them: ${list(used)}.`);
        if (others.length) line('', `In “${v.name}” these values are gone: ${list(others)}${(v.n_vanished ?? 0) > (v.vanished || []).length ? ' and more' : ''}.`);
        if (v.appeared?.length) line('', `In “${v.name}” these values are new: ${list(v.appeared)}.`);
      }
      body.push(box);
    }
    // A sheet that is named after the old file (nov from nov.csv) keeps that name for the data of the new one (dec.csv): a rename is offered.
    // Charts, formulas and code written by hand may name the sheet, so then it starts unticked.
    const oldName = stem(src.params.path), newName = stem(path);
    const taken = new Set(ctx.state.sheets.map((x) => x.name));
    const namedAfter = r.sheets.some((x) => !x.missing_sheet && x.sheet === oldName);
    let nameBox = null;
    if (namedAfter && newName && newName !== oldName && !taken.has(newName)) {
      const risky = (ctx.state.charts || []).length > 0 || ctx.state.steps.some((st) => !st.op || st.params?.formula);
      nameBox = h('input', { type: 'checkbox', checked: !risky, 'aria-label': `Name the sheet ${newName}` });
      body.push(h('label', { class: 'check nf-line nf-name' }, nameBox, h('span', { text: `Name the sheet “${newName}”. It is named “${oldName}” after the old file.` + (risky ? ' Charts and formulas follow a new name; code you wrote by hand may not, so this is not ticked.' : '') })));
    }
    body.push(h('p', { class: 'plain small', text: 'Medians, averages and other figures that your steps work out are worked out again from the new data. If a step does not work, nothing is changed, and you are told which one. One Undo goes back.' }), err);
    add(m.body, body);
    const back = h('button', { class: 'btn', type: 'button', onClick: () => chooseView() }, 'Choose another file');
    const run = h('button', { class: 'btn primary', type: 'button', text: `Run ${nSteps} step${nSteps === 1 ? '' : 's'} on ${base(path)}` });
    m.foot.replaceChildren(cancel, back, run);
    run.focus();
    run.onclick = async () => {
      const rename = {};
      for (const [nn, t] of ticks) if (t.cb.checked) rename[nn] = t.old;
      run.disabled = true; err.textContent = ''; clear(err);
      // the new name of the sheet goes with the run: one action, one Undo
      const st = await mutation('replace_source', { id: src.id, path, ...(Object.keys(rename).length ? { rename } : {}), ...(nameBox?.checked ? { sheet_name: newName } : {}) }, { onError: (e) => showFailure(e) });
      run.disabled = false;
      if (st) { m.close(); ctx.grid?.focus(); }
    };
  }

  // the step that did not work: named, with a button to go to it
  function showFailure(e) {
    clear(err);
    err.append(h('span', { text: e.message + ' ' }));
    const n = /^Step (\d+)/.exec(e.message);
    const target = n ? ctx.state.steps[Number(n[1]) - 1] : null;
    if (target && goStep) err.append(h('button', { class: 'btn small', type: 'button', onClick: () => { m.close(); goStep(target.id); } }, `Go to step ${n[1]}`));
  }

  chooseView();
  return m;
}
