// The search for commands (Ctrl+K): type what you want to do, in your own words, and the window for it opens.
import { h, clear } from './util.js';
import { ctx } from './ctx.js';
import { modal } from './dialogs.js';
import { caps, allHints } from './shortcuts.js';
import { search, fillFor, oneLine, whyNot, resolve, WHERE } from './commands.js';

const LIMIT = 12, FEW = 4;

export function openPalette({ args = () => ({}), initial = '' } = {}) {
  const m = modal({ title: 'Search', sub: 'any command, in your own words', width: 640, className: 'palette', help: 'search' });
  const input = h('input', { type: 'text', class: 'pal-input', role: 'combobox', 'aria-expanded': 'true', 'aria-controls': 'pal-list', 'aria-autocomplete': 'list', 'aria-label': 'Search for a command',
    placeholder: 'What do you want to do?  For example: remove duplicates', spellcheck: false, autocomplete: 'off' });
  const list = h('div', { class: 'pal-list', id: 'pal-list', role: 'listbox', 'aria-label': 'Commands' });
  const note = h('div', { class: 'pal-note', role: 'status', 'aria-live': 'polite' });
  m.body.append(input, list, note);
  m.foot.append(h('span', { class: 'pal-keys' }, caps('Up'), ' ', caps('Down'), ' to choose, ', caps('Enter'), ' to open, ', caps('Esc'), ' to close'),
    h('button', { class: 'btn', onClick: () => m.close() }, 'Close'));
  let rows = [], active = 0, a = args(), seq = 0, showAll = false;

  const examples = () => {
    const s = a.s, cols = s?.columns || [];
    const num = cols.find((c) => c.kind === 'number')?.label, cat = cols.find((c) => c.kind === 'text' || c.kind === 'category')?.label;
    const list = ['remove duplicates', 'split names', 'running total', 'freeze top row'];
    if (num && cat) list.unshift(`average ${num} per ${cat}`, `chart ${num} by ${cat}`);
    if (num) list.push(`sort by ${num}`);
    return list.slice(0, 6);
  };

  const choose = (r) => {
    const c = r.c;
    const why = whyNot(c, a);
    if (c.info) { note.textContent = c.about; note.classList.remove('warn'); return; }
    if (why) { note.textContent = `${resolve(c.name, a)}: ${why}`; note.classList.add('warn'); return; }
    const q = input.value.trim();
    const f = r.fill;
    const opts = f?.opts;
    const said = f ? `Filled in from your words “${q}”${f.note ? ': ' + f.note : ''}. Check it, then press the button.` : undefined;
    m.close();
    setTimeout(() => c.run({ ...a, opts, said }), 0);
  };

  const setActive = (i) => {
    if (!rows.length) return;
    active = (i + rows.length) % rows.length;
    rows.forEach((r, k) => { r.el.setAttribute('aria-selected', String(k === active)); r.el.classList.toggle('on', k === active); });
    input.setAttribute('aria-activedescendant', rows[active].el.id);
    rows[active].el.scrollIntoView({ block: 'nearest' });
  };

  const row = (r, k, q) => {
    const c = r.c;
    const why = whyNot(c, a);
    const name = resolve(c.name, a);
    const where = c.where || WHERE[Array.isArray(c.menu) ? c.menu[0] : c.menu] || 'Search only';
    const key = c.sc ? allHints(c.sc.split(':')[0])[c.sc.includes(':') ? Number(c.sc.split(':')[1]) : 0] : '';
    r.fill = q ? fillFor(c, q, a) : null;
    if (r.fill && c.fills === 'cols' && k > 0) r.fill = null; // plain columns are only filled in for the best match: for the others it is a guess
    const el = h('div', { class: 'pal-item' + (why ? ' dim' : ''), role: 'option', id: 'pal-' + k, 'aria-selected': 'false', onClick: () => choose(r), onMousemove: () => { if (active !== k) setActive(k); } },
      h('div', { class: 'pal-top' }, h('span', { class: 'pal-name', text: name }), key ? caps(key) : null, h('span', { class: 'pal-where', text: where })),
      h('div', { class: 'pal-help', text: c.info ? c.about : oneLine(c) || resolve(c.sub, a) || '' }),
      r.fill?.note ? h('div', { class: 'pal-fill', text: 'Opens with: ' + r.fill.note }) : null,
      why ? h('div', { class: 'pal-needs', text: why }) : null);
    r.el = el;
    return el;
  };

  const paint = () => {
    const my = ++seq;
    a = args();
    const q = input.value.trim();
    clear(list); rows = []; note.textContent = ''; note.classList.remove('warn');
    if (!q) {
      list.append(h('div', { class: 'pal-empty' }, h('p', { text: 'Type a few words. Every command of the menus, the right-click menus and the formulas can be found here.' }),
        h('p', { class: 'pal-try' }, 'Try: ', ...examples().flatMap((e, i) => [i ? ' · ' : null, h('button', { class: 'linklike', type: 'button', onClick: () => { input.value = e; paint(); input.focus(); } }, e)]))));
      return;
    }
    const res = search(q, a);
    if (my !== seq) return;
    if (!res.list.length) {
      const near = res.near || [];
      list.append(h('div', { class: 'pal-empty' }, h('p', { text: `Nothing found for “${q}”.` }),
        near.length ? h('p', { text: 'Perhaps one of these:' }) : null,
        ...near.map((x) => { const r = { c: x.c }; return row(r, rows.push(r) - 1, ''); })));
      if (rows.length) setActive(0);
      note.textContent = 'Try other words, such as “duplicates” or “join”.';
      return;
    }
    // A clear first match: the best few, and a way to see the rest. Otherwise a longer list. Formulas and settings have their own small headings.
    const list_ = res.list;
    const clear1 = list_.length > FEW + 1 && list_[0].score >= 0.9 && list_[0].score - list_[1].score >= 0.2;
    const cap = showAll ? Infinity : clear1 ? FEW : LIMIT;
    const kinds = [['', (x) => !x.c.setting && !String(x.c.id).startsWith('fx.')], ['Settings inside windows', (x) => x.c.setting], ['Formulas', (x) => String(x.c.id).startsWith('fx.')]];
    let shown = 0;
    const take = list_.filter((x) => !String(x.c.id).startsWith('fx.')).slice(0, cap);
    const fx = list_.filter((x) => String(x.c.id).startsWith('fx.')).slice(0, showAll ? Infinity : Math.max(1, Math.min(3, cap - take.length)));
    const firstAt = (test) => { const i = list_.findIndex(test); return i < 0 ? 1e9 : i; };
    const fxFirst = (test) => { const i = list_.findIndex(test); return i < 0 ? 1e9 : i; };
    kinds.sort((p, q) => (p[0] === 'Formulas' ? fxFirst(p[1]) : firstAt(p[1])) - (q[0] === 'Formulas' ? fxFirst(q[1]) : firstAt(q[1])));
    for (const [head, test] of kinds) {
      const mine = (head === 'Formulas' ? fx : take).filter(test);
      if (!mine.length) continue;
      if (head && (shown > 0 || head === 'Formulas')) list.append(h('div', { class: 'pal-head', role: 'presentation', text: head }));
      for (const x of mine) { const r = { c: x.c }; list.append(row(r, rows.push(r) - 1, q)); shown++; }
    }
    const hidden = list_.length - shown;
    note.textContent = '';
    if (hidden > 0) {
      const more = h('button', { type: 'button', class: 'linklike pal-all', onClick: () => { showAll = true; paint(); input.focus(); } }, `Show all ${list_.length}`);
      note.append(clear1 ? 'The best match is first. ' : `Showing ${shown} of ${list_.length}. Type more to narrow it down. `, more);
    } else note.textContent = `${list_.length} found.`;
    setActive(0);
  };

  input.addEventListener('input', () => { showAll = false; paint(); });
  input.addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive(active + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(active - 1); }
    else if (e.key === 'Home' && rows.length && !input.value) { e.preventDefault(); setActive(0); }
    else if (e.key === 'Enter') { e.preventDefault(); if (rows[active]) choose(rows[active]); }
  });
  input.value = initial;
  paint();
  input.focus();
  return m;
}
