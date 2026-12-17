// Render functions → HTML strings. app.js owns state and events.

import { DOMAINS, DOMAIN_LABELS, DOMAIN_NOUNS, STATUS_LABELS, STATUS_ORDER } from './model.js';
import { htmlUrl } from './gh.js';

export function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export function topicHref(key) { return `#/topic/${encodeURIComponent(key)}`; }

export function fmtDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString('en-AU', { day: 'numeric', month: 'short', year: 'numeric' });
}
export function fmtWhen(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 90) return 'just now';
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)} h ago`;
  if (diff < 86400 * 7) return `${Math.round(diff / 86400)} d ago`;
  return fmtDate(iso);
}

export function statusChip(status, extra) {
  return `<span class="chip st-${esc(status)}" title="${esc(STATUS_LABELS[status] || status)}"><i></i>${esc(STATUS_LABELS[status] || status)}${extra ? ' · ' + esc(extra) : ''}</span>`;
}
export function tierBadge(tier) {
  const t = (tier || '?').toString();
  const cls = { A: 'A', B: 'B', C: 'C' }[t] || 'other';
  return `<span class="tier tier-${cls}" title="Source tier ${esc(t)}">Tier ${esc(t)}</span>`;
}
export function oaMark(oa) {
  if (oa === 'open') return '<span class="oa oa-open" title="Open access">🔓 open</span>';
  if (oa === 'closed') return '<span class="oa oa-closed" title="Closed access — manual download">🔒 paywalled</span>';
  return '<span class="oa oa-unknown" title="Open-access status unknown">· OA unknown</span>';
}
function small(txt, cls) { return `<span class="chip sm ${cls || ''}">${esc(txt)}</span>`; }

// ---------------------------------------------------------------- mini markdown

export function miniMd(text) {
  const lines = (text || '').split('\n');
  const out = [];
  let inCode = false, inList = false, para = [];
  const inline = (s) => esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/(^|\s)(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  const flushPara = () => { if (para.length) { out.push(`<p>${inline(para.join(' '))}</p>`); para = []; } };
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '');
    const t = line.trim();
    if (t.startsWith('```')) {
      flushPara(); closeList();
      if (inCode) { out.push('</code></pre>'); inCode = false; } else { out.push('<pre><code>'); inCode = true; }
      continue;
    }
    if (inCode) { out.push(esc(line) + '\n'); continue; }
    if (!t) { flushPara(); closeList(); continue; }
    const h = /^(#{1,4})\s+(.*)$/.exec(t);
    if (h) { flushPara(); closeList(); const n = Math.min(h[1].length + 2, 5); out.push(`<h${n}>${inline(h[2])}</h${n}>`); continue; }
    const li = /^[-*]\s+(.*)$/.exec(t);
    if (li) { flushPara(); if (!inList) { out.push('<ul>'); inList = true; } out.push(`<li>${inline(li[1])}</li>`); continue; }
    if (t.startsWith('>')) { flushPara(); closeList(); out.push(`<blockquote>${inline(t.replace(/^>\s?/, ''))}</blockquote>`); continue; }
    para.push(t);
  }
  flushPara(); closeList();
  if (inCode) out.push('</code></pre>');
  return out.join('');
}

// ---------------------------------------------------------------- coverage bar

const BAR_ORDER = ['downloaded', 'downloading', 'collected', 'reviewed', 'searched', 'error', 'skipped', 'pending'];
export function coverageBar(counts, total, { compact = false } = {}) {
  if (!total) return '<div class="bar empty"></div>';
  const segs = BAR_ORDER.filter((s) => counts[s]).map((s) =>
    `<span class="seg seg-${s}" style="flex-basis:${(100 * counts[s] / total).toFixed(2)}%" title="${esc(STATUS_LABELS[s])}: ${counts[s]}"></span>`);
  return `<div class="bar${compact ? ' compact' : ''}" role="img" aria-label="${esc(barLabel(counts, total))}">${segs.join('')}</div>`;
}
function barLabel(counts, total) {
  return BAR_ORDER.filter((s) => counts[s]).map((s) => `${STATUS_LABELS[s]} ${counts[s]}`).join(', ') + ` of ${total}`;
}
export function barLegend() {
  return `<div class="legend">${BAR_ORDER.map((s) => `<span><i class="seg-${s}"></i>${esc(STATUS_LABELS[s])}</span>`).join('')}</div>`;
}

// ---------------------------------------------------------------- home

export function viewHome({ stats, next, feed, world }) {
  const tiles = [
    { href: '#/list/pending', label: 'Reviews still to run', value: stats.toDo, sub: `of ${world.topics.size} topics` },
    { href: '#/list/searched', label: 'Awaiting your review', value: stats.awaiting, sub: stats.awaiting === 1 ? 'review to read' : 'reviews to read' },
    { href: '#/list/todownload', label: 'Ticked, to download', value: stats.toDownload, sub: [stats.manual ? `${stats.manual} need your browser` : '', stats.unavailable ? `${stats.unavailable} unavailable` : ''].filter(Boolean).join(' · ') || 'articles' },
    { href: '#/list/haspdfs', label: 'PDFs in the library', value: stats.pdfs, sub: `${stats.foldersWithPdfs} topic folders` },
  ];
  const cov = DOMAINS.map((d) => {
    const p = stats.perDomain[d];
    const done = p.total - p.counts.pending;
    return `<a class="cov" href="#/${d}">
      <div class="cov-head"><strong>${esc(DOMAIN_LABELS[d])}</strong><span class="muted">${done} of ${p.total} searched · ${p.withPdfs} with PDFs</span></div>
      ${coverageBar(p.counts, p.total)}
    </a>`;
  }).join('');
  const nextHtml = next.length ? next.map((d) => `<li><a href="${topicHref(d.key)}"><span class="muted">${esc(DOMAIN_LABELS[d.topic.domain])} · ${esc(d.topic.category)}</span><br>${esc(d.topic.item)}</a></li>`).join('') : '<li class="muted">Queue empty</li>';
  const feedHtml = feed.length ? feed.map((e) => `<li class="ev ev-${esc(e.kind)}"><time title="${esc(e.ts)}">${esc(fmtWhen(e.ts))}</time>${e.key ? `<a href="${topicHref(e.key)}">${esc(e.text)}</a>` : esc(e.text)}</li>`).join('') : '<li class="muted">No activity recorded yet</li>';
  const lib = world.libraryTotals;
  return `
  <section class="tiles">${tiles.map((t) => `<a class="tile" href="${t.href}"><span class="label">${esc(t.label)}</span><span class="value">${t.value.toLocaleString('en-AU')}</span><span class="sub">${esc(t.sub)}</span></a>`).join('')}</section>
  <section class="card">
    <h2>Coverage by domain</h2>
    ${cov}
    ${barLegend()}
  </section>
  <div class="two">
    <section class="card"><h2>Next up</h2><p class="muted small">First pending topic per domain, in the pipeline's priority order.</p><ol class="plain next">${nextHtml}</ol></section>
    <section class="card"><h2>Recent activity</h2><ul class="plain feed">${feedHtml}</ul></section>
  </div>
  <section class="card meta-card">
    <h2>Data</h2>
    <ul class="plain small">
      <li>Loaded ${esc(fmtWhen(world.loadedAt.toISOString()))} from GitHub · ${world.topics.size} topics · ${world.ledger.length} ledger rows${lib ? ` · library snapshot ${esc(fmtWhen(world.library.taken_at))}` : ' · <strong>no library snapshot yet</strong> — run <code>python3 -m pipeline library snapshot</code>'}</li>
      ${world.brain.ok ? '' : `<li class="warn">Resources repo (Anaesthetic-Brain) not readable with this token (${esc(world.brain.error && world.brain.error.message)}) — SUMMARY.md, catalogue and extracted-text views are off. <a href="${TOKEN_LIST_URL}" target="_blank" rel="noopener">Add it under the token's repository access ↗</a>, then Settings → Re-check.</li>`}
    </ul>
  </section>`;
}

// ---------------------------------------------------------------- topic list (domain page + status lists)

export const FILTERS = [
  ['all', 'All'], ['pending', 'Not searched'], ['searched', 'Awaiting me'], ['todownload', 'To download'],
  ['downloaded', 'Downloaded'], ['haspdfs', 'Has PDFs'], ['problem', 'Errors / skipped'],
];

export function applyFilter(derived, filter) {
  switch (filter) {
    case 'pending': return derived.filter((d) => d.status === 'pending');
    case 'searched': return derived.filter((d) => d.status === 'searched');
    case 'todownload': return derived.filter((d) => d.toDownload > 0);
    case 'downloaded': return derived.filter((d) => d.status === 'downloaded');
    case 'haspdfs': return derived.filter((d) => d.pdfs > 0);
    case 'problem': return derived.filter((d) => d.status === 'error' || d.status === 'skipped');
    default: return derived;
  }
}

function topicRow(d) {
  const chips = [];
  if (d.searchedAt) chips.push(small(`searched ${fmtDate(d.searchedAt)}`));
  if (d.reviewedAt) chips.push(small(`reviewed ${fmtDate(d.reviewedAt)}`));
  if (d.ticked) chips.push(small(`ticked ${d.ticked}`, 'accent'));
  if (d.wanted) chips.push(small(`downloaded ${d.have}/${d.wanted}`, d.have === d.wanted ? 'good' : ''));
  if (d.manual) chips.push(small(`${d.manual} manual`, 'warn'));
  if (d.unavailable) chips.push(small(`${d.unavailable} unavailable`));
  if (d.pdfs) chips.push(small(`${d.pdfs} PDF${d.pdfs === 1 ? '' : 's'}${d.legacyOnly ? ' (legacy)' : ''}`));
  if (d.hasSummary) chips.push(small('summary'));
  return `<a class="row" href="${topicHref(d.key)}">
    <div class="row-main"><span class="name">${esc(d.topic.item)}</span>${d.topic.lo_codes ? `<span class="lo">${esc(d.topic.lo_codes)}</span>` : ''}</div>
    <div class="row-chips">${statusChip(d.status)}${chips.join('')}</div>
  </a>`;
}

export function viewDomain({ domain, derived, filter, query, openAll }) {
  const mine = derived.filter((d) => d.topic.domain === domain);
  const shown = applyFilter(mine, filter).filter((d) => matches(d, query));
  const cats = [];
  for (const d of mine) if (!cats.includes(d.topic.category)) cats.push(d.topic.category);
  const counts = Object.fromEntries(STATUS_ORDER.map((s) => [s, mine.filter((d) => d.status === s).length]));
  const groups = cats.map((c) => {
    const all = mine.filter((d) => d.topic.category === c);
    const rows = shown.filter((d) => d.topic.category === c);
    if (!rows.length && (filter !== 'all' || query)) return '';
    const cc = Object.fromEntries(STATUS_ORDER.map((s) => [s, all.filter((d) => d.status === s).length]));
    const searched = all.length - cc.pending;
    return `<details class="cat" ${openAll || filter !== 'all' || query ? 'open' : ''}>
      <summary><span class="cat-name">${esc(c)}</span><span class="muted">${searched}/${all.length} searched${all.filter((d) => d.pdfs).length ? ` · ${all.filter((d) => d.pdfs).length} with PDFs` : ''}</span>${coverageBar(cc, all.length, { compact: true })}</summary>
      <div class="rows">${rows.map(topicRow).join('') || '<p class="muted small">No topics match.</p>'}</div>
    </details>`;
  }).join('');
  return `
  <header class="page-head">
    <h1>${esc(DOMAIN_LABELS[domain])}</h1>
    <p class="muted">${mine.length} ${DOMAIN_NOUNS[domain]}s across ${cats.length} categories · ${mine.length - counts.pending} searched · ${counts.searched} awaiting you · ${mine.filter((d) => d.pdfs).length} with PDFs</p>
    ${coverageBar(counts, mine.length)}
  </header>
  ${filterBar(filter, query, shown.length)}
  <div class="cats">${groups || '<p class="muted">No topics match.</p>'}</div>`;
}

export function viewList({ filter, derived, query }) {
  const shown = applyFilter(derived, filter).filter((d) => matches(d, query));
  const label = (FILTERS.find((f) => f[0] === filter) || ['', 'Topics'])[1];
  const byDomain = DOMAINS.map((dom) => {
    const rows = shown.filter((d) => d.topic.domain === dom);
    if (!rows.length) return '';
    return `<section class="card"><h2>${esc(DOMAIN_LABELS[dom])} <span class="muted">(${rows.length})</span></h2><div class="rows">${rows.map(topicRow).join('')}</div></section>`;
  }).join('');
  return `<header class="page-head"><h1>${esc(label)}</h1><p class="muted">${shown.length} topic${shown.length === 1 ? '' : 's'}</p></header>
  ${filterBar(filter, query, shown.length)}
  ${byDomain || '<p class="muted">Nothing here.</p>'}`;
}

function matches(d, query) {
  const q = (query || '').trim().toLowerCase();
  if (!q) return true;
  return d.topic.item.toLowerCase().includes(q) || d.topic.aliases.some((a) => a.toLowerCase().includes(q))
    || d.topic.category.toLowerCase().includes(q) || (d.topic.lo_codes || '').toLowerCase().includes(q);
}

function filterBar(filter, query, n) {
  return `<div class="filters">
    <input type="search" id="q" placeholder="Search topics, aliases, LO codes" value="${esc(query || '')}" aria-label="Search topics">
    <div class="chips" role="tablist">${FILTERS.map(([k, l]) => `<button class="fchip${k === filter ? ' on' : ''}" data-filter="${k}" role="tab" aria-selected="${k === filter}">${esc(l)}</button>`).join('')}</div>
  </div>`;
}

// ---------------------------------------------------------------- topic page

export function viewTopic({ d, parsed, pending, filters, summaryMd, catalogue, sectionOpen }) {
  sectionOpen = sectionOpen || {};
  const t = d.topic;
  const head = `
  <header class="page-head">
    <p class="crumbs"><a href="#/${t.domain}">${esc(DOMAIN_LABELS[t.domain])}</a> › ${esc(t.category)}</p>
    <h1>${esc(t.item)}</h1>
    <div class="row-chips">${statusChip(d.status)}${d.searchedAt ? small(`searched ${fmtDate(d.searchedAt)}`) : ''}${d.reviewedAt ? small(`reviewed ${fmtDate(d.reviewedAt)}`) : ''}${d.collectedAt ? small(`collected ${fmtDate(d.collectedAt)}`) : ''}${d.pdfs ? small(`${d.pdfs} PDF${d.pdfs === 1 ? '' : 's'} on disk`) : ''}</div>
    ${t.aliases.length ? `<p class="muted small">Also: ${esc(t.aliases.join(' · '))}</p>` : ''}
    ${t.lo_codes || t.category_syllabus ? `<p class="muted small">${t.category_syllabus ? esc(t.category_syllabus) + ' · ' : ''}${t.lo_codes ? 'LO ' + esc(t.lo_codes) : ''}</p>` : ''}
    ${t.notes ? `<p class="small">${esc(t.notes)}</p>` : ''}
  </header>`;

  if (!parsed) {
    return head + `
    <section class="card"><h2>No literature review yet</h2>
      <p>This ${DOMAIN_NOUNS[t.domain]} is still in the search queue${d.prog && d.prog.status === 'error' ? ` — the last search failed${d.prog.last_error ? ': ' + esc(d.prog.last_error) : ''}` : ''}.</p>
    </section>
    ${resourcesPanel(d, summaryMd, catalogue)}`;
  }

  const meta = parsed.meta;
  const doiByPmid = new Map(parsed.searchLog.map((r) => [r.pmid, r.doi]));
  const rowByPmid = new Map(d.rows.map((r) => [r.pmid, r]));
  const tickedNow = (id) => (pending && id in pending.ticks) ? pending.ticks[id] : parsed.items[id].checked;
  const reviewedPending = pending && pending.front && pending.front.reviewed;
  const reviewed = meta.reviewed || reviewedPending;

  const actions = `
  <div class="actions card">
    <div class="actions-left">
      <button class="btn primary" id="doneReviewing" ${reviewed ? 'disabled' : ''}>${reviewed ? `✓ Reviewed ${esc(fmtDate(reviewed))}` : '✓ Done reviewing'}</button>
      <span class="muted small">Ticks save to GitHub automatically; run <code>collect --pull</code> on the Mac to download.</span>
    </div>
    <div class="actions-right">
      <a class="btn ghost" href="${esc(htmlUrl('research', d.reviewPath))}" target="_blank" rel="noopener">Raw review ↗</a>
    </div>
  </div>`;

  const visible = (it) => {
    if (filters.tier !== 'all' && (it.tier || 'other') !== filters.tier) return false;
    if (filters.ticked && !tickedNow(it.id)) return false;
    if (filters.oa && it.oa !== 'open') return false;
    if (filters.q) {
      const q = filters.q.toLowerCase();
      const hay = `${it.title || it.label || ''} ${it.firstAuthor || ''} ${it.journal || ''} ${it.note || ''} ${it.id}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  };

  const itemCard = (it) => {
    const checked = tickedNow(it.id);
    const row = rowByPmid.get(it.id);
    const onDisk = row && d.onDisk.has((row.target || {}).filename);
    const doi = doiByPmid.get(it.id) || (row && row.doi) || '';
    const ledgerChip = row ? small(row.status === 'filed' || row.status === 'downloaded' ? (onDisk ? 'in library' : row.status) : row.status, row.status === 'manual' ? 'warn' : (row.status === 'filed' || row.status === 'downloaded') ? 'good' : '') : '';
    const pendingMark = pending && it.id in pending.ticks ? '<span class="chip sm unsaved">unsaved</span>' : '';
    if (it.kind === 'cid') {
      return `<label class="item ${checked ? 'on' : ''}" data-id="${esc(it.id)}">
        <input type="checkbox" data-id="${esc(it.id)}" ${checked ? 'checked' : ''}>
        <div class="item-body">
          <div class="item-top">${tierBadge('C')}<span class="muted">${esc(it.pages || '')}</span></div>
          <div class="title">${esc(it.label || it.raw)}</div>
          ${it.note ? `<p class="note">${esc(it.note)}</p>` : ''}
          <div class="item-foot">${pendingMark}<span class="muted small">A tick copies the document's PDF into the topic folder on the next <code>download auto</code> and cites it in SUMMARY.md.</span></div>
        </div></label>`;
    }
    if (!it.parsed) {
      return `<label class="item ${checked ? 'on' : ''}" data-id="${esc(it.id)}"><input type="checkbox" data-id="${esc(it.id)}" ${checked ? 'checked' : ''}><div class="item-body"><div class="title">${esc(it.raw)}</div><div class="item-foot">${pendingMark}<a href="https://pubmed.ncbi.nlm.nih.gov/${esc(it.id)}/" target="_blank" rel="noopener">PubMed ↗</a></div></div></label>`;
    }
    const snippet = parsed.snippets[it.id] || '';
    return `<label class="item ${checked ? 'on' : ''}" data-id="${esc(it.id)}">
      <input type="checkbox" data-id="${esc(it.id)}" ${checked ? 'checked' : ''}>
      <div class="item-body">
        <div class="item-top">${it.star ? `<span class="star" title="Scored pick ${it.star}">⭐${it.star}</span>` : ''}<span class="cite">${esc(it.year)} — ${esc(it.firstAuthor)} — <em>${esc(it.journal)}</em></span>${tierBadge(it.tier)}${oaMark(it.oa)}${it.cites != null ? `<span class="muted">${it.cites} cites</span>` : ''}</div>
        <div class="title">${esc(it.title)}</div>
        ${it.note ? `<p class="note">${esc(it.note)}</p>` : ''}
        ${it.pick ? `<p class="score"><strong>${it.pick.score}</strong> = ${esc(it.pick.breakdown.join(' · '))}${it.pick.notes.length ? ' — ' + esc(it.pick.notes.join('; ')) : ''}</p>` : ''}
        <div class="item-foot">
          ${ledgerChip}${pendingMark}
          <a href="https://pubmed.ncbi.nlm.nih.gov/${esc(it.id)}/" target="_blank" rel="noopener">PubMed ↗</a>
          ${doi ? `<a href="https://doi.org/${esc(doi)}" target="_blank" rel="noopener">DOI ↗</a>` : ''}
          <button class="link abs-toggle" data-id="${esc(it.id)}" type="button">Abstract</button>
        </div>
        <div class="abs" data-id="${esc(it.id)}" hidden><p class="abs-text">${snippet ? esc(snippet) : '<span class="muted">No abstract in the review.</span>'}</p><button class="link abs-full" data-id="${esc(it.id)}" type="button">Load full abstract</button></div>
      </div></label>`;
  };

  const sectionHtml = (sec) => {
    const items = sec.groups.flatMap((g) => g.items);
    const shown = items.filter(visible);
    const ticked = items.filter((it) => tickedNow(it.id)).length;
    const title = { overview: `Whole-${DOMAIN_NOUNS[t.domain]} overviews`, guideline: 'Major guidelines', focused: 'Focused adjuncts', anzca: 'College and society documents (Tier C)', other: 'Other retrieved articles — not ranked' }[sec.kind] || sec.heading;
    const body = sec.kind === 'focused'
      ? sec.groups.map((g) => { const gi = g.items.filter(visible); return gi.length ? `<h3 class="group">${esc(g.name)}</h3>${gi.map(itemCard).join('')}` : ''; }).join('')
      : shown.map(itemCard).join('');
    const inner = body || `<p class="muted small">${sec.empty ? esc(sec.empty) : (items.length ? 'Nothing matches the filters.' : 'None ranked.')}</p>`;
    // every section collapses; all open by default except the unranked list
    const open = sec.kind in sectionOpen ? sectionOpen[sec.kind] : sec.kind !== 'other';
    return `<details class="card sec" data-kind="${esc(sec.kind)}" ${open ? 'open' : ''}><summary><h2>${esc(title)} <span class="muted">(${items.length}${ticked ? `, ${ticked} ticked` : ''})</span></h2></summary>${inner}</details>`;
  };

  const order = ['overview', 'guideline', 'focused', 'anzca', 'other'];
  const sections = order.map((k) => parsed.selection.find((s) => s.kind === k)).filter(Boolean).map(sectionHtml).join('');

  const tierOpts = ['all', 'A', 'B', 'C', 'other'].map((v) => `<option value="${v}" ${filters.tier === v ? 'selected' : ''}>${v === 'all' ? 'All tiers' : 'Tier ' + v}</option>`).join('');
  const filterRow = `<div class="filters item-filters">
    <input type="search" id="itemq" placeholder="Search this review" value="${esc(filters.q || '')}" aria-label="Search within the review">
    <select id="tierSel" aria-label="Tier">${tierOpts}</select>
    <label class="tog"><input type="checkbox" id="tickedOnly" ${filters.ticked ? 'checked' : ''}> ticked only</label>
    <label class="tog"><input type="checkbox" id="oaOnly" ${filters.oa ? 'checked' : ''}> open access only</label>
  </div>`;

  const intro = `<section class="card intro">
    <div class="small md">${miniMd(parsed.intro.join('\n\n'))}</div>
    ${parsed.tierANote ? `<p class="note-box"><strong>Agent note:</strong> ${esc(parsed.tierANote)}</p>` : ''}
    <p class="muted small">Run <code>${esc(meta.run_id || '')}</code> · rendered ${esc(fmtDate(meta.created))} · ${parsed.searchLog.length} articles retrieved · ${Object.keys(parsed.items).length} selectable · folder <code>${esc(meta.folder || t.folder)}</code></p>
  </section>`;

  const picks = parsed.picks.length ? `<section class="card"><h2>Why these picks</h2><p class="muted small">Weighted score: tier, recency, citations, class, guideline scope and region, order within class.</p><ol class="picks">${parsed.picks.map((p) => `<li><strong>⭐${p.rank}</strong> ${esc(p.head)} — ${esc(p.title)} <span class="muted">(${esc(p.slot)})</span><br><span class="score"><strong>${p.score}</strong> = ${esc(p.breakdown.join(' · '))}</span>${p.notes.length ? `<br><span class="muted small">${esc(p.notes.join('; '))}</span>` : ''}</li>`).join('')}</ol>${parsed.pickWarnings.length ? `<ul class="plain small muted">${parsed.pickWarnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}</section>` : '';

  const manual = manualSection(d, parsed, tickedNow) + unavailableSection(d);

  const logRows = parsed.searchLog.map((r) => `<tr><td>${r.n}</td><td>${r.pmid ? `<a href="${esc(r.link)}" target="_blank" rel="noopener">${esc(r.pmid)}</a>` : '—'}</td><td>${esc(r.title)}</td><td>${tierBadge(r.tier)}</td><td>${esc(r.journal)}</td><td>${esc(r.year)}</td><td>${esc(r.firstAuthor)}</td><td>${oaMark(r.oa)}</td><td>${esc(r.publisher)}</td><td>${r.doi ? `<a href="https://doi.org/${esc(r.doi)}" target="_blank" rel="noopener">${esc(r.doi)}</a>` : ''}</td></tr>`).join('');
  const log = `<details class="card sec"><summary><h2>Search log <span class="muted">(${parsed.searchLog.length} articles)</span></h2></summary>
    <div class="table-wrap"><table class="log"><thead><tr><th>#</th><th>PMID</th><th>Title</th><th>Tier</th><th>Journal</th><th>Year</th><th>First author</th><th>OA</th><th>Publisher</th><th>DOI</th></tr></thead><tbody>${logRows}</tbody></table></div>
    ${parsed.retracted ? `<p class="small warn">${miniMd(parsed.retracted)}</p>` : ''}
  </details>`;
  const queries = parsed.queriesMd.length ? `<details class="card sec"><summary><h2>Queries</h2></summary>${miniMd(parsed.queriesMd.join('\n'))}</details>` : '';
  const notes = parsed.agentNotesMd.length ? `<section class="card"><h2>Agent notes</h2>${miniMd(parsed.agentNotesMd.join('\n'))}${parsed.warnings.length ? `<p class="muted small">Render warnings: ${esc(parsed.warnings.join('; '))}</p>` : ''}</section>` : '';

  return head + actions + intro + filterRow + sections + picks + manual + log + queries + notes + resourcesPanel(d, summaryMd, catalogue);
}

function manualSection(d, parsed, tickedNow) {
  const rowByPmid = new Map(d.rows.map((r) => [r.pmid, r]));
  const list = [];
  const seen = new Set();
  for (const r of d.rows) {
    if (r.status !== 'manual') continue;
    seen.add(r.pmid);
    list.push({ pmid: r.pmid, label: `${r.year || ''} ${r.first_author || ''} — ${r.journal || ''}`.trim(), title: r.title || '', pubmed: (r.links || {}).pubmed, doi: (r.links || {}).doi, filename: (r.target || {}).filename, free: !!r.free_resource, note: 'in the ledger as manual' });
  }
  for (const it of Object.values(parsed.items)) {
    if (it.kind !== 'pmid' || !it.parsed || seen.has(it.id) || !tickedNow(it.id)) continue;
    const r = rowByPmid.get(it.id);
    if (r && (r.status === 'filed' || r.status === 'downloaded' || r.status === 'unavailable')) continue;
    if (it.oa === 'closed') {
      list.push({ pmid: it.id, label: `${it.year} ${it.firstAuthor} — ${it.journal}`, title: it.title, pubmed: `https://pubmed.ncbi.nlm.nih.gov/${it.id}/`, doi: null, filename: r ? (r.target || {}).filename : '', free: false, note: r ? `ledger: ${r.status}` : 'ticked, paywalled — will become manual after collect + download bulk' });
    }
  }
  if (!list.length) return '';
  const text = list.map((m, i) => `${i + 1}. ${m.label}${m.title ? ' — ' + m.title : ''}\n   PubMed: ${m.pubmed || ''}${m.doi ? '\n   DOI:    ' + m.doi : ''}${m.filename ? '\n   saves as: ' + m.filename : ''}`).join('\n');
  return `<section class="card manual"><h2>Manual downloads <span class="muted">(${list.length})</span></h2>
    <p class="muted small">Paywalled or not resolvable open-access. Open the PubMed or DOI link in your browser (LibKey Nomad works on both), download, then run <code>download sweep</code> on the Mac.</p>
    <ol class="plain manual-list">${list.map((m) => `<li><div><strong>${esc(m.label)}</strong>${m.free ? ' <span class="chip sm good">free resource</span>' : ''}<br><span class="small">${esc(m.title)}</span></div><div class="links"><a href="${esc(m.pubmed)}" target="_blank" rel="noopener">PubMed ↗</a>${m.doi ? ` <a href="${esc(m.doi)}" target="_blank" rel="noopener">DOI ↗</a>` : ''}${m.filename ? `<br><code class="small">${esc(m.filename)}</code>` : ''}<br><span class="muted small">${esc(m.note)}</span></div></li>`).join('')}</ol>
    <button class="btn ghost" id="copyManual" type="button" data-text="${esc(text)}">Copy list</button>
  </section>`;
}

// Articles the user has confirmed cannot be obtained (`download unavailable`). They stay in
// the ledger with the reason, no longer count against the topic, and are listed here so the
// gap is visible rather than silent.
function unavailableSection(d) {
  const list = d.rows.filter((r) => r.status === 'unavailable');
  if (!list.length) return '';
  return `<section class="card"><h2>Not obtainable <span class="muted">(${list.length})</span></h2>
    <p class="muted small">Marked unavailable on the Mac (<code>download unavailable</code>): no library subscription or open-access copy. The topic counts as downloaded without them. <code>download unavailable --undo --pmid …</code> puts one back on the manual list.</p>
    <ol class="plain manual-list">${list.map((r) => `<li><div><strong>${esc(`${r.year || ''} ${r.first_author || ''} — ${r.journal || ''}`.trim())}</strong><br><span class="small">${esc(r.title || '')}</span></div><div class="links"><a href="${esc((r.links || {}).pubmed || '')}" target="_blank" rel="noopener">PubMed ↗</a>${(r.links || {}).doi ? ` <a href="${esc(r.links.doi)}" target="_blank" rel="noopener">DOI ↗</a>` : ''}<br><span class="muted small">${esc(r.reason || 'not obtainable')}${r.unavailable_at ? ` · ${esc(fmtDate(r.unavailable_at))}` : ''}</span></div></li>`).join('')}</ol>
  </section>`;
}

function resourcesPanel(d, summaryMd, catalogue) {
  const lib = d.lib;
  const pdfs = lib ? lib.pdfs : [];
  const manifestByFile = new Map((lib && lib.manifest ? lib.manifest : []).map((m) => [m.filename, m]));
  const ledgerByFile = new Map(d.rows.map((r) => [(r.target || {}).filename, r]));
  const extracted = d.extracted;
  const cat = catalogue && catalogue.byBasename;
  const catalogued = pdfs.filter((p) => cat && cat.has(p.name)).length;
  const rows = pdfs.map((p) => {
    const m = manifestByFile.get(p.name) || null;
    const r = ledgerByFile.get(p.name) || null;
    const pmid = (m && m.pmid) || (r && r.pmid) || '';
    const ce = cat ? cat.get(p.name) : null;
    // A college document copied in by `download anzca`: catalogued once under ANZCA Standards
    // of Practice, deliberately not again here (Resources' intake skips `source: anzca-copy`).
    const collegeCopy = !!(m && m.source === 'anzca-copy');
    const marks = collegeCopy
      ? '<span class="chip sm good">ANZCA copy · catalogued at source</span>'
      : `${ce ? '<span class="chip sm good">catalogued</span>' : '<span class="chip sm">not catalogued</span>'}${d.lib && (extracted && world_extracted_has(d, p.name)) ? '<span class="chip sm good">text extracted</span>' : '<span class="chip sm">no extracted text</span>'}${ce && ce.tags && ce.tags.length ? small(ce.tags.join(', ')) : ''}`;
    return `<li class="pdf"><div><span class="fname">${esc(p.name)}</span><br><span class="muted small">${(p.bytes / 1024 / 1024).toFixed(1)} MB · ${esc(fmtDate(p.mtime))}${pmid ? ` · <a href="https://pubmed.ncbi.nlm.nih.gov/${esc(pmid)}/" target="_blank" rel="noopener">PMID ${esc(pmid)}</a>` : ''}${r && r.run_id === 'legacy' ? ' · legacy import' : ''}</span></div>
      <div class="marks">${marks}</div></li>`;
  }).join('');
  const collegeCopies = pdfs.filter((p) => { const m = manifestByFile.get(p.name); return m && m.source === 'anzca-copy'; }).length;
  const ledgerOnly = d.rows.filter((r) => !pdfs.some((p) => p.name === (r.target || {}).filename));
  const ledgerHtml = ledgerOnly.length ? `<h3>Ledger rows without a PDF on disk</h3><ul class="plain small">${ledgerOnly.map((r) => `<li>${esc(r.pmid)} · ${esc(r.status)} · ${esc((r.target || {}).filename || '')}${r.reason ? ` · ${esc(r.reason)}` : ''}</li>`).join('')}</ul>` : '';
  const uncatalogued = pdfs.length - catalogued - collegeCopies;
  const stale = cat && pdfs.length && uncatalogued > 0 ? `<p class="small warn">${uncatalogued} PDF${uncatalogued === 1 ? '' : 's'} not yet in the catalogue — run the Resources intake (<code>build_catalogue.py</code> → <code>extract_text.py</code> → <code>render_catalogue.py</code>).</p>` : '';
  return `<section class="card resources">
    <h2>In Resources</h2>
    <p class="muted small"><code>${esc(d.topic.folder)}</code>${lib ? ` · ${pdfs.length} PDF${pdfs.length === 1 ? '' : 's'} on disk · ${catalogued} catalogued · ${extracted} with extracted text` : ' · folder not in the library snapshot (nothing downloaded yet)'}</p>
    ${summaryMd ? `<details class="summary" open><summary><h3>SUMMARY.md <span class="muted small">orientation only — never citable</span></h3></summary><div class="md">${miniMd(summaryMd)}</div></details>` : (d.hasSummary ? '<p class="muted small">SUMMARY.md exists but could not be loaded.</p>' : '<p class="muted small">No SUMMARY.md yet — the agent writes it after the downloads land.</p>')}
    ${pdfs.length ? `<h3>PDFs on disk</h3><ul class="plain pdfs">${rows}</ul>` : ''}
    ${stale}
    ${ledgerHtml}
  </section>`;
}

// helper used by resourcesPanel (extracted names live on the world; passed through d)
function world_extracted_has(d, name) {
  return d.extractedNames ? d.extractedNames.has(name) : false;
}

// ---------------------------------------------------------------- token / settings

export const TOKEN_LIST_URL = 'https://github.com/settings/personal-access-tokens';
export const TOKEN_FORM_URL = 'https://github.com/settings/personal-access-tokens/new'
  + '?name=Anaesthetic+Research+dashboard'
  + '&description=Dashboard+at+mitch-deck.github.io%3A+reads+the+research+and+Anaesthetic-Brain+repos+and+writes+ticks+into+reviews%2F*.md'
  + '&expires_in=90&contents=write';

export function viewTokenHelp() {
  return `
  <p>This page reads your private research and Resources repos straight from GitHub, and saves ticks back. It needs a <strong>fine-grained personal access token</strong> stored only in this browser.</p>
  <ol class="small">
    <li><a href="${TOKEN_FORM_URL}" target="_blank" rel="noopener">Open the token form</a> — name, 90-day expiry and <strong>Contents: read and write</strong> are pre-filled.</li>
    <li>Under <em>Repository access</em> choose <em>Only select repositories</em> and pick <strong>both</strong> <code>AnaesthetiC-Research-Assistant</code> and <code>Anaesthetic-Brain</code> (the second one holds Resources; without it the SUMMARY and catalogue views are off).</li>
    <li>Click <em>Generate token</em>, copy it, paste below. Repeat on each device.</li>
  </ol>
  <p class="muted small">Stored in this browser's localStorage on <code>mitch-deck.github.io</code>, which every GitHub Pages site of the account shares. Nothing else is sent anywhere but api.github.com.</p>`;
}
