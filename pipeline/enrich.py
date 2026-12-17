"""Per-record enrichment at search time: OA status, citations, retraction, publisher.

  OpenAlex  (one call per DOI)  → cited_by_count, is_retracted, OA pdf url fallback,
                                  publisher (host organisation)
  Unpaywall (one call per DOI)  → is_oa, oa_status, best pdf url, licence  (authoritative)
  Crossref  (only for unknown DOI prefixes, cached in state/publishers.json)

Everything is best-effort: a network failure leaves the field empty, never aborts the
search. Polite pacing between calls.
"""

import json
import re
import time
import urllib.parse
import urllib.request

from .state import load_json, save_json, utc_now

UA = "anaesthetic-research-pipeline/2.0 (mailto:{email})"
UNPAYWALL = "https://api.unpaywall.org/v2/"
OPENALEX = "https://api.openalex.org/works/doi:"
CROSSREF = "https://api.crossref.org/works/"

# DOI prefix → publisher (ported from v1 manual_fetch.py, extended). Unknown prefixes are
# resolved once via Crossref and cached.
PREFIX_PUBLISHER = {
    "10.1097": "Wolters Kluwer (Lippincott)", "10.1213": "Wolters Kluwer (Lippincott)",
    "10.1161": "Wolters Kluwer / AHA", "10.4103": "Wolters Kluwer (Medknow)",
    "10.1093": "Oxford University Press", "10.1016": "Elsevier", "10.1053": "Elsevier",
    "10.1002": "Wiley", "10.1111": "Wiley", "10.1046": "Wiley", "10.1136": "BMJ",
    "10.1007": "Springer", "10.1177": "SAGE", "10.1001": "JAMA Network",
    "10.1056": "NEJM", "10.1183": "European Respiratory Society",
    "10.1186": "BMC (Springer Nature)", "10.1038": "Springer Nature",
    "10.1371": "PLOS", "10.3389": "Frontiers", "10.1017": "Cambridge University Press",
    "10.1080": "Taylor & Francis", "10.1089": "Mary Ann Liebert",
    "10.1002/14651858": "Wiley (Cochrane)", "10.1164": "American Thoracic Society",
    "10.1200": "ASCO", "10.1210": "Endocrine Society", "10.1182": "American Society of Hematology",
    "10.1177/0310057X": "SAGE (Anaesth Intensive Care)",
}
_JOURNAL_PUBLISHER = {"br j anaesth": "Elsevier (BJA)", "bja educ": "Elsevier", "anaesthesia": "Wiley",
                      "anesthesiology": "Wolters Kluwer (Lippincott)", "anesth analg": "Wolters Kluwer (Lippincott)"}


def _get_json(url, email, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA.format(email=email or "unknown"),
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def doi_prefix(doi):
    m = re.match(r"(10\.\d{4,9})/", (doi or "").strip())
    return m.group(1) if m else ""


class PublisherCache:
    def __init__(self, path):
        self.path = path
        self.data = load_json(path, {})
        self.dirty = False

    def get(self, prefix):
        return self.data.get(prefix)

    def put(self, prefix, name):
        if name and self.data.get(prefix) != name:
            self.data[prefix] = name
            self.dirty = True

    def save(self):
        if self.dirty:
            save_json(self.path, self.data)
            self.dirty = False


def unpaywall(doi, email):
    if not doi or not email:
        return None
    try:
        d = _get_json(f"{UNPAYWALL}{urllib.parse.quote(doi)}?email={urllib.parse.quote(email)}", email)
    except Exception:
        return None
    best = d.get("best_oa_location") or {}
    return {
        "is_oa": bool(d.get("is_oa")),
        "oa_status": d.get("oa_status") or "",
        "pdf_url": best.get("url_for_pdf") or "",
        "landing_url": best.get("url") or "",
        "license": best.get("license") or "",
        "checked_at": utc_now(),
        "source": "unpaywall",
    }


def openalex(doi, email):
    if not doi:
        return None
    try:
        suffix = f"?mailto={urllib.parse.quote(email)}" if email else ""
        d = _get_json(f"{OPENALEX}{urllib.parse.quote(doi)}{suffix}", email)
    except Exception:
        return None
    best = d.get("best_oa_location") or {}
    src = (d.get("primary_location") or {}).get("source") or {}
    return {
        "cited_by_count": d.get("cited_by_count"),
        "is_retracted": bool(d.get("is_retracted")),
        "oa_pdf_url": best.get("pdf_url") or (d.get("open_access") or {}).get("oa_url") or "",
        "is_oa": (d.get("open_access") or {}).get("is_oa"),
        "publisher": src.get("host_organization_name") or "",
        "openalex_id": d.get("id") or "",
    }


def crossref_publisher(doi, email):
    if not doi:
        return ""
    try:
        msg = _get_json(f"{CROSSREF}{urllib.parse.quote(doi)}", email).get("message", {})
    except Exception:
        return ""
    return msg.get("publisher") or ""


def publisher_for(rec, cache, email, allow_network=True):
    doi = rec.get("doi", "")
    prefix = doi_prefix(doi)
    if not prefix:
        return {"name": _JOURNAL_PUBLISHER.get((rec.get("journal") or "").lower().strip(), ""),
                "doi_prefix": "", "source": "journal-map"}
    # longest matching hard-coded prefix first
    for p in sorted(PREFIX_PUBLISHER, key=len, reverse=True):
        if doi.startswith(p + "/") or doi.startswith(p):
            return {"name": PREFIX_PUBLISHER[p], "doi_prefix": prefix, "source": "prefix-map"}
    cached = cache.get(prefix)
    if cached:
        return {"name": cached, "doi_prefix": prefix, "source": "crossref-cache"}
    if allow_network:
        name = crossref_publisher(doi, email)
        if name:
            cache.put(prefix, name)
            return {"name": name, "doi_prefix": prefix, "source": "crossref"}
    return {"name": "", "doi_prefix": prefix, "source": ""}


def enrich_records(records, email, cache, pace=0.25, log=None):
    """Mutates records in place: oa{}, publisher{}, cited_by_count, is_retracted (OpenAlex)."""
    for i, rec in enumerate(records):
        doi = rec.get("doi", "")
        oa = openalex(doi, email) if doi else None
        if oa:
            rec["cited_by_count"] = oa.get("cited_by_count")
            rec["openalex_id"] = oa.get("openalex_id", "")
            if oa.get("is_retracted"):
                rec["retracted"] = True
                rec.setdefault("retraction_sources", []).append("openalex")
        up = unpaywall(doi, email) if doi else None
        if up:
            rec["oa"] = up
        elif oa:
            rec["oa"] = {"is_oa": oa.get("is_oa"), "oa_status": "", "pdf_url": oa.get("oa_pdf_url", ""),
                         "landing_url": "", "license": "", "checked_at": utc_now(), "source": "openalex"}
        else:
            rec["oa"] = {"is_oa": None, "oa_status": "", "pdf_url": "", "landing_url": "", "license": "",
                         "checked_at": "", "source": ""}
        pub = publisher_for(rec, cache, email)
        if not pub["name"] and oa and oa.get("publisher"):
            pub = {"name": oa["publisher"], "doi_prefix": doi_prefix(doi), "source": "openalex"}
        rec["publisher"] = pub
        if log and (i + 1) % 10 == 0:
            log(f"[enrich] {i + 1}/{len(records)}")
        time.sleep(pace)
    cache.save()
    return records
