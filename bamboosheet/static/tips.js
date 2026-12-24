// One tooltip in our own style for every button that has a shortcut: the action, the keys as key caps and, when there
// is one, a short explanation. Shown after about 400 ms, at once when moving on to the next button; never over the button;
// gone on click, scroll, Escape and when the pointer leaves. Not on touch. The native title is taken off where ours is shown.
import { h } from './util.js';
import { byId, caps } from './shortcuts.js';

let tip = null, timer = 0, last = 0, current = null;
const KEYISH = /\b(Ctrl|Alt|Shift|Esc|Enter|F\d+|Tab|Delete)\b|[+]|^\?$/;

function describe(el) {
  const id = el.dataset.sc;
  if (id && byId.has(id)) { const s = byId.get(id); return { name: el.dataset.tipName || s.name, keys: s.keys.filter((k) => !/click|type|code box/.test(k)), text: el.dataset.tipText || '' }; }
  if (el.closest('.modal-foot') && el.matches('button')) {
    if (el.classList.contains('primary') && !el.disabled) return { name: el.textContent.trim(), keys: ['Enter'], text: '' };
    if (/^(Cancel|Close)$/.test(el.textContent.trim())) return { name: el.textContent.trim(), keys: ['Esc'], text: '' };
  }
  const t = el.dataset.tipTitle ?? el.getAttribute('title');
  const m = t && /^(.*?)\s*\(([^()]+)\)$/.exec(t);
  if (m && KEYISH.test(m[2])) return { name: m[1], keys: m[2].split(/\s*,\s*|\s+or\s+/).filter(Boolean), text: '' };
  return null;
}

function target(node) {
  const el = node instanceof Element ? node.closest('button, [role=button], [data-sc], .tl-dot, .tab, .sbtn') : null;
  return el && !el.closest('.keytip') ? el : null;
}

function hide() {
  clearTimeout(timer); timer = 0;
  if (tip) { tip.remove(); tip = null; last = Date.now(); }
  if (current?.dataset.tipTitle != null) { current.setAttribute('title', current.dataset.tipTitle); delete current.dataset.tipTitle; }
  current = null;
}

function show(el) {
  const d = describe(el);
  if (!d || !d.keys.length) return;
  const t = el.getAttribute('title');
  if (t != null) { el.dataset.tipTitle = t; el.removeAttribute('title'); } // never two tooltips
  if (d.keys.length && !el.hasAttribute('aria-keyshortcuts')) el.setAttribute('aria-keyshortcuts', d.keys[0].replace(/Arrows|Just type/, '').replace(/\s/g, ''));
  tip = h('div', { class: 'keytip', role: 'tooltip' },
    h('span', { class: 'kt-name', text: d.name }),
    h('span', { class: 'kt-keys' }, ...d.keys.flatMap((k, i) => [i ? h('span', { class: 'kor', text: 'or' }) : null, caps(k)])),
    d.text ? h('div', { class: 'kt-text', text: d.text }) : null);
  document.body.append(tip);
  const r = el.getBoundingClientRect(), w = tip.offsetWidth, ht = tip.offsetHeight;
  let top = r.bottom + 6;
  if (top + ht > innerHeight - 4) top = Math.max(4, r.top - ht - 6);
  tip.style.left = Math.max(4, Math.min(innerWidth - w - 4, r.left + r.width / 2 - w / 2)) + 'px';
  tip.style.top = top + 'px';
  current = el;
}

function arm(node, e) {
  if (e?.pointerType === 'touch') return;
  const el = target(node);
  if (!el || el === current) return;
  hide();
  if (!describe(el)) return;
  const wait = Date.now() - last < 350 ? 0 : 400;
  timer = setTimeout(() => show(el), wait);
  current = null;
}

document.addEventListener('pointerover', (e) => arm(e.target, e));
document.addEventListener('pointerout', (e) => { if (!e.relatedTarget || !target(e.relatedTarget)) hide(); });
document.addEventListener('focusin', (e) => { if (e.target.matches?.(':focus-visible')) arm(e.target); });
document.addEventListener('focusout', hide);
document.addEventListener('pointerdown', hide, true);
document.addEventListener('scroll', hide, true);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hide(); else if (tip) hide(); }, true);
