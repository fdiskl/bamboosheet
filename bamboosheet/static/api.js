// Transport layer: persistent multiplexed WebSocket RPC (when available) with transparent
// HTTP POST /api/<name> fallback. Reads go straight through; mutations are serialised in a queue
// so no request is lost or reordered.
const token = document.querySelector('meta[name="token"]')?.content ?? '';

export class ApiError extends Error {
  constructor(message, status, body) { super(message); this.status = status; this.body = body || {}; }
  get exists() { return !!this.body.exists; }
}

// ---- WebSocket RPC transport --------------------------------------------------------------

let ws = null;
let wsReady = false;
let wsNextId = 1;
let wsQueue = [];
const wsPending = new Map();
let wsReconnectTimer = 0;
let wsFailures = 0;
const wsEnc = typeof TextEncoder !== 'undefined' ? new TextEncoder() : null;
const wsDec = typeof TextDecoder !== 'undefined' ? new TextDecoder() : null;

function wsUrl() {
  if (typeof window.__BOOT_WS_URL === 'string' && window.__BOOT_WS_URL) return window.__BOOT_WS_URL;
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${location.host}/ws/${token}`;
}

function failWsPending(msg) {
  for (const [, p] of wsPending) p.reject(new ApiError(msg, 0, {}));
  wsPending.clear();
  for (const q of wsQueue) q.reject(new ApiError(msg, 0, {}));
  wsQueue = [];
}

function onWsMessage(ev) {
  let msg;
  try {
    const raw = typeof ev.data === 'string' ? ev.data : (wsDec ? wsDec.decode(ev.data) : '');
    msg = JSON.parse(raw);
  } catch { return; }
  if (!Array.isArray(msg) || msg.length < 3) return;
  const [id, ok, a, b] = msg;
  const entry = wsPending.get(id);
  if (!entry) return;
  wsPending.delete(id);
  if (ok) entry.resolve(a);
  else entry.reject(new ApiError((b && b.error) || `Server error (${a})`, a, b || {}));
}

function onWsOpen() {
  wsReady = true;
  wsFailures = 0;
  if (!wsQueue.length) return;
  const todo = wsQueue;
  wsQueue = [];
  for (const item of todo) {
    try { ws.send(wsEnc ? wsEnc.encode(item.frame) : item.frame); }
    catch { item.fallback(); }
  }
}

function onWsClose() {
  const wasOpen = wsReady;
  wsReady = false;
  ws = null;
  const queued = wsQueue;
  wsQueue = [];
  for (const item of queued) item.fallback();
  if (wasOpen && wsPending.size) failWsPending('Connection to BambooSheet closed.');
  clearTimeout(wsReconnectTimer);
  if (!wasOpen && ++wsFailures >= 3) return; // server does not support WS (e.g. Python fallback)
  const delay = wasOpen ? 500 : Math.min(4000, 1000 * wsFailures);
  wsReconnectTimer = setTimeout(initWs, delay);
}

function initWs() {
  if (ws || !token || typeof WebSocket === 'undefined') return;
  try {
    if (window.__BOOT_WS) {
      ws = window.__BOOT_WS;
      window.__BOOT_WS = null;
    } else {
      ws = new WebSocket(wsUrl());
    }
    ws.binaryType = 'arraybuffer';
    ws.addEventListener('message', onWsMessage);
    ws.addEventListener('open', onWsOpen);
    ws.addEventListener('close', onWsClose);
    ws.addEventListener('error', () => { /* close event handles fallback/reconnect */ });
    if (ws.readyState === WebSocket.OPEN) onWsOpen();
    else if (ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) onWsClose();
  } catch {
    ws = null;
    wsReady = false;
  }
}

initWs();

async function postHttp(name, init) {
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

function sendRpc(name, payload, keepalive = false) {
  if (keepalive) {
    return postHttp(name, { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), keepalive });
  }
  if (ws && wsReady && ws.readyState === WebSocket.OPEN) {
    return new Promise((resolve, reject) => {
      const id = wsNextId++;
      wsPending.set(id, { resolve, reject });
      try {
        const frame = JSON.stringify([id, name, payload]);
        ws.send(wsEnc ? wsEnc.encode(frame) : frame);
      } catch {
        wsPending.delete(id);
        postHttp(name, { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }).then(resolve, reject);
      }
    });
  }
  if (ws && ws.readyState === WebSocket.CONNECTING) {
    return new Promise((resolve, reject) => {
      const id = wsNextId++;
      const frame = JSON.stringify([id, name, payload]);
      const fallback = () => {
        wsPending.delete(id);
        postHttp(name, { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }).then(resolve, reject);
      };
      wsPending.set(id, { resolve, reject });
      wsQueue.push({ frame, fallback });
    });
  }
  return postHttp(name, { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
}

// The column lists the page already holds, by sheet, so that the engine need not send a 35,000 entry list again.
const held = new Map();   // sheet name -> { key, columns }
const byKey = new Map();  // columns_key -> columns (recent keys, so an in-flight read never misses)

// Optional viewport hint provider registered by ctx.js so mutations piggyback rows+profiles.
let viewHintFn = null;
export function setViewHintProvider(fn) { viewHintFn = fn; }

function rememberKey(key, columns) {
  byKey.delete(key);
  byKey.set(key, columns);
  if (byKey.size > 32) byKey.delete(byKey.keys().next().value);
}

function withKnown(name, body, withView = false) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return body;
  let out = body;
  const wantsKnown = withView || name === 'state';
  if (wantsKnown && held.size) {
    const known = {};
    for (const [n, h] of held) known[n] = h.key;
    out = { ...out, known };
  }
  if (withView && viewHintFn) {
    const vh = viewHintFn(name, body);
    if (vh) out = { ...out, _view: vh };
  }
  return out;
}

export function fillColumns(data) {
  if (!data || !Array.isArray(data.sheets)) return data;
  const live = new Set();
  for (const sh of data.sheets) {
    if (!sh || typeof sh.name !== 'string') continue;
    live.add(sh.name);
    if (sh.columns_key == null) { held.delete(sh.name); continue; }
    if (Array.isArray(sh.columns)) {
      for (const col of sh.columns) {
        if (col && col.label === undefined) col.label = col.name;
      }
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
  return sendRpc(name, withKnown(name, body, false), keepalive).then(fillColumns);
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
  const p = chain.then(() => sendRpc(name, withKnown(name, body, true), false).then(fillColumns));
  chain = p.then(() => {}, () => {});
  return p.finally(end);
}

// Raw file body, for dropping a file on the window.
export function upload(file, ask = false) {
  begin();
  const p = chain.then(() => postHttp('upload', { headers: { 'X-Filename': encodeURIComponent(file.name), 'Content-Type': 'application/octet-stream', ...(ask ? { 'X-Ask': '1' } : {}) }, body: file }));
  chain = p.then(() => {}, () => {});
  return p.finally(end);
}

// Resolves when every document-changing call sent so far has been answered.
export const whenIdle = () => chain;
