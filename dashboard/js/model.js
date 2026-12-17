// Loads the pipeline's tracked state through the GitHub API and joins it into one
// picture per topic. Sources (research repo): state/workbook_snapshot.json (all topics),
// state/progress.json, state/selections.jsonl (the download ledger),
// state/library_snapshot.json (what is on disk in Resources), reviews/**.md.
// Resources repo: the tree (SUMMARY.md, extracted/ mirror) and catalogue/catalogue.json.

import * as gh from './gh.js';
import { reviewSummary, topicKey } from './review.js';

export const DOMAINS = ['conditions', 'complications', 'procedures'];   // domain_priority order
export const DOMAIN_FOLDERS = { conditions: 'Medical Conditions', procedures: 'Surgical Procedures', complications: 'Complications' };
export const DOMAIN_LABELS = { conditions: 'Medical conditions', complications: 'Complications', procedures: 'Surgical procedures' };
export const DOMAIN_NOUNS = { conditions: 'condition', procedures: 'procedure', complications: 'complication' };
export const LIBRARY_SUBDIR = 'Medical Research';

export const STATUS_ORDER = ['pending', 'searched', 'reviewed', 'collected', 'downloading', 'downloaded', 'skipped', 'error'];
export const STATUS_LABELS = {
  pending: 'Not searched', searched: 'Awaiting your review', reviewed: 'Reviewed', collected: 'Ticks collected',
  downloading: 'Downloading', downloaded: 'Downloaded', skipped: 'Skipped', error: 'Error',
};

const REVIEW_PATH_RE = /^reviews\/(conditions|procedures|complications)\/([^/]+)\/([^/]+)\.md$/;
const SUMMARY_RE = /^Medical Research\/([^/]+)\/([^/]+)\/([^/]+)\/SUMMARY\.md$/;
const EXTRACTED_RE = /^extracted\/Medical Research\/([^/]+)\/([^/]+)\/([^/]+)\/([^/]+)\.md$/;

export function folderFor(t) {
  return `${LIBRARY_SUBDIR}/${DOMAIN_FOLDERS[t.domain]}/${t.category}/${t.item}`;
}

let world = null;
export function current() { return world; }

// ---------------------------------------------------------------- loading

export async function loadWorld({ force = false } = {}) {
  if (world && !force) return world;
  if (force) gh.forgetTrees();

  const [research, brainTree] = await Promise.all([
    gh.getTree('research'),
    gh.getTree('brain').catch((e) => ({ map: new Map(), error: e })),
  ]);

  const [snapshot, progress, ledger, library] = await Promise.all([
    gh.getJsonFile('research', 'state/workbook_snapshot.json'),
    gh.getJsonFile('research', 'state/progress.json').catch(() => ({ topics: {} })),
    gh.getJsonl('research', 'state/selections.jsonl').catch(() => []),
    gh.getJsonFile('research', 'state/library_snapshot.json').catch(() => null),
  ]);

  // topics
  const topics = new Map();
  for (const [key, t] of Object.entries(snapshot.topics || {})) {
    topics.set(key, { key, ...t, aliases: t.aliases || [], folder: folderFor(t) });
  }
  const byFolder = new Map();
  const byNormFolder = new Map();
  for (const t of topics.values()) {
    byFolder.set(t.folder, t);
    byNormFolder.set(normFolder(t.folder), t);
  }

  // reviews on disk (path → key)
  const reviewPaths = new Map();
  for (const p of research.map.keys()) {
    const m = REVIEW_PATH_RE.exec(p);
    if (m) reviewPaths.set(topicKey(m[1], m[2], m[3]), { path: p, domain: m[1], category: m[2], item: m[3], sha: research.map.get(p).sha });
  }

  // ledger by folder
  const ledgerByFolder = new Map();
  for (const r of ledger) {
    const f = (r.target || {}).folder || '';
    if (!ledgerByFolder.has(f)) ledgerByFolder.set(f, []);
    ledgerByFolder.get(f).push(r);
  }

  // Resources tree facts
  const summaries = new Set();
  const extracted = new Map();
  for (const p of brainTree.map.keys()) {
    let m = SUMMARY_RE.exec(p);
    if (m) { summaries.add(`${LIBRARY_SUBDIR}/${m[1]}/${m[2]}/${m[3]}`); continue; }
    m = EXTRACTED_RE.exec(p);
    if (m) {
      const f = `${LIBRARY_SUBDIR}/${m[1]}/${m[2]}/${m[3]}`;
      if (!extracted.has(f)) extracted.set(f, new Set());
      extracted.get(f).add(`${m[4]}.pdf`);
    }
  }

  world = {
    loadedAt: new Date(),
    topics, byFolder, byNormFolder, progress: progress.topics || {}, ledger, ledgerByFolder,
    library: library && library.folders ? library : null, libraryTotals: library && library.totals ? library.totals : null,
    reviewPaths, reviews: new Map(),   // key → { path, sha, text, summary }
    brain: { ok: !brainTree.error, error: brainTree.error || null, summaries, extracted },
    catalogue: null,
  };

  // Reviews whose tick state matters for the counts: topics not yet collected.
  const wanted = [];
  for (const [key, rp] of reviewPaths) {
    const st = (world.progress[key] || {}).status;
    if (!st || st === 'searched' || st === 'reviewed') wanted.push([key, rp]);
  }
  await Promise.all(wanted.map(async ([key, rp]) => {
    try { await loadReview(key); } catch (e) { world.reviews.set(key, { ...rp, error: e }); }
  }));
  return world;
}

function normFolder(f) {
  return f.toLowerCase().replace(/&/g, 'and').replace(/[^a-z0-9/]+/g, ' ').replace(/\s+/g, ' ').trim();
}

export async function loadReview(key, { force = false } = {}) {
  const rp = world.reviewPaths.get(key);
  if (!rp) return null;
  const have = world.reviews.get(key);
  const sha = gh.fileSha('research', rp.path) || rp.sha;
  if (have && have.text && have.sha === sha && !force) return have;
  const text = await gh.getText('research', rp.path);
  const entry = { ...rp, sha, text, summary: reviewSummary(text) };
  world.reviews.set(key, entry);
  return entry;
}

// After a successful write from the queue: keep the in-memory copy current.
export function updateReviewText(path, text, sha) {
  for (const [key, rp] of world.reviewPaths) {
    if (rp.path === path) {
      world.reviews.set(key, { ...rp, sha: sha || rp.sha, text, summary: reviewSummary(text) });
      return key;
    }
  }
  return null;
}

export async function loadCatalogue() {
  if (world.catalogue) return world.catalogue;
  try {
    const entries = await gh.getJsonFile('brain', 'catalogue/catalogue.json');
    const list = Array.isArray(entries) ? entries : (entries.entries || entries.documents || []);
    const byBasename = new Map();
    for (const e of list) {
      const p = e.path || '';
      const base = p.split('/').pop();
      if (base) byBasename.set(base, e);
    }
    world.catalogue = { list, byBasename };
  } catch (e) {
    world.catalogue = { list: [], byBasename: new Map(), error: e };
  }
  return world.catalogue;
}

export async function loadCandidates(key) {
  const t = world.topics.get(key);
  const rp = world.reviewPaths.get(key);
  const rel = (rp && world.reviews.get(key) && world.reviews.get(key).summary.meta.candidates)
    || (t ? `runs/${t.domain}/${t.category}/${t.item}/candidates.json` : null);
  if (!rel) return null;
  return gh.getJsonFile('research', rel);
}

export async function loadSummaryMd(folder) {
  if (!world.brain.summaries.has(folder)) return null;
  return gh.getTextIfExists('brain', `${folder}/SUMMARY.md`);
}

// ---------------------------------------------------------------- per-topic derivation

export function libraryFolder(folder) {
  if (!world.library) return null;
  return world.library.folders[folder] || null;
}

const HAVE = new Set(['downloaded', 'filed']);
const WANT = new Set(['pending', 'manual', 'downloaded', 'filed']);
// 'unavailable' = the user confirmed the article cannot be obtained (download unavailable);
// it is neither wanted nor had, so it never holds a topic in 'downloading'.

export function deriveTopic(key) {
  const t = world.topics.get(key);
  if (!t) return null;
  const prog = world.progress[key] || null;
  const review = world.reviews.get(key) || null;
  const rp = world.reviewPaths.get(key) || null;
  const rows = (world.ledgerByFolder.get(t.folder) || []).filter((r) => r.status !== 'skipped');
  const lib = libraryFolder(t.folder);
  const onDisk = new Set(lib ? lib.pdfs.map((p) => p.name) : []);
  const meta = review && review.summary ? review.summary.meta : {};

  const ticked = new Set(review && review.summary ? review.summary.tickedPmids : []);
  const rowByPmid = new Map(rows.map((r) => [r.pmid, r]));
  const wanted = new Set([...ticked]);
  for (const r of rows) if (WANT.has(r.status)) wanted.add(r.pmid);
  for (const r of rows) if (r.status === 'unavailable') wanted.delete(r.pmid);
  const have = new Set();
  for (const p of wanted) {
    const r = rowByPmid.get(p);
    if (r && (HAVE.has(r.status) || onDisk.has((r.target || {}).filename))) have.add(p);
  }
  const manual = rows.filter((r) => r.status === 'manual').length;
  const unavailable = rows.filter((r) => r.status === 'unavailable').length;
  const pendingRows = rows.filter((r) => r.status === 'pending').length;
  const tickedNotInLedger = [...ticked].filter((p) => !rowByPmid.has(p)).length;
  const collectedRun = !!(meta.run_id && rows.some((r) => r.run_id === meta.run_id));

  let status;
  const ps = prog ? prog.status : null;
  if (ps === 'error') status = 'error';
  else if (ps === 'skipped') status = 'skipped';
  else if (wanted.size && [...wanted].every((p) => have.has(p)) && (meta.status === 'collected' || ps === 'collected' || ps === 'downloaded')) status = 'downloaded';
  else if (wanted.size && have.size && have.size < wanted.size && (meta.status === 'collected' || ps === 'collected' || ps === 'downloaded' || collectedRun)) status = 'downloading';
  else if (wanted.size && !have.size && (meta.status === 'collected' || ps === 'collected' || collectedRun)) status = 'collected';
  else if (meta.status === 'collected' || ps === 'collected' || collectedRun) status = 'collected';
  else if (meta.reviewed || ps === 'reviewed') status = 'reviewed';
  else if (rp || ps === 'searched') status = 'searched';
  else status = 'pending';

  const searchedAt = (meta.created) || (prog && (prog.searched_at || (ps === 'searched' ? prog.updated_at : null))) || null;
  const toDownload = tickedNotInLedger + pendingRows + manual;

  return {
    key, topic: t, status, prog, review, reviewPath: rp ? rp.path : null, meta,
    searchedAt, reviewedAt: meta.reviewed || (prog && prog.reviewed_at) || null,
    collectedAt: meta.collected || (prog && prog.collected_at) || null,
    ticked: ticked.size, wanted: wanted.size, have: have.size, manual, unavailable, pendingRows, tickedNotInLedger, toDownload,
    pdfs: onDisk.size, legacyOnly: onDisk.size > 0 && !rp && !prog,
    hasSummary: world.brain.summaries.has(t.folder) || !!(lib && lib.has_summary),
    extracted: (world.brain.extracted.get(t.folder) || new Set()).size,
    rows, lib, onDisk,
  };
}

export function deriveAll() {
  const out = [];
  for (const key of world.topics.keys()) out.push(deriveTopic(key));
  return out;
}

// ---------------------------------------------------------------- aggregates

export function homeStats(derived) {
  const s = { toDo: 0, awaiting: 0, toDownload: 0, manual: 0, unavailable: 0, downloaded: 0, pdfs: 0, foldersWithPdfs: 0,
    perDomain: {}, perCategory: {} };
  for (const d of DOMAINS) s.perDomain[d] = { total: 0, counts: Object.fromEntries(STATUS_ORDER.map((x) => [x, 0])), withPdfs: 0 };
  for (const d of derived) {
    const dom = s.perDomain[d.topic.domain];
    if (dom) { dom.total++; dom.counts[d.status]++; if (d.pdfs) dom.withPdfs++; }
    const ck = `${d.topic.domain}|${d.topic.category}`;
    if (!s.perCategory[ck]) s.perCategory[ck] = { domain: d.topic.domain, category: d.topic.category, total: 0, counts: Object.fromEntries(STATUS_ORDER.map((x) => [x, 0])), withPdfs: 0 };
    const cat = s.perCategory[ck];
    cat.total++; cat.counts[d.status]++; if (d.pdfs) cat.withPdfs++;
    if (d.status === 'pending') s.toDo++;
    if (d.status === 'searched') s.awaiting++;
    s.toDownload += d.toDownload;
    s.manual += d.manual;
    s.unavailable += d.unavailable;
    if (d.status === 'downloaded') s.downloaded++;
    if (d.pdfs) { s.pdfs += d.pdfs; s.foldersWithPdfs++; }
  }
  if (world.libraryTotals) { s.pdfs = world.libraryTotals.pdfs; s.foldersWithPdfs = world.libraryTotals.with_pdfs; }
  s.catalogued = world.catalogue ? world.catalogue.list.filter((e) => (e.path || '').startsWith(LIBRARY_SUBDIR + '/')).length : null;
  return s;
}

export function nextUp(derived) {
  const out = [];
  for (const dom of DOMAINS) {
    const cand = derived.filter((d) => d.topic.domain === dom && d.status === 'pending')
      .sort((a, b) => (a.topic.row || 0) - (b.topic.row || 0));
    if (cand.length) out.push(cand[0]);
  }
  return out;
}

export function activityFeed(derived, limit = 25) {
  const ev = [];
  const push = (ts, kind, text, key) => { if (ts) ev.push({ ts, kind, text, key }); };
  for (const d of derived) {
    const name = d.topic.item;
    if (d.prog) {
      if (d.prog.status === 'searched') push(d.prog.updated_at, 'searched', `Searched ${name}`, d.key);
      else if (d.prog.status === 'reviewed') push(d.prog.updated_at, 'reviewed', `Reviewed ${name}`, d.key);
      else if (d.prog.status === 'collected') push(d.prog.collected_at || d.prog.updated_at, 'collected', `Collected ticks for ${name}`, d.key);
      else if (d.prog.status === 'downloaded') push(d.prog.updated_at, 'downloaded', `Downloads complete for ${name}`, d.key);
      else if (d.prog.status === 'error') push(d.prog.updated_at, 'error', `Search error on ${name}${d.prog.last_error ? ': ' + d.prog.last_error : ''}`, d.key);
      else if (d.prog.status === 'skipped') push(d.prog.updated_at, 'skipped', `Skipped ${name}`, d.key);
    }
    if (d.meta.created && !(d.prog && d.prog.status === 'searched')) push(d.meta.created, 'searched', `Review rendered for ${name}`, d.key);
    if (d.meta.reviewed) push(d.meta.reviewed, 'reviewed', `You finished reviewing ${name}`, d.key);
    if (d.meta.collected) push(d.meta.collected, 'collected', `Ticks collected for ${name}`, d.key);
    for (const r of d.rows) {
      if (r.run_id === 'legacy') continue;
      const label = `${r.year || ''} ${r.first_author || ''}`.trim() || r.pmid;
      if (r.filed_at) push(r.filed_at, 'filed', `Filed ${label} → ${name}`, d.key);
      else if (r.selected_at) push(r.selected_at, 'selected', `Selected ${label} for ${name}`, d.key);
    }
  }
  if (world.library && world.library.taken_at) ev.push({ ts: world.library.taken_at, kind: 'library', text: `Library snapshot: ${world.libraryTotals.pdfs} PDFs in ${world.libraryTotals.with_pdfs} folders` });
  ev.sort((a, b) => (a.ts < b.ts ? 1 : a.ts > b.ts ? -1 : 0));
  return ev.slice(0, limit);
}

// Ticked or ledger items that still need a hand download.
export function manualList(d, parsed) {
  const out = [];
  const rowByPmid = new Map(d.rows.map((r) => [r.pmid, r]));
  const seen = new Set();
  for (const r of d.rows) {
    if (r.status === 'manual') {
      seen.add(r.pmid);
      out.push({ pmid: r.pmid, year: r.year, firstAuthor: r.first_author, journal: r.journal, title: r.title,
        pubmed: (r.links || {}).pubmed, doi: (r.links || {}).doi, filename: (r.target || {}).filename, reason: r.reason || '',
        free: !!r.free_resource, source: 'ledger' });
    }
  }
  if (parsed) {
    for (const it of Object.values(parsed.items)) {
      if (it.kind !== 'pmid' || !it.checked || seen.has(it.id)) continue;
      const r = rowByPmid.get(it.id);
      if (r && (HAVE.has(r.status) || r.status === 'unavailable')) continue;
      if (it.oa === 'closed' || (r && r.status === 'manual')) {
        out.push({ pmid: it.id, year: it.year, firstAuthor: it.firstAuthor, journal: it.journal, title: it.title,
          pubmed: `https://pubmed.ncbi.nlm.nih.gov/${it.id}/`, doi: null, filename: r ? (r.target || {}).filename : null,
          reason: r ? '' : 'ticked, closed access — collect first', source: 'review' });
      }
    }
  }
  return out;
}

export function searchTopics(derived, query) {
  const q = query.trim().toLowerCase();
  if (!q) return derived;
  return derived.filter((d) => d.topic.item.toLowerCase().includes(q)
    || d.topic.aliases.some((a) => a.toLowerCase().includes(q))
    || d.topic.category.toLowerCase().includes(q)
    || (d.topic.lo_codes || '').toLowerCase().includes(q));
}
