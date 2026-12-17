"""config/seeds.csv — hand-maintained recall safety-net and golden must-find set.

Columns: domain, match, family, year, pmid, society_doc, note
  domain      conditions | procedures | complications | any
  match       pipe-separated phrases; a seed applies to a topic when any phrase, normalised,
              equals the topic's item/alias, or is contained in it (or vice versa, ≥ 2 tokens)
  pmid        the guideline's PMID (blank for a society document that is not in PubMed)
  society_doc "yes" for guidance outside PubMed (ANZCA PS/PG docs, QRH, MHANZ kit, ANZCOR…)
              — listed under "Society guidance — consult directly", never cited as retrieved
"""

import csv

from .naming import norm

COLUMNS = ["domain", "match", "family", "year", "pmid", "society_doc", "note"]


def load_seeds(config):
    path = config.config_dir / "seeds.csv"
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh) if (r.get("match") or "").strip()]


def _phrase_matches(phrase, names):
    p = norm(phrase)
    if not p:
        return False
    ptoks = p.split()
    for n in names:
        if p == n:
            return True
        if len(ptoks) >= 2 and (f" {p} " in f" {n} " or f" {n} " in f" {p} " and len(n.split()) >= 2):
            return True
    return False


def seeds_for_topic(seeds, domain, item, aliases=(), extra_names=()):
    names = [norm(item)] + [norm(a) for a in aliases] + [norm(x) for x in extra_names]
    names = [n for n in names if n]
    out = []
    for s in seeds:
        d = (s.get("domain") or "any").strip().lower()
        if d not in ("any", domain):
            continue
        phrases = [p for p in (s.get("match") or "").split("|") if p.strip()]
        if any(_phrase_matches(p, names) for p in phrases):
            out.append(s)
    return out


def split_seeds(rows):
    """(indexed_pmids, society_docs)"""
    pmids, society = [], []
    for r in rows:
        pmid = (r.get("pmid") or "").strip()
        if pmid.isdigit():
            if pmid not in pmids:
                pmids.append(pmid)
        elif (r.get("society_doc") or "").strip().lower() in ("yes", "y", "true", "1") or not pmid:
            society.append(r)
    return pmids, society
