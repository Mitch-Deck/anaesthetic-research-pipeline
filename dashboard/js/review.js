// Pure functions over review.md — a mirror of pipeline/review.py (render + parse).
// No DOM, no network. Selectable lines are one physical line ending in
// `<!-- sel pmid=N -->` / `<!-- sel cid=… -->`; SEL_RE below is a port of the Python
// regex with capture groups arranged so a toggle rewrites only the box character.

export const SEL_RE = /^(\s*[-*]\s*\[)([ xX])(\]\s.*<!--\s*sel\s+(pmid|cid)=(\S+)\s*-->)(\s*)$/;
const FRONT_RE = /^---\n([\s\S]*?)\n---\n/;

// ---------------------------------------------------------------- naming (pipeline/naming.py)

export function norm(text) {
  let t = (text || '').toLowerCase().replace(/&/g, 'and');
  t = t.replace(/\(.*?\)/g, ' ');
  t = t.replace(/[^a-z0-9]+/g, ' ');
  return t.trim().split(/\s+/).filter(Boolean).join(' ');
}

export function topicKey(domain, category, item) {
  return `${domain}|${norm(category)}|${norm(item)}`;
}

// ---------------------------------------------------------------- front matter

export function parseFrontMatter(text) {
  const m = FRONT_RE.exec(text);
  const meta = {};
  if (m) {
    for (const line of m[1].split('\n')) {
      const i = line.indexOf(':');
      if (i > 0) meta[line.slice(0, i).trim()] = line.slice(i + 1).trim();
    }
  }
  return meta;
}

export function setFrontMatter(text, fields) {
  const m = FRONT_RE.exec(text);
  if (!m) return text;
  const lines = m[1].split('\n');
  const keys = new Set(lines.filter((l) => l.includes(':')).map((l) => l.split(':', 1)[0].trim()));
  const out = lines.map((l) => {
    const k = l.includes(':') ? l.slice(0, l.indexOf(':')).trim() : null;
    return k !== null && Object.prototype.hasOwnProperty.call(fields, k) ? `${k}: ${fields[k]}` : l;
  });
  for (const [k, v] of Object.entries(fields)) if (!keys.has(k)) out.push(`${k}: ${v}`);
  return `---\n${out.join('\n')}\n---\n${text.slice(m[0].length)}`;
}

// ---------------------------------------------------------------- ticks

// changes: {id: bool}. Rewrites only the box character of each matching line.
export function applyTicks(text, changes) {
  const ids = new Set(Object.keys(changes));
  if (!ids.size) return text;
  const lines = text.split('\n');
  const applied = new Set();
  let changed = 0;
  for (let i = 0; i < lines.length; i++) {
    const m = SEL_RE.exec(lines[i]);
    if (!m) continue;
    const id = m[5];
    if (!ids.has(id)) continue;
    const box = changes[id] ? 'x' : ' ';
    const next = m[1] + box + m[3] + m[6];
    if (next !== lines[i]) { lines[i] = next; changed++; }
    applied.add(id);
  }
  const missing = [...ids].filter((id) => !applied.has(id));
  if (missing.length) throw new Error(`review no longer contains: ${missing.join(', ')} — reload the page`);
  const out = lines.join('\n');
  if (out.split('\n').length !== text.split('\n').length) throw new Error('tick edit changed the line count — aborted');
  return out;
}

export function tickState(text) {
  const out = {};
  for (const line of text.split('\n')) {
    const m = SEL_RE.exec(line);
    if (m) out[m[5]] = m[2].toLowerCase() === 'x';
  }
  return out;
}

// ---------------------------------------------------------------- item lines

const OA = { '🔓': 'open', '🔒': 'closed', '·': 'unknown' };
const PMID_ITEM_RE = /^\*\*(.*?)\*\*\s+—\s+([\s\S]*?)\s+—\s+Tier (\S+)\s+—\s+(🔓|🔒|·)(?:\s+—\s+(\d+) cites)?(?:\s+—\s+\*([\s\S]*)\*)?$/;
const CID_ITEM_RE = /^\*\*(.*?)\*\*\s+—\s*([\s\S]*?)(?:\s+—\s+\*([\s\S]*)\*)?$/;

function parseItemLine(line, lineIndex) {
  const m = SEL_RE.exec(line);
  if (!m) return null;
  const kind = m[4], id = m[5];
  const checked = m[2].toLowerCase() === 'x';
  // body between "] " and " <!--"
  let body = m[3].replace(/^\]\s+/, '').replace(/\s*<!--\s*sel\s+(pmid|cid)=\S+\s*-->$/, '').trim();
  const item = { id, kind, checked, line: lineIndex, raw: body, star: null, note: '', cites: null, oa: 'unknown' };
  const star = /\s*⭐(\d+)\s*$/.exec(body);
  if (star) { item.star = Number(star[1]); body = body.slice(0, star.index).trim(); }
  if (kind === 'pmid') {
    const pm = PMID_ITEM_RE.exec(body);
    if (pm) {
      const head = pm[1].split(' — ');
      item.year = head[0] || '';
      item.journal = head.length > 1 ? head[head.length - 1] : '';
      item.firstAuthor = head.length > 2 ? head.slice(1, -1).join(' — ') : '';
      item.title = pm[2];
      item.tier = pm[3];
      item.oa = OA[pm[4]] || 'unknown';
      item.cites = pm[5] != null ? Number(pm[5]) : null;
      item.note = pm[6] || '';
      item.parsed = true;
    } else {
      item.parsed = false;
    }
  } else {
    const cm = CID_ITEM_RE.exec(body);
    if (cm) {
      item.label = cm[1];
      item.pages = cm[2] || '';
      item.note = cm[3] || '';
      item.tier = 'C';
      item.parsed = true;
    } else {
      item.parsed = false;
    }
  }
  return item;
}

// ---------------------------------------------------------------- table rows

function splitPipes(line) {
  // split on unescaped '|' (titles carry '\|'); no lookbehind for older Safari
  const cells = [];
  let cur = '';
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (c === '\\' && line[i + 1] === '|') { cur += '|'; i++; continue; }
    if (c === '|') { cells.push(cur); cur = ''; continue; }
    cur += c;
  }
  cells.push(cur);
  return cells.map((s) => s.trim());
}

const LINK_RE = /\[([^\]]*)\]\(([^)]*)\)/;

function parseLogRow(line) {
  const cells = splitPipes(line);
  // leading/trailing empties from the outer pipes
  if (cells.length && cells[0] === '') cells.shift();
  if (cells.length && cells[cells.length - 1] === '') cells.pop();
  if (cells.length < 13) return null;
  const link = LINK_RE.exec(cells[2]);
  return {
    n: Number(cells[0]), pmid: cells[1] === '—' ? '' : cells[1],
    link: link ? link[2] : '', linkText: cells[2],
    title: cells[3], tier: cells[4], strands: cells[5], journal: cells[6], year: cells[7],
    firstAuthor: cells[8], oa: OA[cells[9]] || 'unknown', publisher: cells[10], doi: cells[11], pmcid: cells[12],
  };
}

// ---------------------------------------------------------------- picks

const PICK_RE = /^-\s+⭐(\d+)\s+\*\*(.*?)\*\*\s+—\s+([\s\S]*?)\s+—\s+slot:\s+(\S+)\s+—\s+\*\*(\d+)\*\*\s+=\s+(.*)$/;

// ---------------------------------------------------------------- the parser

const KIND_HEADINGS = [
  [/^### Whole-/, 'overview'],
  [/^### Major guidelines/, 'guideline'],
  [/^### Focused adjuncts/, 'focused'],
  [/^### (ANZCA documents|College and society documents)/, 'anzca'],   // heading renamed 2026-09 when the Association of Anaesthetists joined Tier C
];

export function parseReview(text) {
  const lines = text.split('\n');
  const meta = parseFrontMatter(text);
  meta.preselected = (meta.preselected || '').split(',').map((s) => s.trim()).filter(Boolean);
  const fm = FRONT_RE.exec(text);
  const bodyStart = fm ? fm[0].split('\n').length - 1 : 0;

  const out = {
    meta, title: '', intro: [], tierANote: '', warnings: [],
    selection: [], picks: [], pickWarnings: [], searchLog: [], retracted: '',
    queriesMd: [], snippets: {}, agentNotesMd: [], items: {}, lines, selectionHeading: '', otherCount: null,
  };
  const sections = {};
  function section(kind, heading) {
    if (!sections[kind]) {
      sections[kind] = { kind, heading: heading || kind, groups: [], empty: '' };
      out.selection.push(sections[kind]);
    }
    return sections[kind];
  }
  function group(sec, name) {
    let g = sec.groups.find((x) => x.name === name);
    if (!g) { g = { name, items: [] }; sec.groups.push(g); }
    return g;
  }

  let mode = 'head';        // head | selection | picks | log | queries | snippets | notes | other
  let kind = null;          // current selection kind
  let groupName = '';
  let inDetails = null;     // which <details> we are in
  let lastPick = null;

  for (let i = bodyStart; i < lines.length; i++) {
    const line = lines[i];
    const t = line.trim();

    // ---- structural markers
    if (t.startsWith('# ') && !out.title) { out.title = t.slice(2); continue; }
    if (t.startsWith('## Selection')) { mode = 'selection'; out.selectionHeading = t.slice(3); kind = null; continue; }
    if (t.startsWith('## Why these picks')) { mode = 'picks'; kind = null; continue; }
    if (t.startsWith('## Search log')) { mode = 'log'; kind = null; continue; }
    if (t.startsWith('## Agent notes')) { mode = 'notes'; kind = null; continue; }
    if (/^<details><summary>Other retrieved articles/.test(t)) {
      mode = 'selection'; inDetails = 'other'; kind = 'other';
      const n = /\((\d+)\)<\/summary>/.exec(t);
      out.otherCount = n ? Number(n[1]) : null;
      section('other', 'Other retrieved articles — not ranked');
      continue;
    }
    if (/^<details><summary>Queries/.test(t)) { mode = 'queries'; inDetails = 'queries'; continue; }
    if (/^<details><summary>Abstract snippets/.test(t)) { mode = 'snippets'; inDetails = 'snippets'; continue; }
    if (t === '</details>') { inDetails = null; if (mode === 'selection') kind = null; continue; }
    if (t.startsWith('**Excluded as retracted')) { out.retracted = t; continue; }
    if (t.startsWith('_Render warnings:_')) { out.warnings.push(t.replace(/^_Render warnings:_\s*/, '')); continue; }

    if (mode === 'head') {
      if (t.startsWith('> **Note:**')) out.tierANote = t.replace(/^> \*\*Note:\*\*\s*/, '');
      else if (t.startsWith('>')) out.intro.push(t.replace(/^>\s?/, '').trim());
      continue;
    }

    if (mode === 'selection') {
      let matched = false;
      for (const [re, k] of KIND_HEADINGS) {
        if (re.test(t)) { kind = k; groupName = ''; section(k, t.replace(/^###\s*/, '')); matched = true; break; }
      }
      if (matched) continue;
      if (t.startsWith('#### ')) { groupName = t.slice(5); continue; }
      if (!t) continue;
      if (/^_.*_$/.test(t) && kind) { section(kind).empty = t.replace(/^_|_$/g, ''); continue; }
      const item = parseItemLine(line, i);
      if (item && kind) {
        item.section = kind; item.group = groupName;
        group(section(kind), kind === 'focused' ? (groupName || 'Other') : '').items.push(item);
        out.items[item.id] = item;
      }
      continue;
    }

    if (mode === 'picks') {
      if (!t) continue;
      const pm = PICK_RE.exec(t);
      if (pm) {
        lastPick = { rank: Number(pm[1]), head: pm[2], title: pm[3], slot: pm[4], score: Number(pm[5]),
          breakdown: pm[6].split(' · ').map((s) => s.trim()), notes: [] };
        out.picks.push(lastPick);
      } else if (line.startsWith('  - ') && lastPick) {
        lastPick.notes.push(t.replace(/^-\s*/, ''));
      } else if (/^-\s+_.*_$/.test(t)) {
        out.pickWarnings.push(t.replace(/^-\s+_|_$/g, ''));
      }
      continue;
    }

    if (mode === 'log') {
      if (t.startsWith('|') && !/^\|\s*#/.test(t) && !/^\|-+:?\|/.test(t.replace(/\s/g, ''))) {
        const row = parseLogRow(t);
        if (row) out.searchLog.push(row);
      }
      continue;
    }

    if (mode === 'queries') { out.queriesMd.push(line); continue; }

    if (mode === 'snippets') {
      const sm = /^-\s+\*\*(\S+)\*\*\s+—\s?(.*)$/.exec(t);
      if (sm) out.snippets[sm[1]] = sm[2];
      continue;
    }

    if (mode === 'notes') { if (t) out.agentNotesMd.push(line); continue; }
  }

  // pick → item cross-reference by rank
  for (const p of out.picks) {
    const it = Object.values(out.items).find((x) => x.star === p.rank);
    if (it) { it.pick = p; p.id = it.id; }
  }
  return out;
}

// Convenience: counts used by list pages without holding the whole parse.
export function reviewSummary(text) {
  const meta = parseFrontMatter(text);
  const ticks = tickState(text);
  const ids = Object.keys(ticks);
  const tickedPmids = ids.filter((id) => ticks[id] && !id.includes('/') && /^\d+$/.test(id));
  return {
    meta,
    ticks,
    selectable: ids.length,
    ticked: ids.filter((id) => ticks[id]),
    tickedPmids,
    preselected: (meta.preselected || '').split(',').map((s) => s.trim()).filter(Boolean),
  };
}
