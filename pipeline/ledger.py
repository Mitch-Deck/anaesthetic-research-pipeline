"""state/selections.jsonl — the global download ledger (one row per pmid × target folder).

This is the contract the bulk downloader consumes. `filename` is computed once when a
row is created (naming.build_filename) and never rebuilt. `selections.csv` is a
generated export of the same rows for spreadsheet use.
"""

from .naming import build_filename, abbrev_map_from_config
from .state import read_jsonl, write_jsonl, write_csv, utc_now

STATUSES = ("pending", "downloaded", "manual", "filed", "skipped", "unavailable")
# unavailable: the user has confirmed the article cannot be obtained (no subscription, no
# OA copy, publisher blocks delivery). It stays in the ledger and the manifest, drops out of
# `download list`/`libkey`, and no longer holds its topic open. `download unavailable --undo`
# returns it to manual; a PDF that turns up later is still filed by `download sweep`.

CSV_COLUMNS = ["key", "status", "selected_by", "domain", "folder", "pmid", "doi", "pmcid", "year",
               "first_author", "journal", "title", "tier", "publisher", "is_oa", "pubmed_url",
               "doi_url", "filename", "source", "selected_at", "filed_at", "run_id", "reason"]


def ledger_path(config):
    return config.state_dir / "selections.jsonl"


def csv_path(config):
    return config.state_dir / "selections.csv"


def load(config):
    return read_jsonl(ledger_path(config))


def save(config, rows):
    rows = sorted(rows, key=lambda r: (r.get("target", {}).get("folder", ""), r.get("pmid", "")))
    write_jsonl(ledger_path(config), rows)
    write_csv(csv_path(config), CSV_COLUMNS, [flatten(r) for r in rows])


def make_key(pmid, folder):
    return f"{pmid}|{folder}"


def flatten(r):
    t = r.get("target") or {}
    links = r.get("links") or {}
    oa = r.get("oa") or {}
    return {
        "key": r.get("key"), "status": r.get("status"), "selected_by": r.get("selected_by"),
        "domain": t.get("domain"), "folder": t.get("folder"), "pmid": r.get("pmid"),
        "doi": r.get("doi"), "pmcid": r.get("pmcid"), "year": r.get("year"),
        "first_author": r.get("first_author"), "journal": r.get("journal"), "title": r.get("title"),
        "tier": r.get("tier"), "publisher": r.get("publisher"),
        "is_oa": "yes" if oa.get("is_oa") else ("no" if oa.get("is_oa") is False else ""),
        "pubmed_url": links.get("pubmed"), "doi_url": links.get("doi"),
        "filename": t.get("filename"), "source": r.get("source"),
        "selected_at": r.get("selected_at"), "filed_at": r.get("filed_at"),
        "run_id": r.get("run_id"), "reason": r.get("reason", ""),
    }


def row_from_record(config, rec, domain, folder, selected_by, run_id, filename=None):
    """Build a ledger row from a candidates.json record for one target folder."""
    abbrevs = abbrev_map_from_config(config.journals)
    pmid = rec.get("pmid", "")
    doi = rec.get("doi", "")
    pub = rec.get("publisher") or {}
    return {
        "key": make_key(pmid, folder),
        "pmid": pmid,
        "doi": doi,
        "pmcid": rec.get("pmcid", ""),
        "title": rec.get("title", ""),
        "year": rec.get("year", ""),
        "first_author": rec.get("first_author", ""),
        "journal": rec.get("journal", ""),
        "tier": rec.get("tier", ""),
        "publisher": pub.get("name", "") if isinstance(pub, dict) else str(pub or ""),
        "links": {
            "pubmed": rec.get("pubmed_url") or (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""),
            "doi": rec.get("doi_url") or (f"https://doi.org/{doi}" if doi else ""),
        },
        "target": {"domain": domain, "folder": folder,
                   "filename": filename or build_filename(rec, abbrevs)},
        "oa": {"is_oa": (rec.get("oa") or {}).get("is_oa"),
               "pdf_url": (rec.get("oa") or {}).get("pdf_url", "")},
        "selected_by": selected_by,
        "selected_at": utc_now(),
        "run_id": run_id,
        "status": "pending",
        "source": "",
        "filed_at": "",
    }


def upsert(rows, new_row):
    """Insert or update by key. Existing status/source/filed_at/filename are preserved
    (a re-tick never resets a downloaded article); selected_by/selected_at refresh only
    while the row is still pending."""
    for i, r in enumerate(rows):
        if r.get("key") == new_row["key"]:
            merged = dict(new_row)
            for k in ("status", "source", "filed_at", "reason"):
                if r.get(k):
                    merged[k] = r[k]
            merged["target"] = dict(new_row["target"])
            if (r.get("target") or {}).get("filename"):
                merged["target"]["filename"] = r["target"]["filename"]
            if r.get("status") not in (None, "", "pending"):
                merged["selected_by"] = r.get("selected_by", merged["selected_by"])
                merged["selected_at"] = r.get("selected_at", merged["selected_at"])
            rows[i] = merged
            return False
    rows.append(new_row)
    return True


def by_pmid(rows):
    out = {}
    for r in rows:
        out.setdefault(r.get("pmid", ""), []).append(r)
    return out
