"""review.md — the per-search log table + tick list, rendered from ranking.json.

The agent writes ranking.json (classes, groups, notes, guideline regions, optional
pin/exclude); this module scores and pre-ticks the download picks (pipeline/preselect.py),
renders the Markdown deterministically and parses ticks back. Invariants enforced at
render time:
  * every ranked id exists in candidates.json (and is not in `excluded`)
  * pins/excludes are well-formed; a twin_pmid exists and is not itself ranked
  * every focused entry has a group (missing → "Other")

Selectable lines are one physical line ending in `<!-- sel pmid=N -->` or
`<!-- sel cid=… -->`; the parser regex is SEL_RE.
"""

import json
import re
from pathlib import Path

from .preselect import PreselectError, REGIONS, choose, format_breakdown, reference_year, triage_focused
from .state import load_json, write_text, utc_now, append_csv

SEL_RE = re.compile(r"^\s*[-*]\s*\[([ xX])\]\s.*<!--\s*sel\s+(pmid|cid)=(\S+)\s*-->\s*$")
FRONT_RE = re.compile(r"^---\n(.*?)\n---\n", re.S)
CLASSES = ("overview", "guideline", "focused", "anzca")

SEARCH_LOG_COLUMNS = ["run_id", "domain", "category", "item", "n", "pmid", "link", "title", "tier",
                      "strands", "journal", "year", "first_author", "doi", "pmcid", "oa", "publisher",
                      "cited_by", "class", "preselected"]


class RankingError(ValueError):
    pass


def _md_cell(text):
    return re.sub(r"\s+", " ", str(text or "")).replace("|", "\\|").strip()


def _oa_icon(rec):
    oa = rec.get("oa") or {}
    if oa.get("is_oa") is True:
        return "🔓"
    if oa.get("is_oa") is False:
        return "🔒"
    return "·"


def _anzca_label(rec):
    """'PG07 Title' without repeating a code the title already starts with."""
    code = (rec.get("doc_code") or "").strip()
    title = (rec.get("title") or "").strip()
    if code and title.upper().startswith(code.upper()):
        return title
    return f"{code} {title}".strip() if code else (title or f"{_issuer(rec)} document")


def _issuer(rec):
    """Who published a Tier C document (older candidates files predate the field)."""
    return (rec.get("issuer") or rec.get("journal") or "ANZCA").strip() or "ANZCA"


def _pub_name(rec):
    p = rec.get("publisher")
    return (p.get("name", "") if isinstance(p, dict) else str(p or ""))


def validate(candidates, ranking):
    results = candidates.get("results", [])
    pub = {r["pmid"]: r for r in results if r.get("pmid")}
    anz = {}
    for r in results:
        if r.get("source") == "anzca":
            for k in (r.get("catalogue_id"), r.get("doc_code"), r.get("extracted")):
                if k:
                    anz[k] = r
    excluded = {e["pmid"] for e in candidates.get("excluded", [])}
    errors, warnings = [], []
    seen = set()
    legacy_preselect = False
    for i, e in enumerate(ranking.get("entries", [])):
        cls = e.get("class", "")
        if cls not in CLASSES:
            errors.append(f"entry {i}: class {cls!r} not in {CLASSES}")
        if "preselect" in e:
            legacy_preselect = True
        for flag in ("pin", "exclude"):
            if e.get(flag) is not None and not (isinstance(e[flag], str) and e[flag].strip()):
                errors.append(f"entry {i}: '{flag}' must be a non-empty reason string")
        if e.get("pmid"):
            p = str(e["pmid"])
            if p in excluded:
                errors.append(f"entry {i}: PMID {p} is retracted (in candidates.excluded) — cannot be ranked")
            elif p not in pub:
                errors.append(f"entry {i}: PMID {p} is not in candidates.json")
            if p in seen:
                errors.append(f"entry {i}: PMID {p} listed twice")
            seen.add(p)
            if cls == "anzca":
                errors.append(f"entry {i}: PMID entries cannot be class 'anzca'")
            if e.get("region") and str(e["region"]).lower() not in REGIONS + ("international",):
                errors.append(f"entry {i}: region {e['region']!r} not in {REGIONS}")
            if e.get("scope") and str(e["scope"]).lower() not in ("topic", "general"):
                errors.append(f"entry {i}: scope {e['scope']!r} must be 'topic' or 'general'")
            twin = str(e.get("twin_pmid") or "")
            if twin and twin not in pub:
                errors.append(f"entry {i}: twin_pmid {twin} is not in candidates.json")
        elif e.get("cid"):
            if e["cid"] not in anz:
                errors.append(f"entry {i}: cid {e['cid']!r} is not a Tier C record in candidates.json")
            if cls != "anzca":
                warnings.append(f"entry {i}: cid entries should be class 'anzca' (got {cls!r}); coerced")
                e["class"] = "anzca"
        else:
            errors.append(f"entry {i}: needs 'pmid' or 'cid'")
        if cls == "focused" and not e.get("group"):
            warnings.append(f"entry {i}: focused entry without group → 'Other'")
            e["group"] = "Other"
    if legacy_preselect:
        warnings.append("ranking.json carries legacy 'preselect' flags — ignored; picks are scored (see 'Why these picks')")
    return errors, warnings


def render(cfg, candidates, ranking):
    topic = candidates["topic"]
    pcfg = cfg.preselect
    errors, warnings = validate(candidates, ranking)
    if errors:
        raise RankingError("\n".join(errors))
    try:
        picks, pick_warnings = choose(pcfg, candidates, ranking)
    except PreselectError as e:
        raise RankingError(str(e))
    results = candidates.get("results", [])
    pub = {r["pmid"]: r for r in results if r.get("pmid")}
    anz_by_key = {}
    for r in results:
        if r.get("source") == "anzca":
            for k in (r.get("catalogue_id"), r.get("doc_code"), r.get("extracted")):
                if k:
                    anz_by_key[k] = r
    entries = ranking.get("entries", [])
    ranked_pmids = [str(e["pmid"]) for e in entries if e.get("pmid")]
    star = {p["pmid"]: p["star"] for p in picks}
    preselected = [p["pmid"] for p in picks]
    noun = topic.get("noun", "topic")
    slots = int(pcfg["overview_slots"]) + int(pcfg["guideline_slots"]) + int(pcfg.get("free_slots", 0))
    cand_rel = f"runs/{topic['domain']}/{topic['category']}/{topic['item']}/candidates.json"

    L = ["---",
         f"run_id: {candidates['run_id']}",
         f"domain: {topic['domain']}",
         f"category: {topic['category']}",
         f"item: {topic['item']}",
         f"candidates: {cand_rel}",
         f"folder: {topic.get('folder', '')}",
         f"preselected: {','.join(preselected)}",
         "status: open",
         f"created: {utc_now()}",
         "collected: ",
         "reviewed: ",
         "---",
         f"# {topic['item']} — literature review ({topic['domain']} / {topic['category']})",
         "",
         f"> Target folder: `{topic.get('folder', '')}`  ",
         f"> Tick `[x]` to download; untick to skip. The scored picks (⭐, up to {slots}: "
         f"{pcfg['overview_slots']} overviews + {pcfg['guideline_slots']} guideline, no filler) are pre-ticked — "
         "see **Why these picks** for each score. Edit only the boxes; everything else is regenerated.",
         ""]
    if ranking.get("tier_a_note"):
        L += [f"> **Note:** {ranking['tier_a_note']}", ""]

    def sel_line(e):
        r = pub[str(e["pmid"])]
        n = star.get(r["pmid"])
        box = "x" if n else " "
        note = f" — *{_md_cell(e.get('note'))}*" if e.get("note") else ""
        cited = r.get("cited_by_count")
        cited_s = f" — {cited} cites" if isinstance(cited, int) else ""
        tag = f" ⭐{n}" if n else ""
        return (f"- [{box}] **{r.get('year', '')} — {_md_cell(r.get('first_author'))} — {_md_cell(r.get('journal'))}** — "
                f"{_md_cell(r.get('title'))} — Tier {r.get('tier', '?')} — {_oa_icon(r)}{cited_s}{note}{tag} "
                f"<!-- sel pmid={r['pmid']} -->")

    L += [f"## Selection — tick to download ({len(picks)} scored pick(s) pre-ticked)", ""]
    L += [f"### Whole-{noun} overviews", ""]
    ov = [e for e in entries if e.get("class") == "overview"]
    L += [sel_line(e) for e in ov] or ["_none ranked_"]
    L += ["", "### Major guidelines", ""]
    gl = [e for e in entries if e.get("class") == "guideline"]
    L += [sel_line(e) for e in gl] or ["_none — no large guideline covers this topic_"]
    L += ["", "### Focused adjuncts", ""]
    fo = [e for e in entries if e.get("class") == "focused"]
    cap = int(pcfg.get("focused_per_group", 0) or 0)
    ref_year = reference_year(candidates)
    trimmed = []   # (group, entry) beyond the per-theme cap → listed under "Other retrieved"
    if fo:
        groups = []
        for e in fo:
            if e["group"] not in groups:
                groups.append(e["group"])
        for g in groups:
            kept, dropped = triage_focused(pcfg, pub, [e for e in fo if e["group"] == g], ref_year, cap)
            trimmed += [(g, e) for e in dropped]
            L += [f"#### {g}", ""] + [sel_line(e) for e in kept] + [""]
    else:
        L += ["_none ranked_", ""]
    L += ["### College and society documents (Tier C — ANZCA and Association of Anaesthetists documents "
          "already in Resources; a tick = copy the PDF into the topic folder and cite it in SUMMARY.md)", ""]
    az = [e for e in entries if e.get("class") == "anzca"]
    for e in az:
        r = anz_by_key[e["cid"]]
        pages = ", ".join(f"p.{h['page']}" for h in (r.get("hits") or [])[:3])
        note = f" — *{_md_cell(e.get('note'))}*" if e.get("note") else ""
        L.append(f"- [ ] **{_md_cell(_anzca_label(r))}** — {_md_cell(_issuer(r))} — "
                 f"{pages}{note} <!-- sel cid={r.get('catalogue_id') or r.get('doc_code')} -->")
    if not az:
        L.append("_none relevant_")
    unranked = [r for r in results if r.get("pmid") and r["pmid"] not in ranked_pmids]
    L += ["", "<details><summary>Other retrieved articles — "
             f"{'beyond the ' + str(cap) + '-per-theme focused cap or ' if trimmed else ''}not ranked, "
             f"tick to download anyway ({len(unranked) + len(trimmed)})</summary>", ""]
    for g, e in trimmed:   # full line (note kept, theme prefixed) so the judgement survives the cap
        L.append(sel_line(dict(e, note=f"{g}: {e.get('note') or ''}".rstrip(": "))))
    for r in unranked:
        L.append(f"- [ ] **{r.get('year', '')} — {_md_cell(r.get('first_author'))} — {_md_cell(r.get('journal'))}** — "
                 f"{_md_cell(r.get('title'))} — Tier {r.get('tier', '?')} — {_oa_icon(r)} <!-- sel pmid={r['pmid']} -->")
    L += ["", "</details>", ""]

    # ---- why these picks
    L += [f"## Why these picks — weighted score ({pcfg['overview_slots']} overview slots + "
          f"{pcfg['guideline_slots']} guideline slot; no filler)", "",
          "Tier A first (Anaesthesia and Intensive Care bonus), then recency, then citations; overviews +10; "
          "a guideline about this topic itself outranks a general one; guidelines ANZ/UK > US/international > EU. "
          "Points are configured in `config/pipeline.json` → `preselect`."
          + (f" Focused adjuncts are capped at {cap} per theme by the same score (pinned entries always stay); "
             f"the {len(trimmed)} beyond the cap are listed under \"Other retrieved articles\"." if trimmed else ""), ""]
    for p in picks:
        r = p["rec"]
        L.append(f"- ⭐{p['star']} **{r.get('year', '')} — {_md_cell(r.get('first_author'))} — {_md_cell(r.get('journal'))}** — "
                 f"{_md_cell(r.get('title'))} — slot: {p['slot']} — **{p['score']}** = {format_breakdown(p['breakdown'])}")
        for n in p["notes"]:
            L.append(f"  - {n}")
    for w in pick_warnings:
        L.append(f"- _{w}_")
    L.append("")

    # ---- search log table
    L += ["## Search log — every article retrieved", "",
          "| # | PMID | Link | Title | Tier | Strands | Journal | Year | First author | OA | Publisher | DOI | PMCID |",
          "|---:|---|---|---|---|---|---|---|---|---|---|---|---|"]
    cls_of = {str(e.get("pmid") or e.get("cid")): e.get("class") for e in entries}
    log_rows = []
    n = 0
    for r in results:
        n += 1
        if r.get("source") == "anzca":
            link = f"`{r.get('extracted', '')}`" + (f" · [web]({r['url']})" if r.get("url") else "")
            issuer = _md_cell(_issuer(r))
            L.append(f"| {n} | — | {link} | {_md_cell(_anzca_label(r))} | C | tierC | {issuer} | "
                     f"{r.get('year', '')} | — | — | {issuer} | — | — |")
            log_rows.append({"n": n, "pmid": "", "link": r.get("extracted", ""), "title": r.get("title", ""),
                             "tier": "C", "strands": "tierC", "journal": issuer, "year": r.get("year", ""),
                             "first_author": "", "doi": "", "pmcid": "", "oa": "", "publisher": issuer,
                             "cited_by": "", "class": cls_of.get(r.get("catalogue_id", ""), ""),
                             "preselected": ""})
            continue
        doi = r.get("doi", "")
        L.append(f"| {n} | {r['pmid']} | [PubMed]({r.get('pubmed_url', '')}) | {_md_cell(r.get('title'))} | "
                 f"{r.get('tier', '?')} | {', '.join(r.get('strands', []))} | {_md_cell(r.get('journal'))} | "
                 f"{r.get('year', '')} | {_md_cell(r.get('first_author'))} | {_oa_icon(r)} | {_md_cell(_pub_name(r))} | "
                 f"{_md_cell(doi)} | {_md_cell(r.get('pmcid'))} |")
        log_rows.append({"n": n, "pmid": r["pmid"], "link": r.get("pubmed_url", ""), "title": r.get("title", ""),
                         "tier": r.get("tier", ""), "strands": ";".join(r.get("strands", [])),
                         "journal": r.get("journal", ""), "year": r.get("year", ""),
                         "first_author": r.get("first_author", ""), "doi": doi, "pmcid": r.get("pmcid", ""),
                         "oa": ("yes" if (r.get("oa") or {}).get("is_oa") else ("no" if (r.get("oa") or {}).get("is_oa") is False else "")),
                         "publisher": _pub_name(r), "cited_by": r.get("cited_by_count", ""),
                         "class": cls_of.get(r["pmid"], ""), "preselected": "yes" if r["pmid"] in preselected else ""})
    if candidates.get("excluded"):
        L += ["", f"**Excluded as retracted ({len(candidates['excluded'])}):** " +
              "; ".join(f"{e['pmid']} ({_md_cell(e.get('title'))[:60]}…)" for e in candidates["excluded"])]

    L += ["", "<details><summary>Queries</summary>", ""]
    for q in candidates.get("queries", []):
        L += [f"- **{q['strand']}** — {q.get('started_at', '')} — {q.get('hits', 0)} fetched of "
              f"{q.get('total_hits', 0)} total" + (f" — journals: {', '.join(q['journals'])}" if q.get("journals") else ""),
              "", "  ```", f"  {q.get('term', '')}", "  ```", ""]
    L += ["</details>", "", "<details><summary>Abstract snippets</summary>", ""]
    for r in results:
        if r.get("pmid"):
            L.append(f"- **{r['pmid']}** — {_md_cell(r.get('abstract_snippet'))}")
    L += ["", "</details>", ""]

    # ---- agent notes
    L += ["## Agent notes", ""]
    mesh = candidates.get("mesh", [])
    L.append("- **MeSH:** " + ("; ".join(m["heading"] for m in mesh) if mesh else "no MeSH match (literal term)")
             + f" — searched as “{topic.get('search_term', '')}”")
    notes = ranking.get("notes") or {}
    if notes.get("mesh_check"):
        L.append(f"- **MeSH check:** {notes['mesh_check']}")
    subs = notes.get("term_substitutions") or topic.get("term_substitutions") or []
    if subs:
        L.append("- **Term substitutions:** " + "; ".join(subs))
    if ranking.get("journals_nominated"):
        L.append("- **Nominated journals:** " + "; ".join(f"{j.get('nlm')} — {j.get('why', '')}" for j in ranking["journals_nominated"]))
    soc = notes.get("society_guidance") or [s.get("family") for s in topic.get("society_guidance", [])]
    if soc:
        L.append("- **Society guidance — consult directly (not in PubMed):** " + "; ".join(soc))
    if notes.get("see_also"):
        L.append(f"- **See also:** {notes['see_also']}")
    if notes.get("other"):
        L.append(f"- {notes['other']}")
    if warnings:
        L += ["", "_Render warnings:_ " + "; ".join(warnings)]
    L.append("")
    return "\n".join(L), log_rows


CARRIED_META = ("status", "created", "collected", "reviewed")


def carry_over(old_text, new_text):
    """Re-rendering an existing review must not undo the user: every tick box whose id the
    old file had keeps the old state (a pre-ticked pick the user unticked stays unticked;
    a user tick stays ticked), ids new to the review keep the render default, and the
    front matter keeps status / created / collected / reviewed. Returns (text, n_kept)."""
    old = {(t["kind"], t["id"]): t["checked"] for t in parse_review_text(old_text)["ticks"]}
    if not old:
        return new_text, 0
    kept = 0
    lines = []
    for line in new_text.split("\n"):
        m = SEL_RE.match(line)
        if m and (m.group(2), m.group(3)) in old:
            want = "x" if old[(m.group(2), m.group(3))] else " "
            line = re.sub(r"^(\s*[-*]\s*\[)[ xX](\])", lambda mm: mm.group(1) + want + mm.group(2), line, count=1)
            kept += 1
        lines.append(line)
    text = "\n".join(lines)
    old_meta = parse_front_matter(old_text)
    fields = {k: old_meta[k] for k in CARRIED_META if old_meta.get(k)}
    if fields:
        text = set_front_matter(text, **fields)
    return text, kept


def render_from_files(cfg, cand_path, ranking_path, out_path=None):
    candidates = load_json(cand_path)
    ranking = load_json(ranking_path)
    topic = candidates["topic"]
    out = Path(out_path) if out_path else cfg.review_path(topic["domain"], topic["category"], topic["item"])
    try:
        text, log_rows = render(cfg, candidates, ranking)
    except RankingError as e:
        print(f"[review] ranking.json rejected:\n{e}")
        return 1
    kept = 0
    if out.exists():
        text, kept = carry_over(out.read_text(encoding="utf-8"), text)
    write_text(out, text)
    # search_log.csv — one block per run_id (skip if this run is already logged)
    log_path = cfg.state_dir / "search_log.csv"
    already = False
    if log_path.exists():
        with log_path.open(encoding="utf-8") as fh:
            already = any(line.startswith(candidates["run_id"] + ",") for line in fh)
    if not already:
        for r in log_rows:
            r.update({"run_id": candidates["run_id"], "domain": topic["domain"],
                      "category": topic["category"], "item": topic["item"]})
        append_csv(log_path, SEARCH_LOG_COLUMNS, log_rows)
    try:
        rel = str(out.relative_to(cfg.repo_root))
    except ValueError:
        rel = str(out)
    parsed = parse_review_text(text)
    print(json.dumps({"review": rel, "entries": len(ranking.get("entries", [])),
                      "preselected": parsed["preselected"], "log_rows": len(log_rows),
                      "ticks_carried_over": kept}))
    return 0


# ------------------------------------------------------------------ Tier C refresh

def refresh_tierc(cfg, cand_path, dry_run=False, extra_terms=()):
    """Re-rank the Tier C collections for an existing run and merge the result into its
    candidates.json — for when new college or society documents arrive in Resources after
    a topic was searched. Existing Tier C records are kept (issuer / url / cite_as filled
    in where an older search lacked them); records for documents the run has not seen are
    appended. PubMed records are untouched. Returns (new_records, updated_count)."""
    from .tierc import rank_anzca, to_candidate_record
    candidates = load_json(cand_path)
    topic = candidates["topic"]
    entry_terms = []
    for m in candidates.get("mesh", []):
        entry_terms.extend(m.get("entry_terms", [])[:6])
    term = topic.get("search_term") or topic["item"]
    # rank deeper than a fresh search does: the run's existing Tier C records already fill
    # the top of the list, and the point here is what sits below them
    limit = 3 * int(cfg.default("tierc_max", 8))
    rows = rank_anzca(cfg, topic["item"], topic.get("aliases", []),
                      extra_terms=[term] + entry_terms + [t for t in extra_terms if t], limit=limit)
    fresh = [to_candidate_record(r) for r in rows]
    results = candidates.get("results", [])
    have = {}
    for r in results:
        if r.get("source") == "anzca":
            for k in (r.get("catalogue_id"), r.get("doc_code"), r.get("extracted")):
                if k:
                    have[k] = r
    new, updated = [], 0
    for rec in fresh:
        old = have.get(rec.get("catalogue_id")) or have.get(rec.get("extracted"))
        if old is None:
            new.append(rec)
            continue
        changed = False
        for k in ("catalogue_id", "doc_code", "issuer", "cite_as", "collection_key", "url", "path", "extracted", "year"):
            if not old.get(k) and rec.get(k):
                old[k] = rec[k]
                changed = True
        if old.get("journal") in (None, "", "ANZCA") and rec.get("issuer") and rec["issuer"] != "ANZCA":
            old["journal"] = old["first_author"] = rec["issuer"]
            changed = True
        if rec.get("collection_key") not in ("", "anzca") and old.get("title") != rec.get("title"):
            old["title"] = rec["title"]   # display title cleaned of the filename's year/issuer suffix
            changed = True
        updated += int(changed)
    if not dry_run and (new or updated):
        candidates["results"] = results + new
        candidates["updated_at"] = utc_now()
        candidates.setdefault("tierc_refreshed_at", []).append(utc_now())
        write_text(cand_path, json.dumps(candidates, indent=2, ensure_ascii=False) + "\n")
    return new, updated


# ------------------------------------------------------------------ parsing

def parse_front_matter(text):
    m = FRONT_RE.match(text)
    meta = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
    return meta


def parse_review_text(text):
    meta = parse_front_matter(text)
    ticks = []
    for line in text.splitlines():
        m = SEL_RE.match(line)
        if m:
            ticks.append({"kind": m.group(2), "id": m.group(3), "checked": m.group(1).lower() == "x"})
    pre = [p for p in (meta.get("preselected") or "").split(",") if p]
    return {"meta": meta, "ticks": ticks, "preselected": pre,
            "checked_pmids": [t["id"] for t in ticks if t["kind"] == "pmid" and t["checked"]],
            "checked_cids": [t["id"] for t in ticks if t["kind"] == "cid" and t["checked"]]}


def parse_review_file(path):
    return parse_review_text(Path(path).read_text(encoding="utf-8"))


def set_front_matter(text, **fields):
    m = FRONT_RE.match(text)
    if not m:
        return text
    lines = m.group(1).splitlines()
    keys = {l.split(":", 1)[0].strip() for l in lines if ":" in l}
    out = []
    for l in lines:
        k = l.split(":", 1)[0].strip() if ":" in l else None
        if k in fields:
            out.append(f"{k}: {fields[k]}")
        else:
            out.append(l)
    for k, v in fields.items():
        if k not in keys:
            out.append(f"{k}: {v}")
    return "---\n" + "\n".join(out) + "\n---\n" + text[m.end():]
