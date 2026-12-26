// HTTP layer. Reads go straight through; anything that changes the document is serialised in a queue
// so that no request is lost or reordered.
const token = document.querySelector('meta[name="token"]')?.content ?? '';

export class ApiError extends Error {
  constructor(message, status, body) { super(message); this.status = status; this.body = body || {}; }
  get exists() { return !!this.body.exists; }
}

async function post(name, init) {
  let res;
  try {
    res = await fetch('/api/' + name, { method: 'POST', ...init, headers: { 'X-Token': token, ...init.headers } });
  } catch (e) {
    throw new ApiError('Cannot reach BambooSheet. Is it still running?', 0, {});
  }
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) throw new ApiError((data && data.error) || `Server error (${res.status})`, res.status, data);
  return data;
}

// The column lists the page already holds, by sheet, so that the engine need not send a 35,000 entry list again.
const held = new Map();   // sheet name -> { key, columns }
const byKey = new Map();  // columns_key -> columns (recent keys, so an in-flight read never misses)

function rememberKey(key, columns) {
  byKey.delete(key);
  byKey.set(key, columns);
  if (byKey.size > 32) byKey.delete(byKey.keys().next().value);
}

function withKnown(body) {
  if (!held.size || !body || typeof body !== 'object' || Array.isArray(body)) return body;
  const known = {};
  for (const [n, h] of held) known[n] = h.key;
  return { ...body, known };
}

function fillColumns(data) {
  if (!data || !Array.isArray(data.sheets)) return data;
  const live = new Set();
  for (const sh of data.sheets) {
    if (!sh || typeof sh.name !== 'string') continue;
    live.add(sh.name);
    if (sh.columns_key == null) { held.delete(sh.name); continue; }
    if (Array.isArray(sh.columns)) {
      held.set(sh.name, { key: sh.columns_key, columns: sh.columns });
      rememberKey(sh.columns_key, sh.columns);
    } else {
      const h = held.get(sh.name);
      if (h && h.key === sh.columns_key) sh.columns = h.columns;
      else if (byKey.has(sh.columns_key)) sh.columns = byKey.get(sh.columns_key);
    }
  }
  for (const n of [...held.keys()]) if (!live.has(n)) held.delete(n);
  return data;
}

export function call(name, body = {}, keepalive = false) {
  return post(name, { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(withKnown(body)), keepalive }).then(fillColumns);
}

let chain = Promise.resolve();
let pending = 0;
let busyTimer = null;
let busyListener = null;
export const busy = () => pending > 0;
export function onBusy(fn) { busyListener = fn; }

function begin() {
  if (pending++ === 0) busyTimer = setTimeout(() => busyListener?.(true), 700);
}
function end() {
  if (--pending === 0) { clearTimeout(busyTimer); busyListener?.(false); }
}

export function mutate(name, body) {
  begin();
  const p = chain.then(() => call(name, body));
  chain = p.then(() => {}, () => {});
  return p.finally(end);
}

// Raw file body, for dropping a file on the window.
export function upload(file, ask = false) {
  begin();
  const p = chain.then(() => post('upload', { headers: { 'X-Filename': encodeURIComponent(file.name), 'Content-Type': 'application/octet-stream', ...(ask ? { 'X-Ask': '1' } : {}) }, body: file }));
  chain = p.then(() => {}, () => {});
  return p.finally(end);
}

// Resolves when every document-changing call sent so far has been answered.
export const whenIdle = () => chain;
