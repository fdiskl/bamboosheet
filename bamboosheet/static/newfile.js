// "Run the same steps on a new file": choose the file, read what is the same and what is not, then run every step on it.
import { h, add, clear, fmtInt } from './util.js';
import { ctx, mutation, call, runOp } from './ctx.js';
import { modal, errorBox, browser, joinPath, NO_FOLDER } from './dialogs.js';
import * as toast from './toast.js';

const opens = () => (ctx.state?.steps || []).filter((s) => s.op === 'open' && s.params?.path);
const base = (p) => String(p).split(/[\\/]/).pop();
const stem = (p) => base(p).replace(/\.[^.]+$/, '');

export function canNewFile() {
  return opens().length ? '' : 'Needs a step that opened a file. A pasted or typed sheet has no file to replace.';
}

const SHOWN = 6; // missing columns shown at first; the rest after "Show all"
const fitsKind = (was, now) => was === now || ((was === 'text' || was === 'category') && (now === 'text' || now === 'category'));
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
      if (!name.value.trim()) { err.textContent = 'Pick a file first.'; return; }
      err.textContent = ''; go.disabled = true;
      const listed = await br.folderFor(name.value.trim());
      if (!m.el.isConnected) return; // closed while the folder was still being listed
      const stop = br.drives || !name.value.trim() ? 'Pick a file first.' : !listed ? NO_FOLDER : '';
      if (stop) { err.textContent = stop; go.disabled = false; return; }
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
    const fixes = []; // one per missing column: which column of the new file stands in for it
    const body = [h('p', { class: 'plain nf-head', text: r.text || 'The new file looks like the old one.' })];
    const live = []; // functions that repaint what depends on the choices
    for (const s of r.sheets) {
      const box = h('section', { class: 'nf-sheet', 'aria-label': 'Sheet ' + s.sheet });
      if (s.missing_sheet) {
        box.append(h('h3', { text: s.sheet }), h('p', { class: 'nf-line warn', text: `The new file has no sheet called “${s.sheet}”, so steps that use it cannot run.` }));
        body.push(box); continue;
      }
      const gone = s.gone || [], came = s.came || [];
      const same = known[s.sheet] ? known[s.sheet].filter((n) => !gone.some((x) => x.name === n)).length : null;
      const change = s.rows_after - s.rows_before;
      box.append(h('h3', {}, s.sheet, h('span', { class: 'nf-rows', text: `${fmtInt(s.rows_before)} rows before, ${fmtInt(s.rows_after)} in the new file` + (change ? ` (${change > 0 ? '+' : '−'}${fmtInt(Math.abs(change))})` : '') })));
      const line = (cls, text) => box.append(h('p', { class: 'nf-line ' + cls, text }));
      if (same != null) line('ok', same === 0 ? 'No column is the same in both.' : `${fmtInt(same)} column${same === 1 ? ' is' : 's are'} the same in both.`);
      if (gone.length) {
        // the ones a step uses first, then the guessed ones
        const order = [...gone].sort((p, q) => (q.used_in.length > 0) - (p.used_in.length > 0) || (!!q.guess - !!p.guess));
        const mine = [];
        const list_ = h('div', { class: 'nf-fixes' });
        order.forEach((g, k) => {
          const sel = h('select', { 'aria-label': `Use instead of “${g.name}”` });
          sel.append(h('option', { value: '', text: 'Nothing' }));
          for (const c of [...came.filter((c) => fitsKind(g.kind, c.kind)), ...came.filter((c) => !fitsKind(g.kind, c.kind))]) {
            sel.append(h('option', { value: c.name, text: c.name, 'data-kind': c.kind }));
          }
          sel.value = g.guess || '';
          const tag = h('span', { class: 'nf-guess', text: 'Guess', title: 'BambooSheet guessed this one. Change it if it is wrong.' });
          const note = h('span', { class: 'nf-note' });
          const row = h('div', { class: 'nf-fix', hidden: k >= SHOWN }, h('span', { class: 'nf-q', text: `“${g.name}” is missing. Use instead:` }), sel, tag, note);
          const fix = { sheet: s.sheet, old: g.name, kind: g.kind, used_in: g.used_in, sel, row, guess: g.guess };
          mine.push(fix); fixes.push(fix); list_.append(row);
          sel.addEventListener('change', () => repaint());
        });
        box.append(list_);
        if (order.length > SHOWN) {
          const more = h('button', { class: 'btn small nf-more', type: 'button', text: `Show all ${order.length}` });
          more.onclick = () => { for (const f of mine) f.row.hidden = false; more.remove(); };
          box.append(more);
        }
        const warn = h('p', { class: 'nf-line', role: 'status' });
        box.append(warn);
        live.push(() => {
          const taken = new Map(mine.filter((f) => f.sel.value).map((f) => [f.sel.value, f.old]));
          for (const f of mine) {
            for (const o of f.sel.options) {
              const by = o.value && taken.get(o.value) !== undefined && taken.get(o.value) !== f.old ? taken.get(o.value) : null;
              o.disabled = !!by;
              o.textContent = by ? `${o.value} (used for “${by}”)` : (o.value || 'Nothing');
            }
            f.sel.value = f.sel.value; // repaint the search button
            f.row.querySelector('.nf-guess').hidden = !(f.guess && f.sel.value === f.guess);
            const c = came.find((x) => x.name === f.sel.value);
            f.row.querySelector('.nf-note').textContent = c && !fitsKind(f.kind, c.kind) ? `It is ${c.kind}; “${f.old}” was ${f.kind}.` : '';
          }
          const left = mine.filter((f) => !f.sel.value);
          const need = left.filter((f) => f.used_in.length), idle = left.filter((f) => !f.used_in.length);
          const stepName = (n) => { const st = ctx.state.steps[n - 1]; return `Step ${n}` + (st?.label ? ` (${st.label})` : ''); };
          if (need.length) {
            warn.className = 'nf-line warn';
            if (need.length === 1) warn.textContent = `${stepName(need[0].used_in[0])} uses “${need[0].old}”, which is missing, so ${need[0].used_in.length > 1 ? 'those steps' : 'it'} will stop. Choose a column above.`;
            else warn.textContent = `Steps use ${need.length} missing columns (${need.slice(0, 3).map((f) => `“${f.old}” in step ${f.used_in[0]}`).join(', ')}${need.length > 3 ? ' and more' : ''}), so they will stop. Choose a column for each above.`;
          } else if (idle.length) {
            warn.className = 'nf-line';
            warn.textContent = `No step uses ${idle.length > 3 ? `${idle.length} of the missing columns` : list(idle.map((f) => f.old))}, so ${idle.length === 1 ? 'it' : 'they'} can stay missing.`;
          } else { warn.className = 'nf-line'; warn.textContent = ''; }
          warn.hidden = !warn.textContent;
          newLine.textContent = '';
          const free = came.filter((c) => !taken.has(c.name));
          newLine.hidden = !free.length;
          if (free.length) newLine.textContent = `New in the new file: ${list(free.map((c) => c.name).slice(0, 8))}${free.length > 8 ? ` and ${free.length - 8} more` : ''}. No step uses ${free.length === 1 ? 'it' : 'them'}; ${free.length === 1 ? 'it' : 'they'} will be in the sheet.`;
        });
      }
      const newLine = h('p', { class: 'nf-line' });
      if (!gone.length && s.new?.length) newLine.textContent = `New in the new file: ${list(s.new)}. No step uses ${s.new.length === 1 ? 'it' : 'them'}; ${s.new.length === 1 ? 'it' : 'they'} will be in the sheet.`;
      else newLine.hidden = !gone.length;
      box.append(newLine);
      for (const k of s.kind_changed || []) line('warn', `“${k.name}” was ${k.was} and is now ${k.now}.`);
      for (const v of s.values || []) {
        const used = v.used || [], others = (v.vanished || []).filter((x) => !used.includes(x));
        if (used.length) line('warn', `In “${v.name}” these values are gone, and a step mentions them: ${list(used)}.`);
        if (others.length) line('', `In “${v.name}” these values are gone: ${list(others)}${(v.n_vanished ?? 0) > (v.vanished || []).length ? ' and more' : ''}.`);
        if (v.appeared?.length) line('', `In “${v.name}” these values are new: ${list(v.appeared)}.`);
      }
      body.push(box);
    }
    const repaint = () => live.forEach((f) => f());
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
    repaint();
    run.focus();
    run.onclick = async () => {
      const rename = {}; // for each sheet its own: a name can stand for one column here and for another there
      for (const f of fixes) if (f.sel.value) (rename[f.sheet] ||= {})[f.sel.value] = f.old;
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
