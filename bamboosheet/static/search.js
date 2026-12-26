// Search inside lists, in one place. From SEARCH_FROM entries on
//  - a <select> gets a button in front of it that opens the searched list (picker.js). The real <select> stays: same label, same value,
//    same 'change' event, still in the tab order, so forms, screen readers and scripts work as before.
//  - a tick list (.check-list) gets a filter box above it, with "All shown / None shown".
// Both are found by watching the page, so every window gets them without knowing about it. An option may carry data-kind (its type word);
// that word is matched and shown too, so "number" finds the number columns.
import { h } from './util.js';
import { popup } from './picker.js';

export const SEARCH_FROM = 8;
const sel = HTMLSelectElement.prototype;
const nativeValue = Object.getOwnPropertyDescriptor(sel, 'value'), nativeIndex = Object.getOwnPropertyDescriptor(sel, 'selectedIndex');

function items(s) {
  return [...s.options].map((o) => ({ value: o.value, label: o.textContent, kind: o.dataset.kind || '', disabled: o.disabled }));
}

function enhanceSelect(s) {
  if (s._find) { if (!s._find.trig.isConnected) s.after(s._find.trig); return; }
  const trig = h('button', { type: 'button', class: 'find-select', tabindex: '-1', 'aria-hidden': 'true' });
  const ac = new AbortController();
  const f = s._find = { trig, open: null, ac };
  const paint = () => {
    const o = s.selectedOptions[0];
    const text = o ? o.textContent : '';
    if (trig.textContent === text && trig.childNodes.length === 1) { trig.disabled = s.disabled; trig.style.display = s.style.display === 'none' || s.hidden ? 'none' : ''; return; }
    trig.textContent = text;
    trig.disabled = s.disabled;
    trig.style.display = s.style.display === 'none' || s.hidden ? 'none' : '';
    trig.classList.toggle('placeholder', !!o && o.value === '' && /^\(|\.\.\.$/.test(o.textContent));
  };
  f.paint = paint;
  // programmatic changes (el.value = x, selectedIndex = i) repaint too
  Object.defineProperty(s, 'value', { configurable: true, get() { return nativeValue.get.call(this); }, set(v) { nativeValue.set.call(this, v); paint(); } });
  Object.defineProperty(s, 'selectedIndex', { configurable: true, get() { return nativeIndex.get.call(this); }, set(v) { nativeIndex.set.call(this, v); paint(); } });
  const openList = (initial = '') => {
    if (f.open || s.disabled) return;
    f.open = popup(trig, items(s), {
      initial, current: s.value, aria: 'Search ' + (s.getAttribute('aria-label') || 'the list'), placeholder: 'Type to search',
      pick: (it) => { nativeValue.set.call(s, it.value); paint(); s.dispatchEvent(new Event('input', { bubbles: true })); s.dispatchEvent(new Event('change', { bubbles: true })); },
      onClose: () => { f.open = null; s.focus({ preventScroll: true }); },
    });
  };
  f.openList = openList;
  trig.addEventListener('click', () => (f.open ? f.open.close() : openList()));
  s.addEventListener('mousedown', (e) => { e.preventDefault(); s.focus({ preventScroll: true }); openList(); }, { signal: ac.signal });
  s.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
    if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) { e.preventDefault(); openList(); }
    else if (e.key.length === 1) { e.preventDefault(); openList(e.key); }
  }, { signal: ac.signal });
  s.addEventListener('change', paint, { signal: ac.signal });
  s.classList.add('find-under');
  s.after(trig);
  paint();
}

function plainSelect(s) {
  if (!s._find) return;
  s._find.open?.close();
  s._find.ac?.abort();
  s._find.trig.remove();
  delete s.value; delete s.selectedIndex;
  s.classList.remove('find-under');
  delete s._find;
}

function syncSelect(s) {
  if (s.closest('.big-pop')) return;
  if (s.options.length >= SEARCH_FROM && !s.multiple && s.size <= 1) { enhanceSelect(s); s._find.paint(); } else plainSelect(s);
}

// ---- tick lists ----
function syncList(list) {
  const rows = [...list.children].filter((c) => c.matches?.('label.check'));
  const f = list._finder;
  if (rows.length < SEARCH_FROM) { if (f) { f.box.remove(); list._finder = null; rows.forEach((r) => { if (r.hidden) r.hidden = false; }); } return; }
  if (f) { f.apply(); return; }
  const input = h('input', { type: 'text', class: 'list-find', spellcheck: false, placeholder: 'Search', 'aria-label': 'Search ' + (list.getAttribute('aria-label') || 'the list'), role: 'combobox', 'aria-expanded': 'false' });
  const all = h('button', { type: 'button', class: 'link', text: 'All shown' }), none = h('button', { type: 'button', class: 'link', text: 'None shown' });
  const count = h('span', { class: 'list-count' });
  const tools = h('span', { class: 'list-find-tools' }, all, none);
  const box = h('div', { class: 'list-find-box' }, input, tools, count);
  tools.hidden = true;
  list.before(box);
  let active = -1;
  const shown = () => [...list.children].filter((c) => c.matches?.('label.check') && !c.hidden);
  const mark = () => { const v = shown(); v.forEach((r, i) => r.classList.toggle('active', i === active)); v[active]?.scrollIntoView({ block: 'nearest' }); };
  const apply = () => {
    const words = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const all_ = [...list.children].filter((c) => c.matches?.('label.check'));
    let n = 0;
    for (const r of all_) { const t = r.textContent.toLowerCase(); const hide = !words.every((w) => t.includes(w)); if (r.hidden !== hide) r.hidden = hide; if (!hide) n++; }
    if (tools.hidden === !!words.length) tools.hidden = !words.length;
    count.textContent = words.length ? (n ? `${n} of ${all_.length}` : 'Nothing matches.') : '';
    // the lists' own All / None buttons would act on hidden rows too
    const own = box.parentElement?.querySelector(':scope > .check-tools');
    if (own && own.hidden !== !!words.length) own.hidden = !!words.length;
    active = words.length && n ? 0 : -1; mark();
  };
  list._finder = { box, apply };
  const each = (on) => { for (const r of shown()) { const cb = r.querySelector('input[type=checkbox]'); if (cb && cb.checked !== on) cb.click(); } };
  all.addEventListener('click', () => each(true)); none.addEventListener('click', () => each(false));
  input.addEventListener('input', apply);
  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const v = shown();
    if (e.key === 'ArrowDown') { e.preventDefault(); active = Math.min(v.length - 1, active + 1); mark(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); active = Math.max(0, active - 1); mark(); }
    else if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); (v[Math.max(0, active)]?.querySelector('input[type=checkbox]'))?.click(); }
    else if (e.key === 'Escape' && input.value) { e.preventDefault(); e.stopPropagation(); input.value = ''; apply(); }
  });
  apply();
}

let queued = false;
function scan(root = document) {
  queued = false;
  root.querySelectorAll('select').forEach(syncSelect);
  root.querySelectorAll('.check-list').forEach(syncList);
}

export function initSearch() {
  const watch = new MutationObserver((muts) => {
    let relevant = false;
    for (const m of muts) {
      const t = m.target.nodeType === 1 ? m.target : m.target.parentElement;
      if (t?.closest('.find-select, .list-find-box, .big-pop')) continue;   // our own drawing must not wake us again
      if (m.type === 'attributes') { if (m.target._find) m.target._find.paint(); continue; }
      relevant = true;
      for (const n of m.removedNodes) if (n.nodeType === 1) {
        if (n._find) { n._find.open?.close(); n._find.trig.remove(); }
        n.querySelectorAll?.('select').forEach((x) => { x._find?.open?.close(); x._find?.trig.remove(); });
      }
    }
    if (relevant && !queued) { queued = true; queueMicrotask(() => scan()); }
  });
  watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled', 'hidden', 'style'] });
  scan();
}
