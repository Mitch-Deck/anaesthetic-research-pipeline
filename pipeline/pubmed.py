"""PubMed E-utilities: MeSH anchoring, query construction, esearch/efetch.

Ported from v1 `pubmed_perioperative_search.py`. The query builders are kept
byte-for-byte (the guideline Paths A/B/C were live-tuned against real misses — the 2022
ESC non-cardiac-surgery guideline, DAS 2015, ASA 2022) so recall does not regress.
Additions: PMCID extraction, retraction detection, and configurable journal sets.
Stdlib only.
"""

import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
USER_AGENT = "anaesthetic-research-pipeline/2.0 (Claude Code; stdlib urllib)"

API_KEY = os.environ.get("NCBI_API_KEY", "").strip()


def set_api_key(key):
    global API_KEY
    API_KEY = (key or "").strip()


def _api_key_params():
    return {"api_key": API_KEY} if API_KEY else {}


def rate_delay():
    return 0.12 if API_KEY else 0.36


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _get_retry(url, tries=3, timeout=30):
    last = None
    for i in range(tries):
        try:
            return _get(url, timeout=timeout)
        except Exception as e:  # noqa: BLE001 — network; retry with backoff
            last = e
            time.sleep(1.0 * (i + 1))
    raise last if last is not None else RuntimeError(f"request failed: {url}")


# ------------------------------------------------------------------ MeSH

def _mesh_norm(text):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def mesh_lookup(condition, max_descriptors=2, retmax=8):
    """Resolve free text to MeSH descriptor(s): [{uid, heading, entry_terms, scope, match}].

    esearch ranks by relevance, which for "pulmonary hypertension" puts the children
    (*Familial Primary Pulmonary Hypertension*) ahead of the parent (*Hypertension,
    Pulmonary*). So fetch a few more candidates and prefer, in order: a heading equal to
    the query, an entry term equal to the query, then esearch order.
    """
    try:
        params = {"db": "mesh", "term": condition, "retmode": "json", "retmax": str(max(retmax, max_descriptors))}
        params.update(_api_key_params())
        ids = json.loads(_get(f"{EUTILS}/esearch.fcgi?" + urllib.parse.urlencode(params))) \
            .get("esearchresult", {}).get("idlist", [])
    except Exception:
        return []
    if not ids:
        return []
    time.sleep(rate_delay())
    try:
        params = {"db": "mesh", "id": ",".join(ids), "retmode": "json"}
        params.update(_api_key_params())
        res = json.loads(_get(f"{EUTILS}/esummary.fcgi?" + urllib.parse.urlencode(params))).get("result", {})
    except Exception:
        return []
    q = _mesh_norm(condition)
    scored = []
    for order, uid in enumerate(ids):
        rec = res.get(uid, {})
        terms = rec.get("ds_meshterms") or []
        if not terms:
            continue
        heading = terms[0]
        if _mesh_norm(heading) == q or _mesh_norm(", ".join(reversed(heading.split(", ")))) == q:
            score, match = 2, "heading"
        elif any(_mesh_norm(t) == q for t in terms[1:]):
            score, match = 1, "entry-term"
        else:
            score, match = 0, "relevance"
        scored.append((-score, order, {"uid": uid, "heading": heading, "entry_terms": terms,
                                        "scope": (rec.get("ds_scopenote") or "").strip(), "match": match}))
    scored.sort(key=lambda t: (t[0], t[1]))
    out = [d for _s, _o, d in scored[:max_descriptors]]
    # If the best is an exact match, do not drag a merely-relevant child along with it.
    if out and out[0]["match"] != "relevance":
        out = [d for d in out if d["match"] != "relevance"] or out[:1]
    return out


def _mesh_tree_numbers(uid):
    try:
        params = {"db": "mesh", "id": uid}
        params.update(_api_key_params())
        txt = _get(f"{EUTILS}/efetch.fcgi?" + urllib.parse.urlencode(params)).decode("utf-8", "replace")
    except Exception:
        return []
    m = re.search(r"Tree Number\(s\):\s*(.+)", txt)
    return [t.strip() for t in m.group(1).split(",") if t.strip()] if m else []


def _mesh_name_for_tree(tree_number):
    try:
        params = {"db": "mesh", "retmode": "json", "retmax": "1", "term": f"{tree_number}[tn]"}
        params.update(_api_key_params())
        ids = json.loads(_get(f"{EUTILS}/esearch.fcgi?" + urllib.parse.urlencode(params))) \
            .get("esearchresult", {}).get("idlist", [])
        if not ids:
            return None
        params = {"db": "mesh", "retmode": "json", "id": ids[0]}
        params.update(_api_key_params())
        res = json.loads(_get(f"{EUTILS}/esummary.fcgi?" + urllib.parse.urlencode(params))).get("result", {})
        terms = res.get(ids[0], {}).get("ds_meshterms") or []
        return terms[0] if terms else None
    except Exception:
        return None


def mesh_top_categories(mesh_records, max_categories=2):
    """Top-level MeSH category heading(s) for resolved descriptors (e.g. Cardiovascular Diseases)."""
    seen_tops, names = [], []
    for rec in mesh_records:
        tns = _mesh_tree_numbers(rec.get("uid", ""))
        rec["tree_numbers"] = tns
        for tn in tns:
            top = tn.split(".")[0]
            if not top or top in seen_tops:
                continue
            seen_tops.append(top)
            time.sleep(rate_delay())
            nm = _mesh_name_for_tree(top)
            if nm and nm not in names:
                names.append(nm)
            if len(names) >= max_categories:
                return names
    return names


# ------------------------------------------------------------------ query builders (v1, unchanged)

PERIOP_CLAUSE = (
    '("perioperative"[Title/Abstract] OR "anaesthesia"[Title/Abstract] OR '
    '"anesthesia"[Title/Abstract] OR "anaesthetic"[Title/Abstract] OR '
    '"anesthetic"[Title/Abstract] OR "intraoperative"[Title/Abstract] OR '
    '"perioperative management"[All Fields])'
)


def build_term(condition, journals, years, mesh_headings=None, periop_filter=True):
    journal_clause = " OR ".join(f'"{j}"[Journal]' for j in journals)
    if mesh_headings:
        mesh_clause = " OR ".join(f'"{h}"[MeSH Terms]' for h in mesh_headings)
        condition_clause = f'({mesh_clause} OR ({condition}))'
    else:
        condition_clause = f'({condition})'
    parts = [condition_clause]
    if periop_filter:
        parts.append(PERIOP_CLAUSE)
    parts.append(f'({journal_clause})')
    term = " AND ".join(parts)
    if years:
        term += f' AND ("last {years} years"[PDat])'
    return term


GUIDELINE_PUBTYPES = (
    '"Practice Guideline"[Publication Type] OR "Guideline"[Publication Type] OR '
    '"Consensus Development Conference"[Publication Type]'
)
GUIDELINE_TITLE = (
    '"guideline"[Title] OR "guidelines"[Title] OR "consensus"[Title] OR '
    '"recommendations"[Title]'
)
PERIOP_STRICT = (
    '"Perioperative Care"[MeSH Terms] OR "perioperative"[Title/Abstract] OR '
    '"peri-operative"[Title/Abstract] OR "noncardiac surgery"[Title/Abstract] OR '
    '"non-cardiac surgery"[Title/Abstract]'
)
PERIOP_TITLE = (
    '"noncardiac surgery"[Title] OR "non-cardiac surgery"[Title] OR '
    '"perioperative"[Title] OR "peri-operative"[Title]'
)
GUIDELINE_TITLE_CRISIS = GUIDELINE_TITLE + ' OR "practice advisory"[Title] OR "practice parameter"[Title]'
CRISIS_ANCHOR = (
    '"anaesthesia"[Title/Abstract] OR "anesthesia"[Title/Abstract] OR '
    '"anaesthetic"[Title/Abstract] OR "anesthetic"[Title/Abstract] OR '
    '"anaesthesiology"[Title/Abstract] OR "anesthesiology"[Title/Abstract] OR '
    '"perioperative"[Title/Abstract] OR "peri-operative"[Title/Abstract] OR '
    '"intraoperative"[Title/Abstract] OR "resuscitation"[Title/Abstract] OR '
    '"crisis"[Title/Abstract]'
)


def _category_title_words(category_headings):
    words = []
    for name in category_headings or []:
        toks = re.split(r"[\s,]+", (name or "").strip())
        if toks and toks[0]:
            w = toks[0].lower()
            if len(w) >= 4 and w not in words:
                words.append(w)
    return words


def _crisis_condition_anchor(crisis_anchors, mesh_headings, condition):
    terms = []
    for a in crisis_anchors or []:
        a = a.strip()
        if not a:
            continue
        terms.append(a if a.endswith("]") else f'"{a}"[Title/Abstract]')
    if terms:
        return " OR ".join(terms)
    if mesh_headings:
        return " OR ".join(f'"{h}"[MeSH Terms]' for h in mesh_headings)
    return f'({condition})'


def build_guideline_term(condition, mesh_headings, category_headings, years, crisis_anchors=None):
    mesh_anchor = " OR ".join(f'"{h}"[MeSH Terms]' for h in (mesh_headings or []))
    cat_words = _category_title_words(category_headings)
    title_anchor = " OR ".join(f'"{w}"[Title]' for w in cat_words)
    cond_a = mesh_anchor or f'({condition})'
    if mesh_anchor and title_anchor:
        cond_b = f'{mesh_anchor} OR {title_anchor}'
    else:
        cond_b = mesh_anchor or title_anchor or f'({condition})'
    path_a = f'(({cond_a}) AND ({PERIOP_STRICT}) AND ({GUIDELINE_PUBTYPES}))'
    path_b = f'(({PERIOP_TITLE}) AND ({GUIDELINE_TITLE}) AND ({cond_b}))'
    paths = [path_a, path_b]
    if crisis_anchors is not None:
        cond_c = _crisis_condition_anchor(crisis_anchors, mesh_headings, condition)
        guide_c = f'({GUIDELINE_PUBTYPES}) OR ({GUIDELINE_TITLE_CRISIS})'
        paths.append(f'(({guide_c}) AND ({cond_c}) AND ({CRISIS_ANCHOR}))')
    term = "(" + " OR ".join(f'({p})' for p in paths) + ")"
    if years:
        term += f' AND ("last {years} years"[PDat])'
    return term


# ------------------------------------------------------------------ search + fetch

def esearch(term, retmax):
    params = {"db": "pubmed", "term": term, "retmax": str(retmax), "retmode": "json", "sort": "relevance"}
    params.update(_api_key_params())
    data = json.loads(_get_retry(f"{EUTILS}/esearch.fcgi?" + urllib.parse.urlencode(params)))
    res = data.get("esearchresult", {})
    return res.get("idlist", []), int(res.get("count", 0) or 0)


def _text(node):
    if node is None:
        return ""
    return "".join(node.itertext()).strip()


def parse_efetch_xml(raw):
    root = ET.fromstring(raw)
    records = []
    for art in root.findall(".//PubmedArticle"):
        pmid = _text(art.find(".//MedlineCitation/PMID")) or _text(art.find(".//PMID"))
        title = _text(art.find(".//ArticleTitle"))
        journal = _text(art.find(".//Journal/ISOAbbreviation")) or _text(art.find(".//Journal/Title"))
        year = _text(art.find(".//JournalIssue/PubDate/Year")) or \
            _text(art.find(".//JournalIssue/PubDate/MedlineDate"))
        if year:
            year = year[:4]
        first_author = ""
        for au in art.findall(".//AuthorList/Author"):
            last = _text(au.find("LastName"))
            initials = _text(au.find("Initials"))
            if last:
                first_author = " ".join(x for x in (last, initials) if x)
                break
            coll = _text(au.find("CollectiveName"))
            if coll:
                first_author = coll  # e.g. a writing committee; naming.build_filename uses its first word
                break
        doi, pmcid = "", ""
        for aid in art.findall(".//ArticleIdList/ArticleId"):
            t = aid.get("IdType")
            if t == "doi" and not doi:
                doi = (aid.text or "").strip()
            elif t == "pmc" and not pmcid:
                pmcid = (aid.text or "").strip()
        if not doi:
            for eloc in art.findall(".//ELocationID"):
                if eloc.get("EIdType") == "doi":
                    doi = (eloc.text or "").strip()
                    break
        abstract_parts = []
        for ab in art.findall(".//Abstract/AbstractText"):
            label = ab.get("Label")
            txt = "".join(ab.itertext()).strip()
            abstract_parts.append(f"{label}: {txt}" if label else txt)
        abstract = " ".join(abstract_parts)
        snippet = (abstract[:400] + "…") if len(abstract) > 400 else abstract
        pub_types = [pt.text for pt in art.findall(".//PublicationType") if pt.text]
        retracted = any(pt.lower() == "retracted publication" for pt in pub_types)
        for cc in art.findall(".//CommentsCorrectionsList/CommentsCorrections"):
            if (cc.get("RefType") or "") == "RetractionIn":
                retracted = True
        mesh_terms = [_text(mh.find("DescriptorName")) for mh in art.findall(".//MeshHeadingList/MeshHeading")]
        records.append({
            "pmid": pmid, "title": title, "journal": journal, "year": year,
            "first_author": first_author, "doi": doi, "pmcid": pmcid,
            "publication_types": pub_types, "mesh_terms": [m for m in mesh_terms if m],
            "abstract": abstract, "abstract_snippet": snippet,
            "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "doi_url": f"https://doi.org/{doi}" if doi else "",
            "retracted": retracted,
        })
    return records


def efetch_details(pmids):
    if not pmids:
        return []
    params = {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"}
    params.update(_api_key_params())
    raw = _get_retry(f"{EUTILS}/efetch.fcgi?" + urllib.parse.urlencode(params), timeout=60)
    return parse_efetch_xml(raw)


def fetch_all(pmids, batch=50):
    out = []
    for i in range(0, len(pmids), batch):
        out.extend(efetch_details(pmids[i:i + batch]))
        time.sleep(rate_delay())
    return out


def search_and_fetch(term, retmax):
    """(records, total_hits) for a PubMed term."""
    ids, total = esearch(term, retmax)
    time.sleep(rate_delay())
    return fetch_all(ids), total
