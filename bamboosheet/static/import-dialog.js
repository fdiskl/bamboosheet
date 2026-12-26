// The import window: the raw lines of a file, a few plain settings, and the table they give, live.
// The engine does the reading (import_preview); everything shown here is set with textContent only.
import { h, clear, debounce, fmtInt, icon } from './util.js';
import { ctx, mutation, call } from './ctx.js';
import { modal, errorBox, largeDialog } from './dialogs.js';
import { showMenu } from './menus.js';
import { codeBlock } from './notebook.js';
import { moreOptions } from './more.js';

const SEPS = [[',', 'Comma'], [';', 'Semicolon'], ['\t', 'Tab'], ['\\s+', 'Spaces'], ['|', 'Bar |'], [null, 'Other']];
const ENCODINGS = ['utf-8', 'utf-8-sig', 'latin-1', 'cp1252', 'utf-16', 'cp1257', 'cp1251', 'iso-8859-2'];
const KINDS = [['text', 'Text'], ['number', 'Number'], ['date', 'Date'], ['boolean', 'Yes / no']];
const SHOWN = 200;
const FOLD = 8;   // more columns than this: the ticks and types are folded away until asked for

// opts: { path, replace, reason, step } -- with `step` the window changes how an existing load step reads its file.
export function openImportDialog(opts) {
  const step = opts.step || null;
  const path = opts.path || step?.params?.path;
  const base = (path || '').split(/[\\/]/).pop();
  const m = modal({ title: step ? 'Change how the file is read' : 'Open ' + base, sub: step ? base : undefined, width: 1120, className: 'wide import' });
  let ov = { ...(step?.params?.options || {}) };   // what the person chose; the rest is detected
  let res = null, seq = 0, ready = false, otherSep = false;
  const err = errorBox();

  const reason = h('div', { class: 'imp-reason', role: 'note' });
  if (opts.reason) reason.textContent = opts.reason; else reason.hidden = true;
  const rawBox = h('div', { class: 'imp-raw', role: 'list', 'aria-label': 'The lines of the file' });
  const rawNote = h('div', { class: 'imp-note' });
  const settings = h('div', { class: 'imp-set' });
  const codeBox = h('div', { class: 'imp-code' });
  const prevBox = h('div', { class: 'imp-prev' });
  const prevNote = h('div', { class: 'imp-note' });
  m.body.classList.add('imp-body');
  m.body.append(reason,
    h('div', { class: 'imp-top' },
      h('div', { class: 'imp-left' }, h('div', { class: 'pv-title', text: 'File' }), rawBox, rawNote),
      settings),
    h('div', { class: 'pv-title', text: 'Code' }), codeBox,
    h('div', { class: 'pv-title', text: 'Result' }), prevBox, prevNote, err);

  // Excel: the settings below belong to the sheet that is shown (`sheet`); the others keep theirs. Other files have one set.
  const PER_SHEET = ['skip', 'header', 'drop', 'kinds', 'columns', 'missing', 'nrows', 'day_first'];
  const isExcel = () => res?.kind === 'excel';
  const shown = () => ov.sheet ?? res?.options?.sheet ?? null;
  const common = (o) => { const { by_sheet, sheet, ...rest } = o || {}; return rest; };
  const mine = () => (isExcel() ? (ov.by_sheet?.[shown()] || {}) : ov);   // what the person chose for what is shown
  const cur = () => (isExcel()
    ? { ...common(res?.options), ...(res?.options?.by_sheet?.[shown()] || {}), ...common(ov), ...mine() }
    : { ...(res?.options || {}), ...ov });
  const drop0 = (o, patch) => { const n = { ...o, ...patch }; for (const k of Object.keys(patch)) if (patch[k] === undefined) delete n[k]; return n; };
  const set = (patch) => {
    if (isExcel()) {
      const per = Object.fromEntries(Object.entries(patch).filter(([k]) => PER_SHEET.includes(k)));
      const top = Object.fromEntries(Object.entries(patch).filter(([k]) => !PER_SHEET.includes(k)));
      ov = drop0(ov, top);
      if (Object.keys(per).length) { const sh = shown(); ov = { ...ov, by_sheet: { ...(ov.by_sheet || {}), [sh]: drop0(ov.by_sheet?.[sh] || {}, per) } }; }
    } else ov = drop0(ov, patch);
    refresh();
  };
  // What goes to `open`: every sheet's own settings (detected, then chosen) and the common ones; not the sheet that happens to be shown.
  const payload = () => {
    if (!isExcel()) return { ...cur() };
    const by = {};
    for (const n of new Set([...Object.keys(res.options?.by_sheet || {}), ...Object.keys(ov.by_sheet || {})])) by[n] = { ...(res.options?.by_sheet?.[n] || {}), ...(ov.by_sheet?.[n] || {}) };
    return { ...common(res.options), ...common(ov), ...(Object.keys(by).length ? { by_sheet: by } : {}) };
  };
  const ambiguousSeen = new Set();

  // ---- the raw lines
  const lineMenu = (n, e) => {
    const o = cur();
    const drop = new Set(o.drop || []);
    const isHeader = (o.header !== false) && n === (o.skip || 0) + 1;
    showMenu([
      { label: 'Header is here', sub: 'the lines above it are left out', plain: true, disabled: isHeader, action: () => set({ skip: n - 1, header: true }) },
      { label: drop.has(n) ? 'Take this line back' : 'Leave this line out', disabled: n <= (o.skip || 0) + (o.header === false ? 0 : 1), action: () => {
        if (drop.has(n)) drop.delete(n); else drop.add(n);
        set({ drop: [...drop].sort((a, b) => a - b) });
      } },
    ], { x: e.clientX, y: e.clientY });
  };
  const paintRaw = () => {
    clear(rawBox);
    if (!res?.raw) return;
    const o = cur(), drop = new Set(o.drop || []);
    const above = o.skip ?? res.lines_above ?? 0;
    const headerLine = o.header === false ? -1 : above + 1;
    for (const ln of res.raw) {
      const cls = 'imp-line' + (ln.n <= above ? ' above' : '') + (ln.n === headerLine ? ' head' : '') + (drop.has(ln.n) ? ' dropped' : '');
      const atRow = (e) => { const r = e.currentTarget.getBoundingClientRect(); return e.clientX || e.clientY ? e : { clientX: r.left + 40, clientY: r.bottom }; };
      const row = h('div', { class: cls, role: 'listitem', tabindex: '0', 'data-n': ln.n, title: 'Click for: header is here, leave this line out', 'aria-label': 'Line ' + ln.n + ', menu',
        onClick: (e) => lineMenu(ln.n, e), onContextmenu: (e) => { e.preventDefault(); lineMenu(ln.n, e); },
        onKeydown: (e) => { if (e.key === 'Enter' || e.key === ' ' || e.key === 'ContextMenu') { e.preventDefault(); e.stopPropagation(); lineMenu(ln.n, atRow(e)); } } },
        h('span', { class: 'imp-no', 'aria-hidden': 'true', text: String(ln.n) }),
        h('span', { class: 'imp-text', text: String(ln.text).replace(/\r$/, '') }));
      if (ln.n === headerLine) row.append(h('span', { class: 'imp-tag', text: 'names' }));
      rawBox.append(row);
    }
    const hd = rawBox.querySelector(`[data-n="${above + 1}"]`);
    if (hd && lastHead !== above) { lastHead = above; rawBox.scrollTop = Math.max(0, hd.offsetTop - 54); }
    rawNote.textContent = above ? `${fmtInt(above)} line${above === 1 ? '' : 's'} above the header ${above === 1 ? 'is' : 'are'} left out.` : '';
  };

  // ---- the settings
  const field = (label, el, help) => h('div', { class: 'field' }, h('label', { class: 'flabel', text: label }), el, help ? h('div', { class: 'fhelp', text: help }) : null);
  const select = (label, options, value, onChange) => {
    const el = h('select', { 'aria-label': label });
    options.forEach(([v, t], i) => el.append(h('option', { value: String(i), text: t })));
    el.selectedIndex = Math.max(0, options.findIndex((x) => x[0] === value));
    el.addEventListener('change', () => onChange(options[el.selectedIndex][0]));
    return el;
  };
  const text = (label, value, onInput, { width, placeholder } = {}) => {
    const el = h('input', { type: 'text', value: value ?? '', spellcheck: false, 'aria-label': label, placeholder: placeholder || '' });
    if (width) el.style.width = width;
    el.addEventListener('input', () => onInput(el.value));
    return el;
  };
  const paintSettings = () => {
    if (!ready) return;
    const active = document.activeElement;
    const focusKey = settings.contains(active) ? active.getAttribute('aria-label') : null;
    clear(settings);
    const o = cur();
    const excel = res?.kind === 'excel', textual = res?.kind === 'text';
    if (textual) {
      const known = SEPS.some(([v]) => v === o.sep);
      const isOther = otherSep || (o.sep != null && !known);
      const sepSel = select('Separator', SEPS, isOther ? null : o.sep, (v) => { if (v == null) { otherSep = true; paintSettings(); settings.querySelector('[aria-label="Other separator"]')?.focus(); } else { otherSep = false; set({ sep: v }); } });
      const other = isOther ? text('Other separator', known ? '' : o.sep, (v) => { if (v.length === 1) set({ sep: v }); }, { width: '3.2em' }) : null;
      settings.append(field('Separator', h('div', { class: 'frow tight' }, sepSel, other)));
    }
    const names = excel ? (res.sheets || res.sheet_names || []) : [];
    if (excel && names.length > 1) {
      const pick = select('Sheet shown', names.map((n) => [n, n]), shown(), (n) => { left.clear(); ov = { ...ov, sheet: n }; lastHead = null; ask(false); });
      settings.append(field('Sheet shown', pick));
    }
    if (textual || excel) {
      const skipLabel = excel ? 'Rows to skip' : 'Lines to skip';
      const skip = h('input', { type: 'number', min: 0, value: o.skip ?? 0, 'aria-label': skipLabel, class: 'imp-skip' });
      skip.addEventListener('input', () => { const n = parseInt(skip.value, 10); if (Number.isFinite(n) && n >= 0) set({ skip: n }); });
      settings.append(field(skipLabel, skip));
      const headLabel = excel ? 'First row holds the names' : 'First line holds the names';
      const head = h('input', { type: 'checkbox', checked: o.header !== false, 'aria-label': headLabel });
      head.addEventListener('change', () => set({ header: head.checked }));
      settings.append(h('label', { class: 'check' }, head, h('span', { text: headLabel })));
    }
    // Dates that read two ways: said, and the person chooses. Stays after the choice, so that it can be changed back.
    const amb = res.ambiguous_dates || [];
    if (amb.length) ambiguousSeen.add(shown() ?? '');
    if ((textual || excel) && (amb.length || ambiguousSeen.has(shown() ?? ''))) {
      const first = amb.slice(0, 3).join(', ') + (amb.length > 3 ? ` and ${amb.length - 3} more` : '');
      settings.append(h('div', { class: 'imp-ambig', role: 'note' },
        h('div', { class: 'imp-ambig-text', text: amb.length ? `Dates in ${first} can be read two ways (03/04/2024 is 3 April or 4 March). Check which is right.` : 'Dates such as 03/04/2024 were read the way you chose.' }),
        field('Dates such as 03/04/2024 are', select('Dates such as 03/04/2024 are', [[false, 'Month first: 4 March'], [true, 'Day first: 3 April']], !!o.day_first, (v) => set({ day_first: v })))));
    }
    if (excel) {
      const on = new Set(o.sheets || names);
      if (names.length) {
        const list = h('div', { class: 'check-list short', role: 'group', 'aria-label': 'Sheets to open' });
        for (const n of names) {
          const cb = h('input', { type: 'checkbox', checked: on.has(n) });
          cb.addEventListener('change', () => { cb.checked ? on.add(n) : on.delete(n); set({ sheets: names.filter((x) => on.has(x)) }); });
          list.append(h('label', { class: 'check' }, cb, h('span', { text: n })));
        }
        settings.append(field('Sheets to open', list));
      }
    }
    if (textual || excel) {
      const differs = [!!o.day_first, (o.missing || []).length > 0, o.decimal && o.decimal !== '.', !!o.thousands, o.encoding && !['utf-8', 'utf8'].includes(String(o.encoding).toLowerCase())].filter(Boolean).length;
      const encs = [...new Set([...(o.encoding ? [String(o.encoding).toLowerCase()] : []), ...ENCODINGS])].map((e) => [e, e]);
      const body = [];
      if (textual) {
        body.push(field('Encoding', select('Encoding', encs, String(o.encoding || 'utf-8').toLowerCase(), (v) => set({ encoding: v }))));
        body.push(h('div', { class: 'frow' },
          field('Decimal sign', select('Decimal sign', [['.', 'Point  1.5'], [',', 'Comma  1,5']], o.decimal || '.', (v) => set({ decimal: v }))),
          field('Thousands', select('Thousands', [['', 'None'], [',', 'Comma'], ['.', 'Point'], [' ', 'Space']], o.thousands || '', (v) => set({ thousands: v })))));
      }
      const day = h('input', { type: 'checkbox', checked: !!o.day_first, 'aria-label': 'Day first' });
      day.addEventListener('change', () => set({ day_first: day.checked }));
      body.push(h('label', { class: 'check' }, day, h('span', { text: 'Day first (03/04/2024 is 3 April)' })));
      body.push(field('Texts that mean empty', text('Texts that mean empty', (o.missing || []).join(', '), (v) => setMissing(v), { placeholder: 'for example  -, n.a.' }), 'Separate with commas.'));
      const more = moreOptions({ id: 'dialog.import', children: body });
      more.setCount(differs);
      if (step || differs) more.reveal();
      settings.append(more.el);
    }
    if (res?.kind === 'other') settings.append(h('p', { class: 'plain small', text: 'This kind of file has only columns and rows to choose. Tick the columns below.' }));
    if (Object.keys(ov).filter((k) => k !== 'sheet').length || left.size) settings.append(h('div', { class: 'imp-detect' }, h('button', { type: 'button', class: 'link', onClick: () => { const sh = isExcel() ? shown() : null; ov = sh ? { sheet: sh } : {}; otherSep = false; refresh(true); } }, 'Detect again')));
    if (focusKey) settings.querySelector(`[aria-label="${focusKey}"]`)?.focus({ preventScroll: true });
  };
  let lastHead = null, colsOpen = false;
  const setMissing = debounce((v) => set({ missing: v.split(',').map((x) => x.trim()).filter(Boolean) }), 200);

  // ---- the table
  const kindMenu = (i, e) => {
    const c = res.columns[i], key = colKey(c, i);
    showMenu(KINDS.map(([k, label]) => ({ label, checked: (mine().kinds?.[key] ?? c.kind) === k, action: () => set({ kinds: { ...(mine().kinds || {}), [key]: k } }) })), { x: e.clientX, y: e.clientY, anchor: e.currentTarget });
  };
  const colKey = (c, i) => (c.name != null && c.name !== '' ? c.name : i);
  const left = new Set(); // columns ticked off
  const paintTable = () => {
    clear(prevBox); prevNote.textContent = '';
    if (!res) return;
    if (res.error) { prevBox.append(h('div', { class: 'pv-err imp-err', role: 'alert', text: res.error })); return; }
    const cols = res.columns || [], rows = res.rows || [];
    const total = res.n_columns ?? cols.length;
    const canLeave = total <= SHOWN;
    // many columns: one folded row says what is kept; open, every column has its tick and its type
    const fold = canLeave && total > FOLD;
    const changedKinds = Object.keys(mine().kinds || {}).length;
    const folded = fold && !colsOpen && !left.size && !changedKinds;
    if (fold) {
      const state = left.size ? `${left.size} left out` : 'all kept';
      const toggle = h('button', { type: 'button', class: 'imp-cols-toggle', 'aria-expanded': String(!folded), onClick: () => { colsOpen = folded; paintTable(); } },
        icon('chevron', 10), `Columns (${total}, ${state}${changedKinds ? `, ${changedKinds} type${changedKinds === 1 ? '' : 's'} changed` : ''})`);
      prevBox.append(toggle);
    }
    const t = h('table', { class: 'rtable imp-table' });
    t.append(h('thead', {}, h('tr', {}, ...cols.map((c, i) => {
      const kind = mine().kinds?.[colKey(c, i)] ?? c.kind;
      const changed = c.found && kind !== c.found;
      const out = left.has(i);
      const tick = canLeave && !folded ? h('input', { type: 'checkbox', checked: !out, title: 'Tick to open this column', 'aria-label': 'Open column ' + (c.name || i + 1), onChange: (e) => { e.target.checked ? left.delete(i) : left.add(i); setColumns(); } }) : null;
      return h('th', { class: (kind === 'number' ? 'num' : '') + (out ? ' out' : '') },
        h('div', { class: 'imp-th' }, tick, h('span', { class: 'imp-name', text: c.name === '' || c.name == null ? '(no name)' : String(c.name), title: String(c.name ?? '') })),
        folded ? null : h('button', { type: 'button', class: 'imp-kind' + (changed ? ' changed' : ''), title: 'Change how this column is read', 'aria-label': `Type of ${c.name || 'column ' + (i + 1)}: ${kind}`, onClick: (e) => kindMenu(i, e) }, KINDS.find((k) => k[0] === kind)?.[1] || kind, icon('chevron', 8)));
    }))));
    t.append(h('tbody', {}, ...rows.map((r) => h('tr', {}, ...cols.map((c, i) => h('td', { class: ((mine().kinds?.[colKey(c, i)] ?? c.kind) === 'number' ? 'num' : '') + (r[i] == null ? ' nul' : '') + (left.has(i) ? ' out' : ''), text: r[i] == null ? '' : String(r[i]) }))))));
    prevBox.append(h('div', { class: 'rtable-scroll tall' }, t));
    const more = total - cols.length;
    if (res.notice) prevBox.append(h('div', { class: 'imp-notice', role: 'note', text: res.notice }));
    prevNote.textContent = (more > 0 ? `and ${fmtInt(more)} more columns. ` : '') + `${fmtInt(total)} column${total === 1 ? '' : 's'}` + (rows.length ? `, the first ${rows.length} rows shown.` : '.');
  };
  const setColumns = () => {
    const cols = res.columns || [];
    set({ columns: left.size ? cols.map((c, i) => [c, i]).filter(([, i]) => !left.has(i)).map(([c, i]) => colKey(c, i)) : undefined });
  };
  const paintCode = () => {
    clear(codeBox);
    if (res?.code) codeBox.append(codeBlock(res.code));
    else codeBox.append(h('div', { class: 'pv-hint', text: res?.error ? 'No line can be written with these settings.' : 'Reading the file...' }));
  };

  // ---- asking the engine
  const paint = () => { paintRaw(); paintSettings(); paintCode(); paintTable(); okBtn.disabled = !res || !!res.error || !ready; };
  const ask = async (reset) => {
    const my = ++seq;
    prevBox.classList.add('busy');
    try {
      const r = await call('import_preview', { path, options: reset ? (isExcel() && shown() ? { sheet: shown() } : {}) : ov });
      if (my !== seq) return;
      res = r; ready = true; err.textContent = '';
      if (!opts.reason) { reason.textContent = r.why || ''; reason.hidden = !r.why; } // of the sheet that is shown
      if (reset) { left.clear(); ambiguousSeen.clear(); }
      if (!r.options) r.options = {};
      if (r.options.sep != null && !SEPS.some(([v]) => v === r.options.sep)) otherSep = true;
      paint();
    } catch (e) {
      if (my !== seq) return;
      ready = true; res = res ? { ...res, error: e.message } : { error: e.message, raw: [] };
      paint();
    } finally { if (my === seq) prevBox.classList.remove('busy'); }
  };
  const later = debounce(() => ask(false), 200);
  const refresh = (now) => { if (now) { ask(true); return; } paintRaw(); later(); };

  // ---- the buttons
  let busy = false;
  const go = async (force = false) => {
    if (busy || !res || res.error) return;
    err.textContent = ''; okBtn.disabled = true;
    const options = payload();
    const onError = (e) => {
      if (e.body?.large && !step) { m.close(); largeDialog(e, path, !!opts.replace, options); }
      else if (e.body?.large) { err.textContent = e.message; anyway.hidden = false; }
      else err.textContent = e.message;
    };
    anyway.hidden = true;
    busy = true;
    let st;
    try {
      st = step ? await mutation('step_update', { id: step.id, params: { path, options }, ...(force ? { force: true } : {}) }, { onError })
        : await mutation('open', { path, replace: !!opts.replace, options }, { onError });
    } finally { busy = false; }
    okBtn.disabled = false;
    if (st) { m.close(); ctx.grid?.focus(); }
  };
  const okBtn = h('button', { class: 'btn primary', disabled: true, onClick: () => go() }, step ? 'Apply' : 'Open');
  const anyway = h('button', { class: 'btn', hidden: true, title: 'Load everything, whatever it takes', onClick: () => go(true) }, 'Load it anyway');
  m.foot.append(h('button', { class: 'btn', onClick: () => m.close() }, 'Cancel'), anyway, okBtn);
  const onKey = (e) => {
    if (e.key !== 'Enter' || e.isComposing || e.defaultPrevented || e.shiftKey) return;
    const tops = document.querySelectorAll('.backdrop');
    if (tops[tops.length - 1] !== m.el.parentNode || document.querySelector('.menu')) return;
    const t = e.target;
    if (t.closest?.('button, summary') || t.tagName === 'SELECT') return;
    e.preventDefault(); go();
  };
  document.addEventListener('keydown', onKey);
  m.cleanup.push(() => { later.cancel(); document.removeEventListener('keydown', onKey); });
  m.el.tabIndex = -1; m.el.focus({ preventScroll: true });
  paintCode();
  ask(false);
  return m;
}
