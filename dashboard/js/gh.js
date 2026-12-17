// GitHub REST client for the dashboard.
//
// Reads go through the git trees + blobs API: one recursive tree per repo per load
// (ETag → 304 when nothing changed), then blobs by sha. Blob shas are immutable, so
// blob bodies are cached permanently; a reload costs two tree requests plus only the
// blobs that actually changed. Writes go through the Contents API (PUT with the
// current sha) and are retried against fresh content on a conflict.

export const REPOS = {
  research: { owner: 'Mitch-Deck', repo: 'AnaesthetiC-Research-Assistant', branch: 'main' },
  brain: { owner: 'Mitch-Deck', repo: 'Anaesthetic-Brain', branch: 'master' },
};

const API = 'https://api.github.com';
const TOKEN_KEY = 'arad.token';
const CACHE_NAME = 'arad-v1';

export class GhError extends Error {
  constructor(message, status, body) { super(message); this.status = status; this.body = body; }
}
export class AuthError extends GhError {}
export class RateLimitError extends GhError {}
export class NotFoundError extends GhError {}
export class ConflictError extends GhError {}

// ---------------------------------------------------------------- events

export const events = new EventTarget();
function emit(type, detail) { events.dispatchEvent(new CustomEvent(type, { detail })); }

// ---------------------------------------------------------------- token

export function getToken() {
  try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
}
export function setToken(t) {
  try { localStorage.setItem(TOKEN_KEY, (t || '').trim()); } catch (e) { /* private mode */ }
  emit('auth', { hasToken: !!getToken() });
}
export function clearToken() {
  try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* ignore */ }
  emit('auth', { hasToken: false });
}

export async function validateToken(token) {
  const r = REPOS.research;
  const resp = await fetch(`${API}/repos/${r.owner}/${r.repo}`, { headers: headersFor(token) });
  if (resp.status === 401) throw new AuthError('Token rejected (401)', 401);
  if (resp.status === 404) throw new NotFoundError('Token cannot see the research repo (404) — check repository access', 404);
  if (!resp.ok) throw new GhError(`GitHub returned ${resp.status}`, resp.status);
  const brain = REPOS.brain;
  const b = await fetch(`${API}/repos/${brain.owner}/${brain.repo}`, { headers: headersFor(token) });
  return { research: true, brain: b.ok };
}

function headersFor(token, extra) {
  const h = {
    Accept: 'application/vnd.github+json',
    'X-GitHub-Api-Version': '2022-11-28',
    ...(extra || {}),
  };
  if (token) h.Authorization = `Bearer ${token}`;
  return h;
}

// ---------------------------------------------------------------- cache

const mem = new Map();
let cachePromise = null;
function withTimeout(p, ms, fallback) {
  return new Promise((resolve) => {
    const t = setTimeout(() => resolve(fallback), ms);
    p.then((v) => { clearTimeout(t); resolve(v); }, () => { clearTimeout(t); resolve(fallback); });
  });
}
function openCache() {
  if (cachePromise) return cachePromise;
  cachePromise = (async () => {
    try {
      if (typeof caches !== 'undefined' && caches.open) return await withTimeout(caches.open(CACHE_NAME), 3000, null);
    } catch (e) { /* fall through */ }
    return null;
  })();
  return cachePromise;
}
const cacheUrl = (key) => `https://cache.invalid/${encodeURIComponent(key)}`;

async function cacheGet(key) {
  if (mem.has(key)) return mem.get(key);
  const c = await openCache();
  if (!c) return null;
  try {
    const resp = await withTimeout(c.match(cacheUrl(key)), 3000, null);
    if (!resp) return null;
    const entry = { etag: resp.headers.get('x-etag') || '', body: await resp.text() };
    mem.set(key, entry);
    return entry;
  } catch (e) { return null; }
}
// Memory first; the persistent write is best-effort and never awaited by callers.
function cachePut(key, etag, body) {
  const entry = { etag: etag || '', body };
  mem.set(key, entry);
  openCache().then((c) => {
    if (!c) return;
    return c.put(cacheUrl(key), new Response(body, { headers: { 'x-etag': etag || '', 'content-type': 'text/plain' } }));
  }).catch(() => { /* quota / private mode — memory copy still works */ });
}
export async function clearCache() {
  mem.clear();
  try { if (typeof caches !== 'undefined') await caches.delete(CACHE_NAME); } catch (e) { /* ignore */ }
  cachePromise = null;
}

// ---------------------------------------------------------------- requests

export const rate = { remaining: null, limit: null, reset: null };

function noteRate(resp) {
  const rem = resp.headers.get('x-ratelimit-remaining');
  if (rem !== null) {
    rate.remaining = Number(rem);
    rate.limit = Number(resp.headers.get('x-ratelimit-limit'));
    rate.reset = Number(resp.headers.get('x-ratelimit-reset')) * 1000;
    emit('rate', { ...rate });
  }
}

async function raise(resp) {
  let body = null;
  try { body = await resp.json(); } catch (e) { /* no body */ }
  const msg = (body && body.message) || `GitHub returned ${resp.status}`;
  if (resp.status === 401) { emit('auth', { hasToken: !!getToken(), rejected: true }); throw new AuthError(msg, 401, body); }
  if (resp.status === 403 && resp.headers.get('x-ratelimit-remaining') === '0') throw new RateLimitError(msg, 403, body);
  if (resp.status === 404) throw new NotFoundError(msg, 404, body);
  if (resp.status === 409 || resp.status === 422) throw new ConflictError(msg, resp.status, body);
  throw new GhError(msg, resp.status, body);
}

// GET with ETag revalidation. Returns parsed JSON.
async function getJsonCached(path, { permanent = false } = {}) {
  const key = path;
  const cached = await cacheGet(key);
  if (cached && permanent) return JSON.parse(cached.body);
  const headers = headersFor(getToken());
  if (cached && cached.etag) headers['If-None-Match'] = cached.etag;
  const resp = await fetch(`${API}${path}`, { headers });
  noteRate(resp);
  if (resp.status === 304 && cached) return JSON.parse(cached.body);
  if (!resp.ok) await raise(resp);
  const text = await resp.text();
  cachePut(key, resp.headers.get('etag'), text);
  return JSON.parse(text);
}

async function getJson(path, accept) {
  const resp = await fetch(`${API}${path}`, { headers: headersFor(getToken(), accept ? { Accept: accept } : null) });
  noteRate(resp);
  if (!resp.ok) await raise(resp);
  return resp.json();
}

// ---------------------------------------------------------------- trees + blobs

const trees = {};  // repoKey → { map: Map<path, {sha,size,type}>, sha, truncated }

function repoBase(repoKey) {
  const r = REPOS[repoKey];
  return `/repos/${r.owner}/${r.repo}`;
}

export async function getTree(repoKey, { force = false } = {}) {
  if (trees[repoKey] && !force) return trees[repoKey];
  const r = REPOS[repoKey];
  const data = await getJsonCached(`${repoBase(repoKey)}/git/trees/${encodeURIComponent(r.branch)}?recursive=1`);
  const map = new Map();
  for (const e of data.tree || []) map.set(e.path, { sha: e.sha, size: e.size, type: e.type });
  trees[repoKey] = { map, sha: data.sha, truncated: !!data.truncated };
  return trees[repoKey];
}

export function forgetTrees() { for (const k of Object.keys(trees)) delete trees[k]; }

export function treeHas(repoKey, path) {
  const t = trees[repoKey];
  return !!(t && t.map.has(path));
}

export function treePaths(repoKey, prefix) {
  const t = trees[repoKey];
  if (!t) return [];
  const out = [];
  for (const p of t.map.keys()) if (p.startsWith(prefix)) out.push(p);
  return out;
}

function b64ToText(b64) {
  const bin = atob(b64.replace(/\n/g, ''));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new TextDecoder('utf-8').decode(bytes);
}

export function textToB64(text) {
  const bytes = new TextEncoder().encode(text);
  let bin = '';
  const CHUNK = 0x8000;
  for (let i = 0; i < bytes.length; i += CHUNK) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
  return btoa(bin);
}

export async function getBlobText(repoKey, sha) {
  const key = `blob:${repoKey}:${sha}`;
  const cached = await cacheGet(key);
  if (cached) return cached.body;
  const data = await getJson(`${repoBase(repoKey)}/git/blobs/${sha}`);
  const text = data.encoding === 'base64' ? b64ToText(data.content) : (data.content || '');
  cachePut(key, '', text);
  return text;
}

// File metadata (sha) straight from the Contents API — used for conflicts and truncated trees.
async function getFileSha(repoKey, path) {
  const r = REPOS[repoKey];
  const data = await getJson(`${repoBase(repoKey)}/contents/${encodePath(path)}?ref=${encodeURIComponent(r.branch)}`,
    'application/vnd.github.object+json');
  return data.sha;
}

export async function getText(repoKey, path) {
  const t = await getTree(repoKey);
  let entry = t.map.get(path);
  if (!entry) {
    if (!t.truncated) throw new NotFoundError(`${path} not in ${repoKey}`, 404);
    entry = { sha: await getFileSha(repoKey, path) };
  }
  return getBlobText(repoKey, entry.sha);
}

export async function getTextIfExists(repoKey, path) {
  try { return await getText(repoKey, path); } catch (e) { if (e instanceof NotFoundError) return null; throw e; }
}

export async function getJsonFile(repoKey, path) { return JSON.parse(await getText(repoKey, path)); }

export async function getJsonl(repoKey, path) {
  const text = await getText(repoKey, path);
  const out = [];
  for (const line of text.split('\n')) {
    const s = line.trim();
    if (s) out.push(JSON.parse(s));
  }
  return out;
}

export function fileSha(repoKey, path) {
  const t = trees[repoKey];
  const e = t && t.map.get(path);
  return e ? e.sha : null;
}

export function encodePath(path) { return path.split('/').map(encodeURIComponent).join('/'); }

export function htmlUrl(repoKey, path) {
  const r = REPOS[repoKey];
  return `https://github.com/${r.owner}/${r.repo}/blob/${r.branch}/${encodePath(path)}`;
}

// ---------------------------------------------------------------- writes

// mutate(text) → newText | null. Retries with fresh content on a sha conflict so the
// mutation is always applied to the current file (mutations must re-match by id).
export async function writeFile(repoKey, path, mutate, message, { attempts = 3 } = {}) {
  const r = REPOS[repoKey];
  let sha = fileSha(repoKey, path);
  let lastErr = null;
  for (let i = 0; i < attempts; i++) {
    if (!sha) sha = await getFileSha(repoKey, path);
    const text = await getBlobText(repoKey, sha);
    const next = mutate(text);
    if (next == null || next === text) return { noop: true, sha, text };
    const resp = await fetch(`${API}${repoBase(repoKey)}/contents/${encodePath(path)}`, {
      method: 'PUT',
      headers: headersFor(getToken(), { 'Content-Type': 'application/json' }),
      body: JSON.stringify({ message, content: textToB64(next), sha, branch: r.branch }),
    });
    noteRate(resp);
    if (resp.status === 409 || resp.status === 422) {
      lastErr = new ConflictError(`Conflict writing ${path}`, resp.status);
      sha = await getFileSha(repoKey, path);
      continue;
    }
    if (!resp.ok) await raise(resp);
    const data = await resp.json();
    const newSha = data.content && data.content.sha;
    const t = trees[repoKey];
    if (t && newSha) t.map.set(path, { sha: newSha, size: next.length, type: 'blob' });
    if (newSha) cachePut(`blob:${repoKey}:${newSha}`, '', next);
    return { noop: false, sha: newSha, text: next, commit: data.commit && data.commit.html_url };
  }
  throw lastErr || new ConflictError(`Could not write ${path}`, 409);
}

// ---------------------------------------------------------------- write queue

// Pending edits per review path, batched into one commit per file.
const queue = new Map();  // path → { ticks: {id: bool}, front: {key: value}, label }
let timer = null;
let flushing = null;
export const queueState = { pending: 0, saving: false, error: null, lastCommit: null };

function queueChanged() {
  queueState.pending = [...queue.values()].reduce((n, q) => n + Object.keys(q.ticks).length + Object.keys(q.front).length, 0);
  emit('queue', { ...queueState });
}

function entryFor(path, label) {
  if (!queue.has(path)) queue.set(path, { ticks: {}, front: {}, label });
  return queue.get(path);
}

export const SAVE_DELAY_MS = 6000;   // ticks within this window share one commit

export function queueTick(path, label, id, checked, delayMs = SAVE_DELAY_MS) {
  entryFor(path, label).ticks[id] = checked;
  queueChanged();
  scheduleFlush(delayMs);
}

export function queueFront(path, label, key, value, delayMs = 1500) {
  entryFor(path, label).front[key] = value;
  queueChanged();
  scheduleFlush(delayMs);
}

export function hasPending(path) {
  if (path === undefined) return queue.size > 0;
  return queue.has(path);
}

export function pendingFor(path) { return queue.get(path) || null; }

function scheduleFlush(delayMs) {
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => { timer = null; flush().catch(() => {}); }, delayMs);
}

// mutators is supplied by app.js: { applyTicks(text, ticks), setFrontMatter(text, fields) }
let mutators = null;
export function setMutators(m) { mutators = m; }

export async function flush() {
  if (flushing) return flushing;
  if (timer) { clearTimeout(timer); timer = null; }
  if (!queue.size || !mutators) return null;
  flushing = (async () => {
    queueState.saving = true; queueState.error = null; emit('queue', { ...queueState });
    const results = [];
    // watchdog: whatever happens, the UI never shows "saving" for more than 30 s
    const watchdog = setTimeout(() => {
      if (queueState.saving) { queueState.saving = false; queueState.error = 'Save timed out — check your connection and retry'; queueChanged(); }
    }, 30000);
    try {
    for (const [path, q] of [...queue.entries()]) {
      const ticks = { ...q.ticks }, front = { ...q.front };
      const on = Object.values(ticks).filter(Boolean).length;
      const off = Object.values(ticks).length - on;
      const parts = [];
      if (on) parts.push(`tick ${on}`);
      if (off) parts.push(`untick ${off}`);
      if (front.reviewed) parts.push('reviewed');
      const message = `dashboard: ${q.label} — ${parts.join(', ') || 'edit'}`;
      try {
        const res = await writeFile('research', path, (text) => {
          let t = text;
          if (Object.keys(ticks).length) t = mutators.applyTicks(t, ticks);
          if (Object.keys(front).length) t = mutators.setFrontMatter(t, front);
          return t;
        }, message);
        // drop only what we just wrote; edits queued meanwhile stay
        const cur = queue.get(path);
        if (cur) {
          for (const [id, v] of Object.entries(ticks)) if (cur.ticks[id] === v) delete cur.ticks[id];
          for (const [k, v] of Object.entries(front)) if (cur.front[k] === v) delete cur.front[k];
          if (!Object.keys(cur.ticks).length && !Object.keys(cur.front).length) queue.delete(path);
        }
        queueState.lastCommit = res.commit || null;
        queueState.lastSavedAt = Date.now();
        results.push({ path, ok: true, res });
        try { emit('saved', { path, res }); } catch (e) { /* a listener failing must not stall the queue */ }
      } catch (e) {
        queueState.error = e.message || String(e);
        results.push({ path, ok: false, error: e });
        emit('save-error', { path, error: e });
      }
    }
    } finally {
      clearTimeout(watchdog);
      queueState.saving = false;
      queueChanged();
    }
    return results;
  })();
  try { return await flushing; } finally { flushing = null; }
}

export function discardQueue() { queue.clear(); if (timer) { clearTimeout(timer); timer = null; } queueChanged(); }
