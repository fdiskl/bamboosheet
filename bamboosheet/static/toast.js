import { h, icon } from './util.js';

let host;
let errorEl = null;
function ensure() {
  if (!host) { host = h('div', { class: 'toasts', role: 'status', 'aria-live': 'polite' }); document.body.append(host); }
  return host;
}

// Errors stay until dismissed or until the next success.
export function error(message) {
  clearError();
  const el = h('div', { class: 'toast error', role: 'alert' },
    h('span', { class: 'msg', text: message }),
    h('button', { class: 'tbtn', title: 'Dismiss', 'aria-label': 'Dismiss', onClick: () => { el.remove(); if (errorEl === el) errorEl = null; } }, icon('close', 12)));
  errorEl = el;
  ensure().append(el);
}

export function clearError() { if (errorEl) { errorEl.remove(); errorEl = null; } }

// One at a time: a new message takes the place of the one before (ten Undos in a row are one line that changes, not ten lines).
let infoEl = null;
export function info(message, ms = 4000, action) {
  infoEl?.remove();
  const el = h('div', { class: 'toast' }, h('span', { class: 'msg', text: message }));
  for (const a of [].concat(action || [])) el.append(h('button', { class: 'tbtn txt act', onClick: () => { el.remove(); a.run(); } }, a.label));
  infoEl = el;
  ensure().append(el);
  setTimeout(() => { el.remove(); if (infoEl === el) infoEl = null; }, ms);
}

// A warning about something that was not done. A line of its own: neither a message nor the line about a step replaces it.
export function warn(message, ms = 10000) {
  const el = h('div', { class: 'fx-toast warn', role: 'alert' }, h('span', { class: 'msg', text: message }));
  ensure().append(el);
  setTimeout(() => el.remove(), ms);
}

// A quiet line about what a step did. Not a toast: it never asks for anything, and it stands out only when `warn` is set.
let fx = null;
export function effect(text, warn = false, ms = 6000) {
  if (!text) return;
  fx?.remove();
  fx = h('div', { class: 'fx-toast' + (warn ? ' warn' : ''), role: warn ? 'alert' : 'status' }, h('span', { class: 'msg', text }));
  ensure().append(fx);
  const mine = fx;
  setTimeout(() => { mine.remove(); if (fx === mine) fx = null; }, warn ? ms * 2 : ms);
}
