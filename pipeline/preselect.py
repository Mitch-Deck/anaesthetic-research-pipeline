"""Weighted, explainable pre-selection of the articles to download (pure; no I/O).

The agent classifies each ranked article (overview / guideline / focused) and, for
guidelines, names the issuing body and region. This module turns deterministic signals
(tier, journal, recency, citations) plus those classes into a score with a printed
breakdown, then fills the slots: up to `overview_slots` overviews, `guideline_slots`
guidelines, and the remainder by highest score of any class. The agent may `pin` or
`exclude` an entry only with a stated reason, which the review prints.

All weights live in config/pipeline.json → "preselect" and default to DEFAULTS.
"""

import re

DEFAULTS = {
    "overview_slots": 3,
    "guideline_slots": 1,
    "free_slots": 0,
    "guideline_scope_points": {"topic": 20, "general": 0},
    "tier_points": {"A": 30, "B": 15, "other": 5},
    "guideline_tier_points": {"A": 15, "B": 12, "other": 10},
    "priority_journals": {"Anaesth Intensive Care": 10},
    "recency_bands": [[1, 20], [3, 16], [5, 12], [10, 8], [15, 4]],
    "citation_bands": [[0, 0], [9, 3], [49, 6], [199, 10], [499, 13]],
    "citation_max_points": 15,
    "class_points": {"overview": 10, "guideline": 0, "focused": 0},
    "near_penalty": -8,
    "region_points": {"anz": 10, "uk": 10, "us": 6, "intl": 6, "eu": 3, "ca": 0, "other": 0},
    "order_points": [8, 4],
    "focused_per_group": 3,
    "region_keywords": [
        ["anz", ["anzca", "anzaag", "anzcor", "australia", "australian", "australasian", "new zealand",
                 "mhanz", "somanz", "csanz", "anz"]],
        ["uk", ["uk", "british", "britain", "nice", "aagbi", "association of anaesthetists",
                "difficult airway society", "das", "royal college", "rcoa", "oaa", "bts"]],
        ["ca", ["canadian", "canada", "ccs"]],
        ["eu", ["esc", "esaic", "esa", "european", "eacts", "emhg", "eaaci", "ers"]],
        ["intl", ["international", "ishlt", "wsph", "world health", "eras society", "isth", "wfsa"]],
        ["us", ["aha", "acc", "american", "asra", "american society of anesthesiologists", "accp",
                "sccm", "aaaai", "acs", "u.s.", "united states"]],
    ],
}

REGIONS = ("anz", "uk", "us", "intl", "eu", "ca", "other")
ELIGIBLE_CLASSES = ("overview", "guideline", "focused")
TIER_RANK = {"A": 0, "B": 1, "other": 2}
_BRACKET_RE = re.compile(r"\((anz|uk|us|eu|ca|intl|international)\b", re.I)


class PreselectError(ValueError):
    pass


def merged_config(raw):
    cfg = {}
    for k, v in DEFAULTS.items():
        cfg[k] = v
    for k, v in (raw or {}).items():
        cfg[k] = v
    return cfg


def _norm_journal(name):
    return " ".join((name or "").lower().replace(".", " ").split())


def _int(v):
    try:
        return int(str(v).strip()[:4]) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _band(value, bands, beyond):
    for limit, pts in bands:
        if value <= limit:
            return pts
    return beyond


def infer_region(entry, rec, pcfg):
    """(region, how). Explicit region wins; otherwise bracketed code in the note, then
    keywords (issuing_body, note, title) in the configured order, then journal prefix."""
    r = (entry.get("region") or "").strip().lower()
    if r in REGIONS:
        return r, "explicit"
    if r == "international":
        return "intl", "explicit"
    note = entry.get("note") or ""
    m = _BRACKET_RE.search(note)
    if m:
        code = m.group(1).lower()
        return ("intl" if code == "international" else code), "note code"
    text = " ".join([entry.get("issuing_body") or "", note, rec.get("title") or ""]).lower()
    for region, kws in pcfg.get("region_keywords", []):
        for kw in kws:
            if re.search(r"(?<![a-z0-9])" + re.escape(kw.lower()) + r"(?![a-z0-9])", text):
                return region, f"keyword '{kw}'"
    j = (rec.get("journal") or "").lower()
    for prefix, region in (("anaesth intensive care", "anz"), ("br j", "uk"), ("can j", "ca"), ("eur ", "eu")):
        if j.startswith(prefix):
            return region, f"journal prefix '{prefix.strip()}'"
    return "other", "unknown"


def score_entry(pcfg, rec, entry, ref_year, order_in_class=0, cites_override=None):
    """(total, breakdown, notes). breakdown = [(label, points)]."""
    cls = entry.get("class", "")
    tier = rec.get("tier") or "other"
    tier = tier if tier in TIER_RANK else "other"
    table = pcfg["guideline_tier_points"] if cls == "guideline" else pcfg["tier_points"]
    parts, notes = [], []
    parts.append((f"tier {tier}", int(table.get(tier, table.get("other", 0)))))

    jn = _norm_journal(rec.get("journal"))
    for name, pts in (pcfg.get("priority_journals") or {}).items():
        if _norm_journal(name) == jn:
            parts.append((f"{name} bonus", int(pts)))
            break

    year = _int(rec.get("year"))
    if year and ref_year:
        age = max(0, int(ref_year) - year)
        parts.append((f"{year} ({age} y)", _band(age, pcfg["recency_bands"], 0)))
    else:
        parts.append(("year unknown", 0))
        notes.append("year unknown")

    cites = cites_override if cites_override is not None else rec.get("cited_by_count")
    cites = cites if isinstance(cites, int) and cites >= 0 else None
    if cites is None:
        parts.append(("cites unknown", 0))
    else:
        parts.append((f"{cites} cites", _band(cites, pcfg["citation_bands"], int(pcfg["citation_max_points"]))))

    cp = int((pcfg.get("class_points") or {}).get(cls, 0))
    if cp:
        parts.append((cls, cp))
    if entry.get("near"):
        parts.append(("near-overview", int(pcfg["near_penalty"])))

    if cls == "guideline":
        scope = (entry.get("scope") or "").strip().lower()
        if scope not in ("topic", "general"):
            scope = "general"
            notes.append("scope not tagged — treated as general (tag `scope: topic` for a guideline about this topic)")
        parts.append((f"{scope}-specific" if scope == "topic" else "general guideline",
                      int((pcfg.get("guideline_scope_points") or {}).get(scope, 0))))
        region, how = infer_region(entry, rec, pcfg)
        parts.append((f"region {region}", int((pcfg.get("region_points") or {}).get(region, 0))))
        if how != "explicit":
            notes.append(f"region {region} inferred from {how}" if region != "other" else "region unknown — tag it")

    op = pcfg.get("order_points") or []
    if order_in_class < len(op) and op[order_in_class]:
        parts.append((f"{'1st' if order_in_class == 0 else '2nd'} in class", int(op[order_in_class])))

    return sum(p for _l, p in parts), parts, notes


def format_breakdown(parts):
    return " · ".join(f"{label} {pts:+d}" if i else f"{label} {pts}" for i, (label, pts) in enumerate(parts))


def reference_year(candidates):
    created = candidates.get("created_at") or candidates.get("updated_at") or ""
    y = _int(created[:4]) if created else None
    if y:
        return y
    years = [_int(r.get("year")) for r in candidates.get("results", []) if r.get("pmid")]
    years = [v for v in years if v]
    return max(years) if years else None


def triage_focused(pcfg, results, entries, ref_year, cap):
    """Keep the `cap` best focused entries of one theme (pinned ones always), by the same
    deterministic score as the picks (tier, priority journal, recency, citations; no class
    or order points). Returns (kept, dropped), each in original agent order."""
    if not cap or len(entries) <= cap:
        return list(entries), []
    scored = []
    for idx, e in enumerate(entries):
        rec = results.get(str(e.get("pmid"))) or {}
        total, _parts, _notes = score_entry(pcfg, rec, dict(e, near=False), ref_year, order_in_class=99)
        year = _int(rec.get("year")) or -1
        cites = rec.get("cited_by_count") if isinstance(rec.get("cited_by_count"), int) else -1
        scored.append((0 if e.get("pin") else 1, -total, TIER_RANK.get(rec.get("tier"), 2), -year, -cites, idx))
    order = sorted(scored)
    keep_idx = {s[-1] for s in order[:cap]} | {i for i, e in enumerate(entries) if e.get("pin")}
    kept = [e for i, e in enumerate(entries) if i in keep_idx]
    dropped = [e for i, e in enumerate(entries) if i not in keep_idx]
    return kept, dropped


def choose(pcfg, candidates, ranking):
    """Return (picks, warnings). Each pick: {pmid, score, breakdown, notes, slot, star, entry}."""
    results = {r["pmid"]: r for r in candidates.get("results", []) if r.get("pmid")}
    ref_year = reference_year(candidates)
    free_slots = int(pcfg.get("free_slots", 0))
    warnings = []
    scored = []
    seen_class_counts = {}
    pinned_pmids = set()
    ranked_pmids = {str(e.get("pmid")) for e in ranking.get("entries", []) if e.get("pmid")}
    for idx, e in enumerate(ranking.get("entries", [])):
        if e.get("pin") and e.get("cid"):
            raise PreselectError(f"entry {idx}: a Tier C document (cid) cannot be pinned for download")
        if not e.get("pmid"):
            continue
        pmid = str(e["pmid"])
        rec = results.get(pmid)
        cls = e.get("class", "")
        if rec is None or cls not in ELIGIBLE_CLASSES:
            continue
        if e.get("pin") and e.get("exclude"):
            raise PreselectError(f"entry {idx} ({pmid}): cannot be both pinned and excluded")
        if e.get("exclude"):
            warnings.append(f"{pmid} excluded by the agent: {e['exclude']}")
            continue
        cites_override = None
        twin = str(e.get("twin_pmid") or "")
        if twin:
            if twin in ranked_pmids:
                raise PreselectError(f"entry {idx} ({pmid}): twin {twin} is itself ranked — rank one copy only")
            t = results.get(twin)
            if t is None:
                raise PreselectError(f"entry {idx} ({pmid}): twin_pmid {twin} is not in candidates.json")
            a, b = rec.get("cited_by_count"), t.get("cited_by_count")
            vals = [v for v in (a, b) if isinstance(v, int)]
            cites_override = max(vals) if vals else None
        order = seen_class_counts.get(cls, 0)
        seen_class_counts[cls] = order + 1
        total, parts, notes = score_entry(pcfg, rec, e, ref_year, order, cites_override)
        if twin:
            notes.append(f"twin {twin} (same guideline, other journal) — citations pooled")
        if e.get("pin"):
            pinned_pmids.add(pmid)
            notes.append(f"pinned by the agent: {e['pin']}")
        year = _int(rec.get("year")) or -1
        cites = rec.get("cited_by_count") if isinstance(rec.get("cited_by_count"), int) else -1
        scored.append({"pmid": pmid, "entry": e, "cls": cls, "score": total, "breakdown": parts, "notes": notes,
                       "sort": (-total, TIER_RANK.get(rec.get("tier"), 2), -year, -cites, idx), "rec": rec})
    scored.sort(key=lambda s: s["sort"])

    picks, used = [], set()
    quota = {"overview": int(pcfg["overview_slots"]), "guideline": int(pcfg["guideline_slots"]), "free": free_slots}

    def take(s, slot):
        picks.append(dict(s, slot=slot))
        used.add(s["pmid"])

    # pins first: own class slot if any, else a free slot, else an extra pick
    for s in scored:
        if s["pmid"] in pinned_pmids:
            if quota.get(s["cls"], 0) > 0:
                quota[s["cls"]] -= 1
                take(s, f"{s['cls']} (pinned)")
            elif quota["free"] > 0:
                quota["free"] -= 1
                take(s, "free (pinned)")
            else:
                take(s, "extra (pinned)")
    for cls in ("overview", "guideline"):
        for s in scored:
            if quota[cls] <= 0:
                break
            if s["cls"] == cls and s["pmid"] not in used:
                quota[cls] -= 1
                take(s, cls)
    for s in scored:
        if quota["free"] <= 0:
            break
        if s["pmid"] not in used:
            quota["free"] -= 1
            take(s, f"free ({s['cls']})")

    n_ov = sum(1 for s in scored if s["cls"] == "overview")
    n_gl = sum(1 for s in scored if s["cls"] == "guideline")
    if n_ov < int(pcfg["overview_slots"]):
        warnings.append(f"only {n_ov} overview(s) ranked for {pcfg['overview_slots']} overview slots — no filler is added")
    if n_gl < int(pcfg["guideline_slots"]):
        warnings.append("no guideline ranked — the guideline slot stays empty" if n_gl == 0 else f"only {n_gl} guideline(s) ranked")
    for n, p in enumerate(sorted(picks, key=lambda p: p["sort"]), start=1):
        p["star"] = n
    picks.sort(key=lambda p: p["star"])
    return picks, warnings
