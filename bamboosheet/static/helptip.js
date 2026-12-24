// Help tips: what an entry or a setting does, in plain words, with a small before and after picture where it changes the shape
// of the data. Anything with data-help="id" (see help.js) gets one: after a short wait on hover or on keyboard focus, beside the
// menu it belongs to (never over its entries), or under the setting. A long press shows it on a touch screen, and the "?" in
// the title of a window (helpButton) shows it for good until it is closed. Escape closes the tip and nothing else. The native
// title of the element is taken off while ours is shown, so that two never stand there together.
// The small key tips of tips.js (for buttons that have a shortcut) are a different thing; the two never meet on one element.
import { h, clear } from './util.js';
import { HELP, EXAMPLES, helpFor } from './help.js';

const KEY = 'bamboosheet.tips';
export const tipsOn = () => { try { return localStorage.getItem(KEY) !== 'off'; } catch { return true; } };
export function setTipsOn(on) {
  try { if (on) localStorage.removeItem(KEY); else localStorage.setItem(KEY, 'off'); } catch { /* storage blocked: only for this visit */ }
  if (!on) hideTip();
}

// ---- the picture ----------------------------------------------------------------------------

// "Oslo~c" = the text and its colour. A space at the edge of a text is shown as a dot, as in the rest of the app.
const cell = (c, tag) => {
  const [text, k] = String(c).split('~');
  const shown = text.replace(/^ | $/g, '·');
  return h(tag, { class: (k ? 'k-' + k : '') + (text === '' && k ? ' empty' : ''), text: shown });
};
function table(t, more) {
  const rows = t.rows.map((r) => h('tr', {}, ...r.map((c, i) => { const el = cell(c, t.index && i === 0 ? 'th' : 'td'); return el; })));
  if (more) rows.push(h('tr', { class: 'more' }, h('td', { colspan: t.head.length, text: '…' })));
  return h('div', { class: 'hx-tw' }, t.name ? h('div', { class: 'hx-cap', text: t.name }) : null,
    h('table', { class: 'hx-t' }, h('thead', {}, h('tr', {}, ...t.head.map((c) => cell(c, 'th')))), h('tbody', {}, ...rows)));
}
export function exampleEl(id) {
  const e = EXAMPLES[id];
  if (!e) return null;
  return h('figure', { class: 'hx', role: 'img', 'aria-label': `Example, before and after. ${e.note}` },
    h('div', { class: 'hx-row', 'aria-hidden': 'true' },
      h('div', { class: 'hx-side' }, ...e.before.map((t) => table(t))),
      h('div', { class: 'hx-arrow', text: '→' }),
      h('div', { class: 'hx-side' }, table(e.after, e.after.more))),
    h('figcaption', { text: e.note }));
}

export function helpBody(entry) {
  return h('div', { class: 'ht' },
    h('div', { class: 'ht-name', text: entry.name }),
    h('p', { class: 'ht-text', text: entry.text }),
    entry.list ? h('ul', { class: 'ht-list' }, ...entry.list.map(([n, t]) => h('li', {}, h('b', { text: n }), ' ' + t))) : null,
    entry.excel ? h('div', { class: 'ht-excel', text: 'In Excel: ' + entry.excel }) : null,
    entry.code ? h('div', { class: 'ht-excel ht-code', text: 'In pandas: ' + entry.code }) : null,
    entry.detail ? h('div', { class: 'ht-detail', text: entry.detail }) : null,
    entry.ex ? exampleEl(entry.ex) : null);
}

// ---- the tip beside an entry ----------------------------------------------------------------

let tip = null, current = null, pending = null, timer = 0, hideTimer = 0, watch = 0, sticky = false, lastHidden = 0, lastKey = 0, lastTouch = 0;
let seq = 0, px = 0, py = 0;

function clearTimers() { clearTimeout(timer); clearTimeout(hideTimer); timer = hideTimer = 0; pending = null; }

export function hideTip() {
  clearTimers();
  clearInterval(watch); watch = 0;
  if (tip) { tip.remove(); tip = null; lastHidden = Date.now(); }
  if (current) {
    const el = current;
    if (el.dataset.helpTitle != null) { el.setAttribute('title', el.dataset.helpTitle); delete el.dataset.helpTitle; }
    if (el.dataset.helpDesc != null) { if (el.dataset.helpDesc) el.setAttribute('aria-describedby', el.dataset.helpDesc); else el.removeAttribute('aria-describedby'); delete el.dataset.helpDesc; }
  }
  current = null; sticky = false;
}

// An element with data-help, or an empty cell of the sheet (there are too many of those to mark one by one).
const targetOf = (node) => (node instanceof Element ? node.closest('[data-help], .cell.nul.blank') : null);
const idOf = (el) => el.dataset.help || (el.classList.contains('blank') ? 'blank' : null);

// Beside the menu the entry is in: to its right, else its left, level with the entry. Under a setting (flipped above where the
// room is short). Never over the thing it speaks about.
function place(el) {
  const r = el.getBoundingClientRect(), w = tip.offsetWidth, ht = tip.offsetHeight, vw = innerWidth, vh = innerHeight;
  const menu = el.closest('.menu');
  let left, top;
  if (menu) {
    const m = menu.getBoundingClientRect();
    if (m.right + 8 + w <= vw - 4) left = m.right + 8;
    else if (m.left - 8 - w >= 4) left = m.left - 8 - w;
    if (left === undefined) { left = Math.max(4, Math.min(vw - w - 4, m.left)); top = m.bottom + 8 + ht <= vh - 4 ? m.bottom + 8 : Math.max(4, m.top - ht - 8); }
    else top = Math.max(4, Math.min(vh - ht - 4, r.top - 10));
  } else {
    left = Math.max(4, Math.min(vw - w - 4, r.left));
    top = r.bottom + 6;
    if (top + ht > vh - 4) top = Math.max(4, r.top - ht - 6);
  }
  tip.style.left = left + 'px'; tip.style.top = top + 'px';
}

function show(el, stay = false) {
  const base = helpFor(idOf(el));
  if (!base) return;
  let entry = el.disabled && base.off ? { ...base, text: base.text + ' ' + base.off } : base;
  // What the element said in its own title (a formula, "12 distinct, 3 missing") is kept, as a last line
  const own = base.detail ? el.dataset.helpTitle ?? el.getAttribute('title') : null;
  if (own) entry = { ...entry, detail: own };
  if (el.dataset.code) entry = { ...entry, code: el.dataset.code }; // the pandas name: not in the menu unless "Show code names" is on, always here
  if (current && current !== el) { // moving on to the next entry: the same box, new words, no gap
    const old = current;
    if (old.dataset.helpTitle != null) { old.setAttribute('title', old.dataset.helpTitle); delete old.dataset.helpTitle; }
    if (old.dataset.helpDesc != null) { if (old.dataset.helpDesc) old.setAttribute('aria-describedby', old.dataset.helpDesc); else old.removeAttribute('aria-describedby'); delete old.dataset.helpDesc; }
  }
  if (!tip) {
    tip = h('div', { class: 'helptip', role: 'tooltip', id: 'helptip' });
    document.body.append(tip);
  }
  clear(tip);
  tip.append(helpBody(entry));
  current = el;
  sticky = stay;
  if (el.hasAttribute('title')) { el.dataset.helpTitle = el.getAttribute('title'); el.removeAttribute('title'); }
  if (el.dataset.helpDesc === undefined) el.dataset.helpDesc = el.getAttribute('aria-describedby') || '';
  el.setAttribute('aria-describedby', 'helptip');
  tip.style.left = '0px'; tip.style.top = '0px';
  place(el);
  clearInterval(watch);
  watch = setInterval(() => { if (!current || !current.isConnected) hideTip(); }, 250);
}

function arm(el) {
  clearTimeout(hideTimer); hideTimer = 0;
  const base = tipsOn() ? helpFor(idOf(el)) : null;
  if (!base) return;
  if (el === current || el === pending) return;
  clearTimeout(timer);
  const at = ++seq;
  const fast = !base.slow && (tip || Date.now() - lastHidden < 400);
  if (fast) { pending = null; show(el); }
  else { pending = el; timer = setTimeout(() => {
    pending = null;
    if (at !== seq) return;
    // The thing under the pointer was drawn again meanwhile (a header, a list): the one that is there now speaks
    const now = el.isConnected ? el : targetOf(document.elementFromPoint(px, py));
    if (now && now.isConnected && helpFor(idOf(now))) show(now);
  }, base.slow ? 900 : 450); }
}

function leave() {
  clearTimeout(timer); timer = 0; pending = null; seq++;
  if (!tip || sticky) return;
  clearTimeout(hideTimer);
  hideTimer = setTimeout(hideTip, 160); // a pointer on its way to the next entry does not make the tip blink
}

// A tip is for a pointer that moved onto something. A window that opens under a pointer that rests (after a click on a search result)
// makes the browser say "pointer over" without any movement: that must not put a tip over the window, which would take the first Escape.
let over = null;
document.addEventListener('pointerover', (e) => {
  if (e.pointerType === 'touch') return;
  px = e.clientX; py = e.clientY;
  over = e.target;
});
document.addEventListener('pointermove', (e) => {
  if (e.pointerType === 'touch' || !over || over !== e.target) return;
  over = null;
  const el = targetOf(e.target);
  if (el) arm(el); else leave();
});
document.addEventListener('pointerout', (e) => {
  if (e.pointerType === 'touch') return;
  const to = targetOf(e.relatedTarget);
  if (to && to === targetOf(e.target)) return;
  if (!e.relatedTarget || !to) leave();
});
document.addEventListener('keydown', (e) => {
  // Only the keys that move the focus count: the Enter that chose a window in the search does not (the window puts the focus in its first field)
  if (/^(Tab|Arrow\w+|Home|End|PageUp|PageDown)$/.test(e.key)) lastKey = Date.now();
  if (e.key === 'Escape' && tip) {
    // Beside a menu or in a window the tip is the first thing Escape closes; elsewhere (a pointer resting over the sheet) Escape goes on to what it was meant for
    const mine = sticky || !current || current.closest('.menu, .modal') || current.contains(document.activeElement);
    hideTip();
    if (mine) { e.preventDefault(); e.stopImmediatePropagation(); }
    return;
  }
  if (tip && !/^(Tab|Arrow\w+|Shift|Home|End)$/.test(e.key)) hideTip();
}, true);
document.addEventListener('focusin', (e) => {
  const el = targetOf(e.target);
  if (!el) return;
  // Only when a key brought the focus here: not a window that puts it in its first field, not a click
  if (Date.now() - lastKey < 200 && Date.now() - lastTouch > 800) arm(el);
});
document.addEventListener('focusout', (e) => { if (targetOf(e.target) && !sticky) leave(); });
document.addEventListener('pointerdown', (e) => { if (e.pointerType !== 'touch' && !e.target.closest?.('.helptip')) hideTip(); }, true);
document.addEventListener('scroll', () => { if (!sticky) hideTip(); }, true);
window.addEventListener('blur', hideTip);

// Touch: a long press shows the tip and keeps it; the press is not also a click on the entry.
let press = null;
document.addEventListener('pointerdown', (e) => {
  if (e.pointerType !== 'touch') return;
  lastTouch = Date.now();
  if (sticky && !e.target.closest?.('.helptip')) hideTip();
  const el = targetOf(e.target);
  if (!el || !tipsOn()) return;
  const x = e.clientX, y = e.clientY;
  const t = setTimeout(() => {
    press = null;
    show(el, true);
    const eat = (ev) => { ev.preventDefault(); ev.stopPropagation(); };
    document.addEventListener('click', eat, { capture: true, once: true });
    setTimeout(() => document.removeEventListener('click', eat, true), 700);
  }, 550);
  press = { t, x, y };
}, true);
const stopPress = () => { if (press) { clearTimeout(press.t); press = null; } };
document.addEventListener('pointerup', stopPress, true);
document.addEventListener('pointercancel', stopPress, true);
document.addEventListener('pointermove', (e) => { if (press && Math.hypot(e.clientX - press.x, e.clientY - press.y) > 10) stopPress(); }, true);
document.addEventListener('contextmenu', (e) => { if (lastTouch && Date.now() - lastTouch < 900 && targetOf(e.target)) e.preventDefault(); }, true);

// ---- the "?" in the title of a window ---------------------------------------------------------

// A small button and, under the title, a card with the same words and picture. It stays until the button is pressed again, Escape
// is pressed or the window is closed. `id` is a key of HELP, or a function that says it when the button is pressed.
export function helpButton(win, id) {
  let card = null;
  const btn = h('button', { type: 'button', class: 'tbtn help-q', 'aria-label': 'What is this?', 'aria-expanded': 'false', title: 'What does this do?',
    onClick: () => toggle() }, '?');
  const close = () => { if (!card) return; card.remove(); card = null; btn.setAttribute('aria-expanded', 'false'); btn.removeAttribute('aria-controls'); };
  const open = () => {
    let entry = helpFor(typeof id === 'function' ? id() : id);
    if (!entry) return;
    if (win.code) entry = { ...entry, code: win.code };
    hideTip();
    card = h('div', { class: 'help-card', id: 'helpcard' + (++seq), role: 'region', 'aria-label': entry.name },
      helpBody(entry),
      h('button', { type: 'button', class: 'tbtn help-x', 'aria-label': 'Close this help', title: 'Close', onClick: () => { close(); btn.focus(); } }, '×'));
    win.body.prepend(card);
    btn.setAttribute('aria-expanded', 'true'); btn.setAttribute('aria-controls', card.id);
  };
  const toggle = () => { if (card) close(); else open(); };
  // Escape closes the card first; the window stays.
  const esc = (e) => { if (e.key === 'Escape' && card && !tip && win.el.isConnected && win.el.contains(document.activeElement || win.el)) { e.preventDefault(); e.stopImmediatePropagation(); close(); btn.focus(); } };
  window.addEventListener('keydown', esc, true); // the window is reached before the document, where the dialog listens
  win.cleanup.push(() => window.removeEventListener('keydown', esc, true));
  btn.refresh = () => { if (card) { close(); open(); } };
  return btn;
}

// What the attribute needs: the id of an entry that exists, else nothing (so that a missing tip is no empty box).
export const helpAttr = (id) => (HELP[id] ? { 'data-help': id } : {});
