// Save as an Excel workbook: the tables, the charts and a page with the steps. What cannot be carried over is said before saving.
import { h, add, clear, debounce, fmtInt } from './util.js';
import { ctx, applyState } from './ctx.js';
import { call, mutate, ApiError } from './api.js';
import { modal, errorBox, browser, joinPath, fmtBytes, NO_FOLDER } from './dialogs.js';
import * as toast from './toast.js';
import { moreOptions, revealSetting } from './more.js';

export function openExcelDialog({ reveal } = {}) {
  const st = ctx.state;
  if (!st?.sheets.length) { toast.info('Open a file first.'); return null; }
  const m = modal({ title: 'Excel workbook', sub: 'tables, charts, steps', width: 640, help: 'excel_export' });
  const err = errorBox();
  let later = null;
  const recheck = () => later?.();
  const name = h('input', { class: 'path', spellcheck: false, 'aria-label': 'File name', value: (ctx.sheetName || 'data') + '.xlsx' });
  let overwrite = false;
  const ok = h('button', { class: 'btn primary', type: 'button', onClick: () => save() }, 'Save');
  const br = browser({ mode: 'save', onFile: (e) => { name.value = e.name; reset(); }, onDrives: (d) => { if (d) ok.disabled = true; else recheck(); } });
  const reset = () => { overwrite = false; ok.textContent = 'Save'; err.textContent = ''; recheck(); };
  name.addEventListener('input', reset);

  const sheetBoxes = st.sheets.map((s) => ({ s, cb: h('input', { type: 'checkbox', checked: true, 'aria-label': 'Sheet ' + s.name }) }));
  sheetBoxes.forEach(({ cb }) => cb.addEventListener('change', recheck));
  const sheetList = h('div', { class: 'check-list short fit', role: 'group', 'aria-label': 'Sheets to save' },
    ...sheetBoxes.map(({ s, cb }) => h('label', { class: 'check' }, cb, h('span', { text: `${s.name}  ·  ${fmtInt(s.rows)} rows, ${fmtInt(s.columns.length)} columns` }))));

  const hasCharts = (st.charts || []).length > 0;
  const chartSel = h('select', { 'aria-label': 'Charts' },
    h('option', { value: 'excel', text: 'Excel charts, and a picture where Excel cannot draw it' }), h('option', { value: 'pictures', text: 'Pictures of the charts' }), h('option', { value: 'none', text: 'Leave the charts out' }));
  chartSel.addEventListener('change', recheck);
  const steps = h('input', { type: 'checkbox', checked: true, 'aria-label': 'A page with the steps' });
  steps.addEventListener('change', recheck);
  const summary = h('input', { type: 'checkbox', 'aria-label': 'A summary page' });
  const split = h('input', { type: 'checkbox', 'aria-label': 'Split sheets that are too long' });
  summary.addEventListener('change', recheck); split.addEventListener('change', recheck);
  const more = moreOptions({ id: 'dialog.excel', children: [
    h('label', { class: 'check', 'data-setting': 'summary' }, summary, h('span', { text: 'A summary page at the front: the sheets and what is in them' })),
    h('label', { class: 'check', 'data-setting': 'split' }, split, h('span', { text: 'Split a sheet that is too long for Excel into several sheets (otherwise it is refused)' }))] });
  const moreNote = () => more.setCount([summary.checked, split.checked].filter(Boolean).length);

  const field = (label, el) => h('div', { class: 'field' }, h('label', { class: 'flabel', text: label }), el);
  const report = h('div', { class: 'xl-report', 'aria-live': 'polite' });
  add(m.body, [br.el, field('File name', name), field('Sheets', sheetList),
    hasCharts ? field('Charts', chartSel) : null,
    h('label', { class: 'check' }, steps, h('span', { text: 'A page with the steps, as code and in words' })), more.el, report, err]);
  m.foot.append(h('button', { class: 'btn', type: 'button', onClick: () => m.close() }, 'Cancel'), ok);

  const body = () => {
    const picked = sheetBoxes.filter((x) => x.cb.checked).map((x) => x.s.name);
    const path = br.cur ? joinPath(br.cur, name.value.trim() || 'data.xlsx') : name.value.trim();
    return { path, overwrite, sheets: picked, charts: hasCharts ? chartSel.value : 'none', steps: steps.checked, summary: summary.checked, split: split.checked };
  };

  let seq = 0;
  const check = async () => {
    moreNote();
    const my = ++seq;
    const b = body();
    if (!b.sheets.length) { ok.disabled = true; clear(report); report.append(h('p', { class: 'nf-line warn', text: 'Tick at least one sheet.' })); return; }
    if (!br.cur || br.drives) { ok.disabled = true; return; }
    report.classList.add('loading');
    try {
      const r = await call('export_xlsx_check', b);
      if (my !== seq) return;
      paint(r);
    } catch (e) { if (my === seq) { clear(report); ok.disabled = true; report.append(h('p', { class: 'nf-line warn', text: e.message })); } }
    finally { if (my === seq) report.classList.remove('loading'); }
  };
  later = debounce(check, 350);

  function paint(r) {
    clear(report); report.classList.remove('loading');
    const problems = r.problems || [];
    ok.disabled = problems.length > 0;
    for (const p of problems) report.append(h('p', { class: 'nf-line warn', text: p }));
    if (r.exists && !overwrite && !problems.length) report.append(h('p', { class: 'nf-line', text: 'A file with this name exists. Saving will ask before it replaces it.' }));
    if ((r.charts || []).length) {
      const ul = h('ul', { class: 'xl-charts', 'aria-label': 'Charts in the file' });
      for (const c of r.charts) ul.append(h('li', {}, h('b', { text: c.title || 'Chart' }), c.as === 'excel' ? ': an Excel chart' : `: a picture${c.why ? ', because ' + c.why.replace(/^because\s+/i, '').replace(/^[A-Z]/, (x) => x.toLowerCase()) : ''}`));
      report.append(h('div', { class: 'xl-sec', text: 'Charts' }), ul);
    }
    if ((r.notes || []).length) {
      const ul = h('ul', { class: 'xl-notes', 'aria-label': 'Before you save' });
      for (const n of r.notes) ul.append(h('li', { text: n }));
      report.append(h('div', { class: 'xl-sec', text: 'Before you save' }), ul);
    } else if (!problems.length) report.append(h('p', { class: 'nf-line ok', text: 'Everything can be carried over.' }));
  }

  let busy = false;
  async function save() {
    if (busy) return;
    err.textContent = ''; busy = true; ok.disabled = true;
    try {
      const listed = await br.folderFor(name.value.trim());
      if (!m.el.isConnected) return; // closed while the folder was still being listed
      if (br.drives) return;
      if (!listed) { err.textContent = NO_FOLDER; return; }
      const r = await mutate('export_xlsx', body());
      if (r?.state) applyState(r.state, true);
      m.close();
      toast.info(`Saved ${r.path} (${fmtBytes(r.bytes)}).`, 7000);
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      if (e.status === 409 || e.exists) { overwrite = true; ok.textContent = 'Replace'; err.textContent = 'A file with this name already exists. Press Replace to overwrite it.'; }
      else err.textContent = e.message;
    } finally { busy = false; ok.disabled = br.drives; }
  }
  name.focus(); name.select();
  if (reveal) revealSetting(more, m.el, reveal, { summary: 'A summary page', split: 'Split sheets that are too long' }[reveal] || reveal);
  const initTimer = setTimeout(check, 400);
  m.cleanup.push(() => { seq++; later.cancel(); clearTimeout(initTimer); });
  return m;
}
