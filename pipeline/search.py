"""Run every strand for one topic and write candidates.json (schema 2).

Strands (each records its exact PubMed term, timestamp and hit counts in `queries[]`):
  tierA      Tier A journals, MeSH-anchored, perioperative anchor (unless --no-periop-filter)
  tierB      Tier B journals, MeSH-anchored, perioperative anchor always on
  nominated  the agent's topic-specific journals (kept; tier "other")
  guideline  any journal, Paths A/B (+ Path C with --crisis-anchors), guideline_years window
  seed       config/seeds.csv PMIDs for the topic (recall safety-net) + explicit --seeds
  tierA-wide optional widened Tier A pass (--widen-years) — feeds the overview ladder only
  tierC      local college and society documents — ANZCA, Association of Anaesthetists (no PMID)

Retracted articles are dropped before writing and listed under `excluded`.
"""

import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

from . import pubmed
from .enrich import PublisherCache, enrich_records
from .naming import slug
from .seeds import load_seeds, seeds_for_topic, split_seeds
from .state import utc_now, load_json, write_text
from .tiers import TierIndex, parse_journal_list, dedupe_journals

SCHEMA = 2


def _log(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")


def _run_id(domain, category, item):
    ts = utc_now().replace("-", "").replace(":", "")
    return f"{ts}-{domain}-{slug(category, 30)}-{slug(item, 40)}"


class Merger:
    def __init__(self):
        self.records = OrderedDict()

    def add(self, rec, strand):
        pmid = rec.get("pmid")
        if not pmid:
            return
        if pmid in self.records:
            cur = self.records[pmid]
            if strand not in cur["strands"]:
                cur["strands"].append(strand)
            cur["retracted"] = bool(cur.get("retracted") or rec.get("retracted"))
            return
        rec = dict(rec)
        rec["strands"] = [strand]
        rec["source"] = "pubmed"
        rec["fetched_at"] = utc_now()
        self.records[pmid] = rec


def run_search(cfg, args):
    pubmed.set_api_key(cfg.ncbi_api_key())
    tiers = TierIndex(cfg.journals)
    years = args.years or int(cfg.default("years", 10))
    gyears = args.guideline_years or int(cfg.default("guideline_years", 25))
    max_hits = args.max or int(cfg.default("max_per_strand", 30))
    gmax = int(cfg.default("guideline_max", 40))
    domain, category, item = args.domain, args.category, args.item
    aliases = [a.strip() for a in (args.aliases or "").split("|") if a.strip()]
    nominated = dedupe_journals([], parse_journal_list(args.add_journals))
    nominated = [j for j in nominated if not tiers.is_known(j)]
    term = args.term.strip()
    run_id = _run_id(domain, category, item)
    out_path = Path(args.out) if args.out else cfg.run_dir(domain, category, item) / "candidates.json"

    # ---- MeSH anchoring
    mesh = [] if args.no_mesh else pubmed.mesh_lookup(term)
    headings = [m["heading"] for m in mesh] or None
    if mesh:
        _log("[mesh] " + term + " → " + "; ".join(f"{m['heading']} (D{m['uid'][2:]})" for m in mesh))
    else:
        _log(f"[mesh] no MeSH match for {term!r}; literal term only" if not args.no_mesh else "[mesh] disabled")
    entry_terms = []
    for m in mesh:
        entry_terms.extend(m.get("entry_terms", [])[:6])

    merger = Merger()
    queries = []

    def strand(name, q, retmax, journals):
        started = utc_now()
        try:
            recs, total = pubmed.search_and_fetch(q, retmax)
        except Exception as e:  # noqa: BLE001
            _log(f"[{name}] FAILED: {e}")
            queries.append({"strand": name, "term": q, "years": None, "max": retmax, "journals": journals,
                            "started_at": started, "hits": 0, "total_hits": 0, "error": str(e)})
            return
        for r in recs:
            merger.add(r, name)
        queries.append({"strand": name, "term": q, "max": retmax, "journals": journals,
                        "started_at": started, "hits": len(recs), "total_hits": total})
        _log(f"[{name}] {len(recs)} fetched (PubMed total {total})")

    periop = not args.no_periop_filter
    # `--widen-years N --append` is the overview-ladder step: it adds ONLY the widened
    # Tier A pass to an existing candidates.json (no re-run of the default strands).
    wide_only = bool(args.widen_years and args.append and out_path.exists())
    crisis = None
    if args.crisis_anchors is not None:
        crisis = [a.strip() for a in args.crisis_anchors.split(",") if a.strip()]
    categories = []
    if not wide_only:
        strand("tierA", pubmed.build_term(term, tiers.journals("A"), years, headings, periop), max_hits, tiers.journals("A"))
        if not args.no_tierb:
            strand("tierB", pubmed.build_term(term, tiers.journals("B"), years, headings, True), max_hits, tiers.journals("B"))
        if nominated:
            strand("nominated", pubmed.build_term(term, nominated, years, headings, periop), max_hits, nominated)
        categories = pubmed.mesh_top_categories(mesh) if mesh else []
        if categories:
            _log(f"[mesh-category] {', '.join(categories)}")
        strand("guideline", pubmed.build_guideline_term(term, headings, categories, gyears, crisis_anchors=crisis), gmax, [])
    if args.widen_years:
        strand("tierA-wide", pubmed.build_term(term, tiers.journals("A"), args.widen_years, headings, periop),
               max_hits, tiers.journals("A"))

    # ---- seeds
    seed_rows = []
    society = []
    explicit = []
    if args.seeds and args.seeds.lower() not in ("none", "off") and not wide_only:
        if args.seeds.lower() != "auto":
            explicit = [p.strip() for p in args.seeds.split(",") if p.strip().isdigit()]
        seed_rows = seeds_for_topic(load_seeds(cfg), domain, item, aliases, extra_names=[term])
    seed_pmids, society = split_seeds(seed_rows)
    seed_pmids = [p for p in dict.fromkeys(seed_pmids + explicit)]
    missing_seeds = [p for p in seed_pmids if p not in merger.records]
    if missing_seeds:
        started = utc_now()
        try:
            recs = pubmed.fetch_all(missing_seeds)
            for r in recs:
                merger.add(r, "seed")
            queries.append({"strand": "seed", "term": f"fetch-pmids: {','.join(missing_seeds)}", "max": len(missing_seeds),
                            "journals": [], "started_at": started, "hits": len(recs), "total_hits": len(recs)})
            _log(f"[seed] +{len(recs)} seed guideline(s) folded in")
        except Exception as e:  # noqa: BLE001
            _log(f"[seed] FAILED: {e}")
    for p in seed_pmids:
        if p in merger.records and "seed" not in merger.records[p]["strands"]:
            merger.records[p]["strands"].append("seed")

    # ---- tiers, retraction screen
    records = list(merger.records.values())
    for r in records:
        r["tier"] = tiers.tier_of(r.get("journal", ""))
        r["nominated_journal"] = "nominated" in r["strands"]
    excluded = [r for r in records if r.get("retracted")]
    kept = [r for r in records if not r.get("retracted")]

    # ---- enrichment (append mode: reuse enrichment already stored for known PMIDs)
    existing_doc = load_json(out_path) if (args.append and out_path.exists()) else None
    if existing_doc:
        known = {r["pmid"]: r for r in existing_doc.get("results", []) if r.get("pmid") and r.get("oa")}
        for r in kept:
            k = known.get(r["pmid"])
            if k:
                for f in ("oa", "publisher", "cited_by_count", "openalex_id"):
                    if f in k:
                        r[f] = k[f]
    to_enrich = [r for r in kept if not r.get("oa")]
    if not args.no_enrich and to_enrich:
        cache = PublisherCache(cfg.state_dir / "publishers.json")
        _log(f"[enrich] {len(to_enrich)} record(s) via OpenAlex/Unpaywall …")
        enrich_records(to_enrich, cfg.unpaywall_email(), cache, log=_log)
        newly = [r for r in kept if r.get("retracted")]
        if newly:
            excluded.extend(newly)
            kept = [r for r in kept if not r.get("retracted")]
    for r in kept:
        r.pop("retracted", None)
        r.pop("retraction_sources", None)

    # ---- Tier C
    tierc_records = []
    if not args.no_tierc and not wide_only:
        try:
            from .tierc import rank_anzca, to_candidate_record
            rows = rank_anzca(cfg, item, aliases, extra_terms=[term] + entry_terms)
            tierc_records = [to_candidate_record(r) for r in rows]
            by_issuer = {}
            for r in tierc_records:
                by_issuer[r.get("issuer", "ANZCA")] = by_issuer.get(r.get("issuer", "ANZCA"), 0) + 1
            _log(f"[tierC] {len(tierc_records)} college/society document(s)"
                 + (" — " + ", ".join(f"{n} {k}" for k, n in by_issuer.items()) if by_issuer else ""))
        except Exception as e:  # noqa: BLE001
            _log(f"[tierC] FAILED: {e}")

    excluded_out = [{"pmid": r["pmid"], "title": r.get("title", ""), "journal": r.get("journal", ""),
                     "year": r.get("year", ""), "reason": "retracted", "strands": r["strands"],
                     "sources": sorted(set(["pubmed"] + r.get("retraction_sources", [])))} for r in excluded]

    doc = {
        "schema": SCHEMA,
        "run_id": run_id,
        "created_at": utc_now(),
        "topic": {"domain": domain, "category": category, "item": item, "aliases": aliases,
                  "search_term": term, "noun": cfg.noun(domain),
                  "folder": cfg.item_folder_rel(domain, category, item),
                  "term_substitutions": [], "society_guidance": [
                      {"family": s.get("family", ""), "year": s.get("year", ""), "note": s.get("note", "")}
                      for s in society]},
        "mesh": mesh,
        "settings": {"years": years, "guideline_years": gyears, "max_per_strand": max_hits,
                     "periop_filter": periop, "crisis_anchors": crisis, "nominated_journals": nominated,
                     "tier_a_journals": tiers.journals("A"), "tier_b_journals": tiers.journals("B")},
        "queries": queries,
        "seed_pmids": seed_pmids,
        "results": kept + tierc_records,
        "excluded": excluded_out,
    }

    if existing_doc:
        doc = _append(existing_doc, doc)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_text(out_path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")

    summary = summarise(doc, out_path, cfg)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _append(existing, new):
    """Merge a new search document into an existing candidates.json (records by PMID)."""
    by_pmid = OrderedDict((r["pmid"], r) for r in existing.get("results", []) if r.get("pmid"))
    tierc_existing = [r for r in existing.get("results", []) if r.get("source") == "anzca"]
    for r in new["results"]:
        if r.get("source") == "anzca":
            continue
        cur = by_pmid.get(r["pmid"])
        if cur is None:
            by_pmid[r["pmid"]] = r
        else:
            for s in r.get("strands", []):
                if s not in cur.setdefault("strands", []):
                    cur["strands"].append(s)
    tierc_new = [r for r in new["results"] if r.get("source") == "anzca"]
    existing["results"] = list(by_pmid.values()) + (tierc_new or tierc_existing)
    existing["queries"] = existing.get("queries", []) + new["queries"]
    ex_pmids = {e["pmid"] for e in existing.get("excluded", [])}
    existing["excluded"] = existing.get("excluded", []) + [e for e in new["excluded"] if e["pmid"] not in ex_pmids]
    existing["seed_pmids"] = list(dict.fromkeys(existing.get("seed_pmids", []) + new.get("seed_pmids", [])))
    existing["updated_at"] = utc_now()
    existing["appended_run_ids"] = existing.get("appended_run_ids", []) + [new["run_id"]]
    # The header reflects the LATEST resolution the agent chose (a re-run with a corrected
    # term must not leave the first, wrong MeSH mapping on top); history is kept.
    existing.setdefault("mesh_history", []).append({"run_id": existing.get("run_id"), "mesh": existing.get("mesh", []),
                                                    "search_term": existing.get("topic", {}).get("search_term", "")})
    if new.get("mesh"):
        existing["mesh"] = new["mesh"]
    existing["topic"]["search_term"] = new["topic"].get("search_term", existing["topic"].get("search_term"))
    for k, v in new.get("settings", {}).items():
        if v not in (None, [], "") or k not in existing.get("settings", {}):
            existing.setdefault("settings", {})[k] = v
    if new["topic"].get("society_guidance"):
        existing["topic"]["society_guidance"] = new["topic"]["society_guidance"]
    # drop any previously kept record that is now known retracted
    ex_now = {e["pmid"] for e in existing["excluded"]}
    existing["results"] = [r for r in existing["results"] if r.get("pmid", "") not in ex_now]
    return existing


def summarise(doc, out_path, cfg):
    results = doc["results"]
    by_tier, by_strand = {}, {}
    for r in results:
        by_tier[r.get("tier", "?")] = by_tier.get(r.get("tier", "?"), 0) + 1
        for s in r.get("strands", []):
            by_strand[s] = by_strand.get(s, 0) + 1
    present = {r.get("pmid") for r in results}
    golden_missing = [p for p in doc.get("seed_pmids", []) if p not in present]
    oa = sum(1 for r in results if (r.get("oa") or {}).get("is_oa"))
    try:
        rel = str(out_path.relative_to(cfg.repo_root))
    except ValueError:
        rel = str(out_path)
    return {
        "run_id": doc["run_id"], "candidates": rel, "records": len(results),
        "by_tier": by_tier, "by_strand": by_strand, "open_access": oa,
        "excluded_retracted": len(doc.get("excluded", [])),
        "mesh": [m["heading"] for m in doc.get("mesh", [])],
        "seed_pmids": doc.get("seed_pmids", []), "seed_missing": golden_missing,
        "society_guidance": len(doc["topic"].get("society_guidance", [])),
        "queries": [{"strand": q["strand"], "hits": q["hits"], "total_hits": q.get("total_hits", 0)} for q in doc["queries"]],
    }
