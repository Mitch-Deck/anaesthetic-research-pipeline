// Router, state and event wiring.

import * as gh from './gh.js';
import * as model from './model.js';
import { parseReview, applyTicks, setFrontMatter } from './review.js';
import * as V from './views.js';

const $ = (sel, root) => (root || document).querySelector(sel);
const view = $('#view');
const savebar = $('#savebar');

const state = {
  derived: null,
  filter: 'all',
  query: '',
  topicFilters: { tier: 'all', ticked: false, oa: false, q: '' },
  sectionOpen: {},      // per review-section kind; all open by default
  currentTopic: null,   // { key, d, parsed }
  candidates: new Map(),
};

gh.setMutators({ applyTicks, setFrontMatter });

// ---------------------------------------------------------------- shell

function setBusy(msg) {
  view.innerHTML = `<div class="loading"><div class="spinner"></div><p>${V.esc(msg || 'Loading from GitHub…')}</p></div>`;
}
function showError(e, retry) {
  const msg = e && e.message ? e.message : String(e);
  view.innerHTML = `<section class="card error"><h2>Something went wrong</h2><p>${V.esc(msg)}</p>${retry ? '<button class="btn" id="retry">Try again</button>' : ''}</section>`;
  if (retry) $('#retry').addEventListener('click', retry);
}

function updateRate() {
  const el = $('#rate');
  if (!el) return;
  if (gh.rate.remaining == null) { el.textContent = ''; return; }
  el.textContent = `${gh.rate.remaining}`;
  el.title = `GitHub API calls left this hour: ${gh.rate.remaining} of ${gh.rate.limit}`;
  el.classList.toggle('low', gh.rate.remaining < 200);
}

let savedFlashTimer = null;
function updateSavebar() {
  const q = gh.queueState;
  if (!q.pending && !q.saving && !q.error) {
    if (q.lastSavedAt && Date.now() - q.lastSavedAt < 1500) {
      savebar.hidden = false; savebar.className = 'savebar ok';
      savebar.innerHTML = `<span>✓ Saved to GitHub${q.lastCommit ? ` · <a href="${V.esc(q.lastCommit)}" target="_blank" rel="noopener">commit ↗</a>` : ''}</span>`;
      clearTimeout(savedFlashTimer);
      savedFlashTimer = setTimeout(() => { if (!gh.queueState.pending && !gh.queueState.saving) savebar.hidden = true; }, 2500);
      return;
    }
    savebar.hidden = true; return;
  }
  savebar.hidden = false;
  if (q.error) {
    savebar.className = 'savebar err';
    savebar.innerHTML = `<span>Save failed: ${V.esc(q.error)}</span><button class="btn small" id="saveNow">Retry</button><button class="btn small ghost" id="discard">Discard</button>`;
  } else if (q.saving) {
    savebar.className = 'savebar';
    savebar.innerHTML = '<span><span class="spinner tiny"></span> Saving to GitHub…</span>';
  } else {
    savebar.className = 'savebar';
    savebar.innerHTML = `<span>${q.pending} unsaved change${q.pending === 1 ? '' : 's'}</span><button class="btn small" id="saveNow">Save now</button>`;
  }
  const s = $('#saveNow'); if (s) s.addEventListener('click', () => gh.flush());
  const d = $('#discard'); if (d) d.addEventListener('click', () => { gh.discardQueue(); route(); });
}

gh.events.addEventListener('rate', updateRate);
gh.events.addEventListener('queue', updateSavebar);
gh.events.addEventListener('saved', (ev) => {
  const { path, res } = ev.detail;
  if (res && res.text) {
    const key = model.updateReviewText(path, res.text, res.sha);
    if (key) {
      state.derived = null;
      // keep the open topic's parse in step without re-rendering under the user's thumb
      if (state.currentTopic && state.currentTopic.key === key) {
        state.currentTopic.parsed = parseReview(res.text);
        refreshTopicChips();
        const done = $('#doneReviewing');
        const rv = state.currentTopic.parsed.meta.reviewed;
        if (done && rv) { done.disabled = true; done.textContent = `✓ Reviewed ${V.fmtDate(rv)}`; }
      }
    }
  }
});
gh.events.addEventListener('auth', (ev) => { if (ev.detail.rejected) openTokenDialog('GitHub rejected the token. Paste a new one.'); });

window.addEventListener('beforeunload', (e) => { if (gh.hasPending()) { e.preventDefault(); e.returnValue = ''; } });
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden' && gh.hasPending()) gh.flush(); });

// ---------------------------------------------------------------- token dialog

const tokenDialog = $('#tokenDialog');
function openTokenDialog(msg) {
  $('#tokenHelp').innerHTML = V.viewTokenHelp();
  $('#tokenMsg').textContent = msg || '';
  $('#tokenInput').value = '';
  if (!tokenDialog.open) tokenDialog.showModal();
}
$('#tokenForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const t = $('#tokenInput').value.trim();
  if (!t) return;
  $('#tokenMsg').textContent = 'Checking…';
  try {
    const ok = await gh.validateToken(t);
    gh.setToken(t);
    tokenDialog.close();
    showNotice(ok.brain ? null : brainNotice());
    await reload({ force: true });
  } catch (err) {
    $('#tokenMsg').textContent = err.message || String(err);
  }
});

// notices (non-blocking, dismissable)
const notice = $('#notice');
function showNotice(html) {
  if (!html) { notice.hidden = true; notice.innerHTML = ''; return; }
  notice.hidden = false;
  notice.innerHTML = `<div class="notice-body">${html}</div><div class="notice-btns"><button class="btn small" id="recheck" type="button">Re-check</button><button class="btn small ghost" id="dismissNotice" type="button" aria-label="Dismiss">✕</button></div>`;
  $('#dismissNotice').addEventListener('click', () => showNotice(null));
  $('#recheck').addEventListener('click', recheckToken);
}
function brainNotice() {
  return `<strong>This token can't read Anaesthetic-Brain (Resources)</strong>, so SUMMARY.md, catalogue and extracted-text views are off. Everything else works. Fix without a new token: <a href="${V.TOKEN_LIST_URL}" target="_blank" rel="noopener">open your fine-grained tokens</a> → <em>Anaesthetic Research dashboard</em> → <em>Repository access</em> → add <code>Anaesthetic-Brain</code> → Save, then press Re-check.`;
}
async function recheckToken() {
  const b = $('#recheck'); if (b) { b.disabled = true; b.textContent = 'Checking…'; }
  try {
    const ok = await gh.validateToken(gh.getToken());
    if (ok.brain) { showNotice(null); await reload({ force: true }); }
    else { showNotice(brainNotice()); }
  } catch (e) {
    showNotice(`<strong>Token check failed:</strong> ${V.esc(e.message || String(e))}`);
  }
}

// settings
const settingsDialog = $('#settingsDialog');
$('#settings').addEventListener('click', () => {
  $('#settingsBody').innerHTML = `
    <p>Token: ${gh.getToken() ? '<strong>stored in this browser</strong>' : '<strong>none</strong>'} · API calls left: ${gh.rate.remaining == null ? '?' : gh.rate.remaining}</p>
    <div class="btns"><button class="btn" id="changeToken" type="button">Change token</button><button class="btn" id="recheckToken" type="button">Re-check token access</button><button class="btn ghost" id="forgetToken" type="button">Forget token</button><button class="btn ghost" id="clearCache" type="button">Clear cached data</button></div>
    <p class="muted small">Repos: ${Object.values(gh.REPOS).map((r) => `${r.owner}/${r.repo}@${r.branch}`).join(' · ')} · <a href="${V.TOKEN_LIST_URL}" target="_blank" rel="noopener">manage tokens on GitHub ↗</a></p>`;
  settingsDialog.showModal();
  $('#changeToken').addEventListener('click', () => { settingsDialog.close(); openTokenDialog(); });
  $('#recheckToken').addEventListener('click', async () => { settingsDialog.close(); showNotice('<strong>Checking token access…</strong>'); await recheckToken(); const w = model.current(); if (w && w.brain.ok && notice.hidden) showNotice('<strong>Token OK:</strong> both repos readable.'); });
  $('#forgetToken').addEventListener('click', () => { gh.clearToken(); settingsDialog.close(); openTokenDialog('Token forgotten.'); });
  $('#clearCache').addEventListener('click', async () => { await gh.clearCache(); settingsDialog.close(); await reload({ force: true }); });
});
$('#refresh').addEventListener('click', () => reload({ force: true }));

// ---------------------------------------------------------------- data

async function ensureWorld(opts) {
  const w = await model.loadWorld(opts || {});
  if (!state.derived || (opts && opts.force)) state.derived = model.deriveAll();
  return w;
}

async function reload(opts) {
  state.derived = null;
  state.currentTopic = null;
  await route(opts);
}

// ---------------------------------------------------------------- routing

function parseHash() {
  const h = (location.hash || '#/').replace(/^#/, '');
  const [path, qs] = h.split('?');
  const parts = path.split('/').filter(Boolean);
  const params = new URLSearchParams(qs || '');
  return { parts, params };
}

function setActiveNav(name) {
  document.querySelectorAll('nav a[data-nav]').forEach((a) => a.classList.toggle('on', a.dataset.nav === name));
}

async function route(opts) {
  if (!gh.getToken()) { view.innerHTML = '<section class="card"><h2>Connect to GitHub</h2><p>Paste a token to load your reviews.</p><button class="btn primary" id="connect">Connect</button></section>'; $('#connect').addEventListener('click', () => openTokenDialog()); openTokenDialog(); return; }
  const { parts, params } = parseHash();
  const page = parts[0] || '';
  window.scrollTo(0, 0);
  try {
    if (!page) { setActiveNav('home'); setBusy(); await ensureWorld(opts); renderHome(); return; }
    if (model.DOMAINS.includes(page)) { setActiveNav(page); setBusy(); await ensureWorld(opts); renderDomain(page, params); return; }
    if (page === 'list') { setActiveNav(''); setBusy(); await ensureWorld(opts); renderList(parts[1] || 'all', params); return; }
    if (page === 'topic') { setActiveNav(''); setBusy(); await ensureWorld(opts); await renderTopic(decodeURIComponent(parts[1] || '')); return; }
    location.hash = '#/';
  } catch (e) {
    if (e instanceof gh.AuthError) { openTokenDialog(e.message); return; }
    if (e instanceof gh.RateLimitError) { showError(new Error(`GitHub rate limit hit. Resets ${new Date(gh.rate.reset).toLocaleTimeString()}.`)); return; }
    console.error(e);
    showError(e, () => route({ force: true }));
  }
}
window.addEventListener('hashchange', () => route());

// ---------------------------------------------------------------- pages

function renderHome() {
  const world = model.current();
  if (!world.brain.ok && notice.hidden) showNotice(brainNotice());
  const stats = model.homeStats(state.derived);
  view.innerHTML = V.viewHome({ stats, next: model.nextUp(state.derived), feed: model.activityFeed(state.derived), world });
}

function wireFilters(rerender) {
  const q = $('#q');
  if (q) q.addEventListener('input', () => { state.query = q.value; rerender(true); });
  document.querySelectorAll('.fchip').forEach((b) => b.addEventListener('click', () => { state.filter = b.dataset.filter; rerender(); }));
}

function renderDomain(domain, params) {
  if (params.get('f')) state.filter = params.get('f');
  const draw = (keepFocus) => {
    const openAll = window.matchMedia('(min-width: 900px)').matches;
    view.innerHTML = V.viewDomain({ domain, derived: state.derived, filter: state.filter, query: state.query, openAll });
    wireFilters(draw);
    if (keepFocus) { const q = $('#q'); q.focus(); q.setSelectionRange(q.value.length, q.value.length); }
  };
  draw();
}

function renderList(filter, params) {
  state.filter = filter;
  const draw = (keepFocus) => {
    view.innerHTML = V.viewList({ filter: state.filter, derived: state.derived, query: state.query });
    wireFilters(draw);
    if (keepFocus) { const q = $('#q'); q.focus(); q.setSelectionRange(q.value.length, q.value.length); }
  };
  draw();
}

async function renderTopic(key) {
  const world = model.current();
  const t = world.topics.get(key);
  if (!t) { showError(new Error(`Unknown topic: ${key}`)); return; }
  let parsed = null;
  const review = await model.loadReview(key);
  if (review && review.text) parsed = parseReview(review.text);
  const d = model.deriveTopic(key);
  d.extractedNames = world.brain.extracted.get(t.folder) || new Set();
  state.currentTopic = { key, d, parsed };
  const [summaryMd, catalogue] = await Promise.all([
    d.hasSummary ? model.loadSummaryMd(t.folder).catch(() => null) : Promise.resolve(null),
    d.pdfs ? model.loadCatalogue().catch(() => null) : Promise.resolve(null),
  ]);
  state.currentTopic.summaryMd = summaryMd;
  state.currentTopic.catalogue = catalogue;
  drawTopic();
}

function drawTopic() {
  const { d, parsed, summaryMd, catalogue } = state.currentTopic;
  const pending = d.reviewPath ? gh.pendingFor(d.reviewPath) : null;
  view.innerHTML = V.viewTopic({ d, parsed, pending, filters: state.topicFilters, summaryMd, catalogue, sectionOpen: state.sectionOpen });
  if (!parsed) return;
  const label = d.topic.item;

  view.querySelectorAll('input[type=checkbox][data-id]').forEach((cb) => {
    cb.addEventListener('change', () => {
      const id = cb.dataset.id;
      gh.queueTick(d.reviewPath, label, id, cb.checked);
      cb.closest('.item').classList.toggle('on', cb.checked);
      let mark = cb.closest('.item').querySelector('.unsaved');
      if (!mark) { mark = document.createElement('span'); mark.className = 'chip sm unsaved'; mark.textContent = 'unsaved'; cb.closest('.item').querySelector('.item-foot').prepend(mark); }
      refreshTopicChips();
    });
  });
  const done = $('#doneReviewing');
  if (done) done.addEventListener('click', () => {
    const ts = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
    gh.queueFront(d.reviewPath, label, 'reviewed', ts);
    done.disabled = true; done.textContent = `✓ Reviewed ${V.fmtDate(ts)} — saving…`;
  });
  view.querySelectorAll('details.sec[data-kind]').forEach((el) => el.addEventListener('toggle', () => { state.sectionOpen[el.dataset.kind] = el.open; }));
  view.querySelectorAll('.abs-toggle').forEach((b) => b.addEventListener('click', (e) => {
    e.preventDefault();
    const box = view.querySelector(`.abs[data-id="${CSS.escape(b.dataset.id)}"]`);
    box.hidden = !box.hidden;
  }));
  view.querySelectorAll('.abs-full').forEach((b) => b.addEventListener('click', async (e) => {
    e.preventDefault(); e.stopPropagation();
    b.textContent = 'Loading…';
    try { await fillAbstracts(); } catch (err) { b.textContent = `Could not load: ${err.message}`; }
  }));
  // prevent label clicks on links/buttons from toggling the checkbox
  view.querySelectorAll('.item a, .item button').forEach((el) => el.addEventListener('click', (e) => e.stopPropagation()));

  const iq = $('#itemq'), ts = $('#tierSel'), to = $('#tickedOnly'), oa = $('#oaOnly');
  const redraw = () => { drawTopic(); };
  if (iq) iq.addEventListener('input', () => { state.topicFilters.q = iq.value; redraw(); const q = $('#itemq'); q.focus(); q.setSelectionRange(q.value.length, q.value.length); });
  if (ts) ts.addEventListener('change', () => { state.topicFilters.tier = ts.value; redraw(); });
  if (to) to.addEventListener('change', () => { state.topicFilters.ticked = to.checked; redraw(); });
  if (oa) oa.addEventListener('change', () => { state.topicFilters.oa = oa.checked; redraw(); });
  const copy = $('#copyManual');
  if (copy) copy.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(copy.dataset.text); copy.textContent = 'Copied'; setTimeout(() => { copy.textContent = 'Copy list'; }, 1500); }
    catch (e) { prompt('Copy the list:', copy.dataset.text); }
  });
}

function refreshTopicChips() {
  // section counts in headings: cheap to recompute by full redraw only when nothing is focused
  if (document.activeElement && document.activeElement.tagName === 'INPUT' && document.activeElement.type === 'search') return;
  const { d } = state.currentTopic;
  const pending = gh.pendingFor(d.reviewPath);
  view.querySelectorAll('.sec').forEach((sec) => {
    const boxes = [...sec.querySelectorAll('input[type=checkbox][data-id]')];
    const n = boxes.filter((b) => b.checked).length;
    const m = sec.querySelector('h2 .muted');
    if (m) m.textContent = `(${boxes.length}${n ? `, ${n} ticked` : ''})`;
  });
  void pending;
}

async function fillAbstracts() {
  const { key } = state.currentTopic;
  let cand = state.candidates.get(key);
  if (!cand) { cand = await model.loadCandidates(key); state.candidates.set(key, cand); }
  const byPmid = new Map((cand.results || []).map((r) => [r.pmid, r]));
  view.querySelectorAll('.abs').forEach((box) => {
    const r = byPmid.get(box.dataset.id);
    const p = box.querySelector('.abs-text');
    const b = box.querySelector('.abs-full');
    if (r) {
      p.textContent = r.abstract || r.abstract_snippet || 'No abstract on PubMed.';
      const extra = [];
      if (r.publication_types && r.publication_types.length) extra.push(r.publication_types.join(', '));
      if (r.mesh_terms && r.mesh_terms.length) extra.push('MeSH: ' + r.mesh_terms.slice(0, 8).join('; '));
      if (r.oa && r.oa.pdf_url) extra.push(`<a href="${V.esc(r.oa.pdf_url)}" target="_blank" rel="noopener">Open-access PDF ↗</a>`);
      if (b) { b.outerHTML = `<p class="muted small">${extra.join(' · ')}</p>`; }
    } else if (b) b.remove();
  });
}

// ---------------------------------------------------------------- boot

if ('serviceWorker' in navigator) { /* no SW: data is private and live; only the shell is static */ }
updateRate();
route();
