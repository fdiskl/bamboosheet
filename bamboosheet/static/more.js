// "More options": the one place where the settings that most people leave alone wait. Every window uses this, so that it looks and works
// the same everywhere: a quiet row at the end, "More options (2 set)" when something inside is not at its start value, open or closed as
// the person left it, and open on its own when the search sends them to a setting inside.
import { h } from './util.js';

const KEY = 'bamboosheet.more.';
const read = (id) => { try { return localStorage.getItem(KEY + id) === '1'; } catch { return false; } };
const write = (id, on) => { try { on ? localStorage.setItem(KEY + id, '1') : localStorage.removeItem(KEY + id); } catch { /* storage blocked */ } };

// id: the surface ("dialog.pivot"), kept so that a window comes back the way it was left. `label` is the closed row's words.
export function moreOptions({ id, label = 'More options', children = [] } = {}) {
  const summary = h('summary', { text: label });
  const body = h('div', { class: 'more-body' }, ...children);
  const el = h('details', { class: 'more-options', 'data-more': id || null, open: id ? read(id) : false }, summary, body);
  let programmatic = false;
  el.addEventListener('toggle', () => { if (id && !programmatic) write(id, el.open); programmatic = false; });
  return {
    el, body, summary,
    // how many of the settings inside are not at their start value
    setCount(n) { summary.textContent = n ? `${label} (${n} set)` : label; el.classList.toggle('set', n > 0); },
    // opened for this time only: the person's own choice stays
    reveal() { if (!el.open) { programmatic = true; el.open = true; } },
  };
}

// Where the search brought a person: the field is shown, scrolled to and marked for a moment, and said in a live region.
export function flash(wrap, say) {
  if (!wrap) return;
  wrap.scrollIntoView?.({ block: 'center' });
  wrap.classList.add('flash');
  setTimeout(() => wrap.classList.remove('flash'), 2200);
  if (say) {
    const live = h('div', { class: 'sr-only', role: 'status', 'aria-live': 'polite', text: say });
    wrap.append(live);
    setTimeout(() => live.remove(), 3000);
  }
}

// Shows the setting with data-setting="key" inside `root`: its More options opens, the field is marked, said, and gets the focus.
export function revealSetting(more, root, key, name) {
  const wrap = root.querySelector(`[data-setting="${key}"]`);
  if (!wrap) return;
  more?.reveal();
  flash(wrap, `${name}, in More options`);
  (wrap.querySelector('input, select, textarea, button') || wrap).focus?.({ preventScroll: true });
}
