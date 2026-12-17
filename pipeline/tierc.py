"""Tier C — rank the college and society documents already in Resources for a topic (offline).

Scans the extracted text of every collection in `config/pipeline.json` → `tierc.collections`
(ANZCA professional documents and endorsed guidelines; Association of Anaesthetists
guidelines and the Quick Reference Handbook — `<!-- page N -->` markers), counts
word-boundary phrase hits per page for the topic's term variants, and returns the
best-scoring documents with page numbers and snippets, each tagged with its issuer.
ANZCA background papers (`…BP`) fold into their parent document. No PyYAML: the catalogue
is read with a small line scanner.
"""

import html
import math
import re
from pathlib import Path

from .naming import norm

PAGE_RE = re.compile(r"<!--\s*page\s+(\d+)\s*-->")
DOC_CODE_RE = re.compile(r"^((?:PS|PG|CP|PP)\d{2}(?:\([A-Z]+\))?)(BP)?", re.I)
YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")

# British/American and common spelling variants generated for every term.
_SWAPS = [("anaesth", "anesth"), ("haem", "hem"), ("oedema", "edema"), ("paediatric", "pediatric"),
          ("oesophag", "esophag"), ("foetal", "fetal"), ("ischaemi", "ischemi"), ("hypoxaemi", "hypoxemi"),
          ("anaemi", "anemi"), ("caesarean", "cesarean"), ("faecal", "fecal"), ("tumour", "tumor")]
_STOP = {"of", "and", "the", "for", "in", "to", "with", "or", "a", "an", "acute", "chronic", "management",
         "disease", "disorders", "disorder", "conditions", "condition", "complications", "complication",
         "perioperative", "patient", "patients", "surgery", "surgical", "anaesthesia", "anesthesia"}


def _variants(term):
    base = norm(term)
    if not base:
        return []
    out = {base}
    for a, b in _SWAPS:
        for v in list(out):
            if a in v:
                out.add(v.replace(a, b))
            if b in v:
                out.add(v.replace(b, a))
    return sorted(out)


def _pattern(phrase):
    toks = phrase.split()
    parts = []
    for t in toks:
        t_re = re.escape(t)
        if len(t) > 3:
            t_re += r"(?:s|es)?"  # loose plural
        parts.append(t_re)
    return re.compile(r"\b" + r"[\s\-]+".join(parts) + r"\b", re.I)


def term_patterns(item, aliases=(), extra_terms=()):
    """{display_term: compiled regex} for the item, aliases and extra terms (e.g. MeSH entry terms)."""
    pats = {}
    for t in [item] + list(aliases) + list(extra_terms):
        for v in _variants(t):
            toks = [x for x in v.split() if x not in _STOP] or v.split()
            phrase = " ".join(toks)
            if len(phrase) < 4:
                continue
            pats.setdefault(phrase, _pattern(phrase))
    return pats


# ------------------------------------------------------------------ catalogue

def load_catalogue_index(catalogue_path):
    """extracted-path → {id, title, type, status, path} via a line scanner (no PyYAML).
    PyYAML writes long plain scalars over continuation lines indented deeper than the key
    (`width=100`); YAML folds those breaks into single spaces, and so does this scanner."""
    idx = {}
    if not Path(catalogue_path).exists():
        return idx
    keep = ("title", "type", "status", "path", "extracted", "summary")
    entries = []
    cur, last_key = None, None

    def _unquote(v):
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            return v[1:-1].replace("''", "'")
        return v

    for line in Path(catalogue_path).read_text(encoding="utf-8").splitlines():
        if line.startswith("- id:"):
            cur = {"id": line[5:].strip().strip("'\"")}
            entries.append(cur)
            last_key = None
            continue
        if cur is None:
            continue
        m = re.match(r"^\s{2}(\w+):\s*(.*?)\s*$", line)
        if m:
            k, v = m.groups()
            last_key = k if k in keep else None
            if last_key:
                cur[k] = _unquote(v)
            continue
        if last_key and re.match(r"^\s{4,}\S", line):
            cur[last_key] = _unquote((cur[last_key] + " " + line.strip()).strip())
            continue
        last_key = None
    for e in entries:
        if e.get("extracted"):
            idx[e["extracted"]] = e
    return idx



def _doc_meta(md_path, extracted_rel, cat_idx, collection):
    """Document identity: catalogue fields, the ANZCA code (only meaningful for the ANZCA
    collection — other issuers have no codes), year, and the issuer from the collection."""
    stem = md_path.stem
    m = DOC_CODE_RE.match(stem) if collection.get("key") == "anzca" else None
    code = m.group(1).upper() if m else ""
    is_bp = bool(m and m.group(2))
    entry = cat_idx.get(extracted_rel, {})
    ym = YEAR_RE.findall(stem)
    title = html.unescape(entry.get("title") or stem.replace("-", " ")).replace("\xa0", " ")
    label = collection.get("label", "")
    if label and collection.get("key") != "anzca":
        # `Title - Year - Issuer.pdf` (CONVENTIONS §1) → the catalogue title carries the
        # suffix; show the document's own title and keep the year in its own field
        title = re.sub(r"[\s\-]+(?:(?:19|20)\d{2}|n\.d\.)[\s\-]+" + re.escape(label) + r"\s*$", "", title).strip(" -")
    return {
        "catalogue_id": entry.get("id", ""),
        "title": title,
        "doc_code": code + ("BP" if is_bp else ""),
        "doc_base": code,
        "is_background_paper": is_bp,
        "year": ym[-1] if ym else "",
        "status": entry.get("status", ""),
        "path": entry.get("path", ""),
        "extracted": extracted_rel,
        "collection": md_path.parent.name,
        "collection_key": collection.get("key", ""),
        "issuer": collection.get("label", ""),
        "cite_as": collection.get("cite_as", collection.get("label", "")),
    }


def _excluded(md_path, collection, root):
    rel_parts = md_path.relative_to(root).parts
    for sub in collection.get("exclude_subfolders", []):
        if sub in rel_parts:
            return True
    low = md_path.name.lower()
    return any(p in low for p in collection.get("exclude_filename_patterns", []))


def _documents(config):
    """(md_path, collection) for every rankable extracted document across the collections."""
    for col in config.tierc_collections:
        root = config.resources_root / col.get("extracted_subdir", "")
        if not col.get("extracted_subdir") or not root.exists():
            continue
        for md in sorted(root.rglob("*.md")):
            if not _excluded(md, col, root):
                yield md, col


def rank_anzca(config, item, aliases=(), extra_terms=(), limit=None):
    """Rank every Tier C collection for the topic (the name predates the second collection)."""
    cat_idx = load_catalogue_index(config.resources_root / config.anzca.get("catalogue", "catalogue/catalogue.yaml"))
    pats = term_patterns(item, aliases, extra_terms)
    if not pats:
        return []
    limit = limit or int(config.default("tierc_max", 8))
    rows = []
    for md, col in _documents(config):
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        extracted_rel = md.relative_to(config.resources_root).as_posix()
        meta = _doc_meta(md, extracted_rel, cat_idx, col)
        # split into pages
        pages, last, cur_no = [], 0, 1
        for m in PAGE_RE.finditer(text):
            if m.start() > last:
                pages.append((cur_no, text[last:m.start()]))
            cur_no = int(m.group(1))
            last = m.end()
        pages.append((cur_no, text[last:]))
        n_pages = max(1, len(pages))
        title_text = meta["title"] + " " + md.stem.replace("-", " ")
        title_hits = sum(len(p.findall(title_text)) for p in pats.values())
        total, distinct, page_hits = 0, set(), []
        first_page_distinct = set()
        for pno, body in pages:
            count_here = 0
            for phrase, p in pats.items():
                ms = list(p.finditer(body))
                if ms:
                    distinct.add(phrase)
                    count_here += len(ms)
                    if pno == pages[0][0]:
                        first_page_distinct.add(phrase)
                    if len(page_hits) < 40:
                        s = max(0, ms[0].start() - 60)
                        snippet = re.sub(r"\s+", " ", body[s:ms[0].end() + 60]).strip()
                        page_hits.append((pno, len(ms), snippet))
            total += count_here
        if total == 0 and title_hits == 0:
            continue
        if title_hits == 0 and total < 3:
            continue
        score = (10.0 * title_hits + 5.0 * len(first_page_distinct) + 3.0 * len(distinct)
                 + math.log1p(total) - 0.3 * math.log(n_pages))
        # best pages: by hit count
        by_page = {}
        for pno, cnt, snip in page_hits:
            e = by_page.setdefault(pno, {"page": pno, "hits": 0, "snippet": snip})
            e["hits"] += cnt
        hits = sorted(by_page.values(), key=lambda e: (-e["hits"], e["page"]))[:5]
        rows.append(dict(meta, score=round(score, 2), matched_terms=sorted(distinct),
                         total_hits=total, title_hits=title_hits, pages=n_pages, hits=hits))
    # fold background papers into parents
    parents = {r["doc_base"]: r for r in rows if r["doc_base"] and not r["is_background_paper"]}
    folded = []
    for r in rows:
        if r["is_background_paper"] and r["doc_base"] in parents:
            p = parents[r["doc_base"]]
            p["background_paper_id"] = r["catalogue_id"]
            p["score"] = round(max(p["score"], r["score"] * 0.8), 2)
            continue
        folded.append(r)
    folded.sort(key=lambda r: -r["score"])
    for r in folded:
        r["url"] = _web_url(config, r)
    return folded[:limit]


_URL_CACHE = {}


def _web_url(config, row):
    """The public web copy of a document, from the last website refresh of its collection:
    ANZCA by document code, the Association of Anaesthetists by local file path."""
    key = row.get("collection_key", "")
    if key not in _URL_CACHE:
        urls = {}
        try:
            if key == "anzca":
                from .anzca_refresh import web_urls_by_code
                urls = web_urls_by_code(config)
            elif key == "aoa":
                from .aoa_refresh import web_urls_by_local_file
                urls = web_urls_by_local_file(config)
        except Exception:  # noqa: BLE001
            urls = {}
        _URL_CACHE[key] = urls
    urls = _URL_CACHE[key]
    if key == "anzca":
        return urls.get(row.get("doc_code", ""), "")
    return urls.get(row.get("path", ""), "")


def to_candidate_record(row):
    """Tier C row → candidates.json record (no PMID). `source: anzca` is the schema-2 tag
    for every Tier C record whatever the issuer; `issuer`/`cite_as` say who published it."""
    issuer = row.get("issuer") or "ANZCA"
    return {
        "source": "anzca", "tier": "C", "strands": ["tierC"], "pmid": "",
        "catalogue_id": row["catalogue_id"], "doc_code": row["doc_code"], "title": row["title"],
        "year": row["year"], "path": row["path"], "extracted": row["extracted"], "url": row.get("url", ""),
        "collection": row["collection"], "collection_key": row.get("collection_key", "anzca"),
        "issuer": issuer, "cite_as": row.get("cite_as") or issuer, "status": row["status"],
        "score": row["score"], "matched_terms": row["matched_terms"],
        "hits": row["hits"], "background_paper_id": row.get("background_paper_id", ""),
        "journal": issuer, "first_author": issuer, "doi": "", "abstract": "",
        "abstract_snippet": (row["hits"][0]["snippet"] if row["hits"] else ""),
    }
