// One list of every keyboard shortcut. The shortcuts window, the tooltips on buttons and the hints in menus are all made
// from it, so they cannot disagree. `keys` are written for Windows and Linux ("Ctrl+Shift+L"); a Mac shows its own symbols.
// `probe` (tests): a key as Playwright writes it, and a selector that must appear when it is pressed on the sheet.
import { h, keys as macKeys, isMac, clear } from './util.js';

export const GROUPS = ['Move and select', 'Edit cells', 'Find, filter, sort', 'Files and history', 'Steps and code', 'Windows and focus'];

export const SHORTCUTS = [
  { id: 'move', group: 0, name: 'Move, extend the selection', keys: ['Arrows', 'Shift+Arrows'], syn: ['cursor', 'navigate'] },
  { id: 'edge', group: 0, name: 'Jump to the edge of the data', keys: ['Ctrl+Arrows'], syn: ['go to end', 'jump'] },
  { id: 'extend-edge', group: 0, name: 'Extend to the edge', keys: ['Ctrl+Shift+Arrows'], syn: ['select to end'] },
  { id: 'next-cell', group: 0, name: 'Next cell', keys: ['Tab', 'Enter'], syn: ['move on'] },
  { id: 'select-col', group: 0, name: 'Select the column, the row', keys: isMac ? ['Shift+Space'] : ['Ctrl+Space', 'Shift+Space'], syn: ['column', 'row'] },
  { id: 'multi', group: 0, name: 'Select several cells, columns or rows', keys: ['Ctrl+click'], syn: ['multiple'] },
  { id: 'select-all', group: 0, name: 'Select all', keys: ['Ctrl+A'], syn: ['everything'] },
  { id: 'goto-col', group: 0, name: 'Go to a column by its name, or to a row by its number', keys: ['Ctrl+G'], syn: ['jump', 'go to', 'find column', 'row number'], probe: ['Control+g', '.big-pop'] },

  { id: 'type', group: 1, name: 'Start typing in a cell', keys: ['Just type'], syn: ['enter value'] },
  { id: 'edit', group: 1, name: 'Edit the cell (a formula column edits its formula)', keys: ['F2', 'double-click'], syn: ['change'] },
  { id: 'cancel-edit', group: 1, name: 'Cancel an edit', keys: ['Esc'], syn: ['undo typing'] },
  { id: 'clear', group: 1, name: 'Clear cells', keys: ['Delete'], syn: ['delete', 'remove', 'erase'] },
  { id: 'copy', group: 1, name: 'Copy, cut, paste', keys: ['Ctrl+C', 'Ctrl+X', 'Ctrl+V'], syn: ['copy', 'cut', 'paste', 'clipboard'] },
  { id: 'fill-down', group: 1, name: 'Fill down', keys: ['Ctrl+D'], syn: ['copy down', 'repeat'] },
  { id: 'fill-example', group: 1, name: 'Fill a column from examples you typed', keys: ['Ctrl+E'], syn: ['flash fill', 'pattern'] },
  { id: 'fmt-number', group: 1, name: 'Number format: number, currency, percent, scientific', keys: ['Ctrl+Shift+1', 'Ctrl+Shift+4', 'Ctrl+Shift+5', 'Ctrl+Shift+6'], syn: ['decimals', 'percent', 'currency', 'format'] },
  { id: 'formula-col', group: 1, name: 'New formula column', keys: ['Alt+Shift+F'], syn: ['add column', 'calculate'], probe: ['Alt+Shift+F', '.modal'] },

  { id: 'find', group: 2, name: 'Find', keys: ['Ctrl+F'], syn: ['search'], probe: ['Control+f', 'input[aria-label^="Find"]'] },
  { id: 'search', group: 2, name: 'Search for any command', keys: ['Ctrl+K'], syn: ['command', 'palette', 'where is', 'how do i'], probe: ['Control+k', '.palette'] },
  { id: 'filter', group: 2, name: 'Filter rows', keys: ['Ctrl+Shift+L'], syn: ['keep rows', 'where'], probe: ['Control+Shift+L', '.modal'] },
  { id: 'filter-menu', group: 2, name: 'Open the filter menu of the column', keys: ['Alt+Down'], syn: ['values'] },
  { id: 'sort', group: 2, name: 'Sort', keys: ['Alt+Shift+S'], syn: ['order', 'rank'], probe: ['Alt+Shift+S', '.modal'] },
  { id: 'chart', group: 2, name: 'Chart', keys: ['Alt+Shift+C'], syn: ['plot', 'graph'], probe: ['Alt+Shift+C', '.modal'] },
  { id: 'log-y', group: 2, name: 'Chart window: logarithmic Y axis on and off', keys: ['L'], syn: ['log', 'logarithmic', 'scale'] },
  { id: 'log-x', group: 2, name: 'Chart window: logarithmic X axis on and off', keys: ['Shift+L'], syn: ['log', 'logarithmic', 'scale'] },

  { id: 'open', group: 3, name: 'Open a file', keys: ['Ctrl+O'], syn: ['load', 'import'], probe: ['Control+o', '.modal'] },
  { id: 'save', group: 3, name: 'Save data', keys: ['Ctrl+S'], syn: ['export', 'write'], probe: ['Control+s', '.modal'] },
  { id: 'undo', group: 3, name: 'Undo', keys: ['Ctrl+Z'], syn: ['back', 'revert'] },
  { id: 'redo', group: 3, name: 'Redo', keys: ['Ctrl+Y', 'Ctrl+Shift+Z'], syn: ['again', 'forward'] },

  { id: 'marker-back', group: 4, name: 'Move the marker one step back', keys: ['Alt+Left'], syn: ['timeline', 'history', 'earlier'] },
  { id: 'marker-forward', group: 4, name: 'Move the marker one step forward', keys: ['Alt+Right'], syn: ['timeline', 'history', 'later'] },
  { id: 'marker-end', group: 4, name: 'Go to the end of the steps', keys: ['Alt+End'], syn: ['timeline', 'latest'] },
  { id: 'step-move', group: 4, name: 'Move a focused step up or down', keys: ['Alt+Up', 'Alt+Down'], syn: ['reorder'] },
  { id: 'run', group: 4, name: 'Run the code', keys: ['Shift+Enter', 'Ctrl+Enter'], syn: ['execute'] },
  { id: 'complete', group: 4, name: 'Complete a name in the code box', keys: ['Tab'], syn: ['autocomplete'] },
  { id: 'recall', group: 4, name: 'Earlier code', keys: ['Up in the code box'], syn: ['history'] },

  { id: 'grid-code', group: 5, name: 'Move between the grid and the code', keys: [isMac ? '\u2303`' : 'Ctrl+`'], syn: ['focus', 'switch'] },
  { id: 'zones', group: 5, name: 'Move between toolbar, formula bar, grid and code', keys: ['F6', 'Shift+F6'], syn: ['focus', 'switch'] },
  { id: 'help', group: 5, name: 'This list', keys: ['?', 'F1'], syn: ['help', 'keys'], probe: ['?', '.modal'] },
  { id: 'confirm', group: 5, name: 'Confirm the window', keys: ['Enter'], syn: ['ok', 'apply'], hidden: true },
  { id: 'dismiss', group: 5, name: 'Close the window', keys: ['Esc'], syn: ['cancel', 'close'], hidden: true },
];

export const byId = new Map(SHORTCUTS.map((s) => [s.id, s]));
export const keysOf = (id) => (byId.get(id)?.keys || []);
// "Ctrl+Shift+L" as the platform writes it: the first way to do it, for a button or a menu.
export const hint = (id) => macKeys(keysOf(id)[0] || '');
export const allHints = (id) => keysOf(id).map((k) => macKeys(k));

// ---- the keys as small key caps ----------------------------------------------------------------------------------------
export function caps(text) {
  const shown = macKeys(text);
  const out = h('span', { class: 'kcaps' });
  if (isMac && /^[⇧⌘⌥⌃]+/.test(shown)) {
    const m = /^([⇧⌘⌥⌃]+)(.*)$/.exec(shown);
    for (const ch of m[1]) out.append(h('kbd', { text: ch }));
    if (m[2]) out.append(h('kbd', { text: m[2] }));
    return out;
  }
  const parts = shown.split('+');
  parts.forEach((p, i) => { if (p) out.append(h('kbd', { text: p })); else if (i === parts.length - 1) out.append(h('kbd', { text: '+' })); });
  return out;
}

// ---- the window ------------------------------------------------------------------------------------------------------------
const norm = (s) => String(s).toLowerCase().replace(/[+\-_]/g, ' ').replace(/\s+/g, ' ').trim();
const SYN = [['go', 'jump'], ['delete', 'remove'], ['copy', 'duplicate'], ['find', 'search']];

export function matches(entry, query) {
  const q = norm(query);
  if (!q) return true;
  const hay = norm([entry.name, ...entry.syn, ...entry.keys, ...allHints(entry.id), GROUPS[entry.group]].join(' | '));
  const words = q.split(' ');
  const hw = hay.split(/[ |,()]+/).filter(Boolean);
  const has = (w) => hw.some((x) => x.startsWith(w)) || (w.includes(' ') && hay.includes(w));
  return words.every((w) => has(w) || SYN.some((g) => g.includes(w) && g.some((x) => has(x))));
}

export function buildList(query, into) {
  clear(into);
  let shown = 0;
  GROUPS.forEach((g, gi) => {
    const items = SHORTCUTS.filter((s) => s.group === gi && !s.hidden && matches(s, query));
    if (!items.length) return;
    shown += items.length;
    into.append(h('h3', { class: 'keys-group', text: g }));
    const dl = h('dl', { class: 'keys' });
    for (const s of items) {
      const isKey = (k) => /^(F\d+|Tab|Esc|Enter|Delete|Arrows|\?|Shift|Ctrl|Alt)/.test(k) && !/ in the |click/.test(k);
      dl.append(h('dt', { text: s.name }), h('dd', {}, ...s.keys.flatMap((k, i) => [i ? h('span', { class: 'kor', text: ' or ' }) : null, isKey(k) ? caps(k) : h('span', { class: 'ktext', text: macKeys(k) })])));
    }
    into.append(dl);
  });
  if (!shown) into.append(h('p', { class: 'plain keys-none', text: `No shortcut for "${query.trim()}".` }));
  return shown;
}
