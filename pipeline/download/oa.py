"""Legitimate open-access retrieval — the v1 waterfall, ported.

Stop at the first byte-verified `%PDF`:
  0. the PDF url Unpaywall/OpenAlex gave us at search time (rec["oa"]["pdf_url"])
  1. Unpaywall best_oa_location url_for_pdf
  2. Europe PMC fullTextPDF
  3. PMC OA pdf
  4. OpenAlex pdf_url
  5. Semantic Scholar openAccessPdf
  6. Crossref application/pdf links (non-Cloudflare publishers)

No HTML-to-PDF rendering, no credentials, no anti-bot circumvention: anything without a
genuine OA PDF is returned as `manual`.
"""

import json
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36")

UNPAYWALL = "https://api.unpaywall.org/v2/"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
OPENALEX = "https://api.openalex.org/works/doi:"
SEMANTIC_SCHOLAR = "https://api.semanticscholar.org/graph/v1/paper/DOI:"
CROSSREF = "https://api.crossref.org/works/"
ELINK = ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/elink.fcgi"
         "?dbfrom=pubmed&cmd=llinks&retmode=json&id=")


def _get(url, timeout=30, accept=None):
    headers = {"User-Agent": UA}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(), r.headers.get("Content-Type", ""), r.geturl()


def _get_json(url, timeout=30):
    data, _, _ = _get(url, timeout=timeout, accept="application/json")
    return json.loads(data)


def is_pdf(blob):
    """A real PDF starts with %PDF (optionally after a UTF-8 BOM/whitespace)."""
    if not blob or len(blob) < 1024:
        return False
    head = blob[:1024].lstrip(b"\xef\xbb\xbf \t\r\n")
    return head[:4] == b"%PDF"


def try_download(url, timeout=45):
    if not url:
        return None
    try:
        blob, _ctype, _ = _get(url, timeout=timeout, accept="application/pdf,*/*")
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, OSError):
        return None
    return blob if is_pdf(blob) else None


def unpaywall_pdf_url(doi, email):
    if not doi or not email:
        return None
    try:
        data = _get_json(f"{UNPAYWALL}{urllib.parse.quote(doi)}?email={urllib.parse.quote(email)}")
    except Exception:
        return None
    if not data.get("is_oa"):
        return None
    return (data.get("best_oa_location") or {}).get("url_for_pdf") or None


def europepmc_lookup(doi, pmid):
    query = f'DOI:"{doi}"' if doi else f"EXT_ID:{pmid} AND SRC:MED"
    url = f"{EPMC}/search?query={urllib.parse.quote(query)}&format=json&pageSize=1&resultType=core"
    try:
        data = _get_json(url)
    except Exception:
        return None
    results = (data.get("resultList") or {}).get("result") or []
    if not results:
        return None
    r = results[0]
    has_pdf = any(ft.get("documentStyle") == "pdf" for ft in (r.get("fullTextUrlList") or {}).get("fullTextUrl", []))
    return (r.get("source"), r.get("id"), r.get("pmcid"), has_pdf or r.get("isOpenAccess") == "Y")


def europepmc_pdf(source, epmc_id):
    if not source or not epmc_id:
        return None
    return try_download(f"{EPMC}/{source}/{epmc_id}/fullTextPDF")


def pmc_pdf(pmcid):
    if not pmcid:
        return None
    pmcid = pmcid if pmcid.upper().startswith("PMC") else f"PMC{pmcid}"
    return try_download(f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/")


def openalex_pdf_url(doi, email):
    if not doi:
        return None
    try:
        suffix = f"?mailto={urllib.parse.quote(email)}" if email else ""
        data = _get_json(f"{OPENALEX}{urllib.parse.quote(doi)}{suffix}")
    except Exception:
        return None
    best = data.get("best_oa_location") or {}
    if best.get("pdf_url"):
        return best["pdf_url"]
    for loc in data.get("locations") or []:
        if loc.get("pdf_url"):
            return loc["pdf_url"]
    return (data.get("open_access") or {}).get("oa_url")


def semanticscholar_pdf_url(doi):
    if not doi:
        return None
    try:
        data = _get_json(f"{SEMANTIC_SCHOLAR}{urllib.parse.quote(doi)}?fields=openAccessPdf")
    except Exception:
        return None
    return ((data.get("openAccessPdf") or {}) or {}).get("url") or None


def crossref_pdf_urls(doi):
    if not doi:
        return []
    try:
        msg = _get_json(f"{CROSSREF}{urllib.parse.quote(doi)}").get("message", {})
    except Exception:
        return []
    urls = []
    for link in msg.get("link") or []:
        if (link.get("content-type") or "").lower() == "application/pdf":
            u = link.get("URL")
            if u and u not in urls:
                urls.append(u)
    return urls


def pubmed_free_resource(pmid):
    """True if PubMed LinkOut flags a free-to-read provider (a hint for the browser stage)."""
    if not pmid:
        return False
    try:
        data = _get_json(f"{ELINK}{urllib.parse.quote(str(pmid))}")
        objs = data["linksets"][0]["idurllist"][0]["objurls"]
    except Exception:
        return False
    return any("free" in " ".join(o.get("attributes", [])).lower() for o in objs)


def resolve_one(rec, email, known_pdf_url=""):
    """(blob_or_None, source, pmcid). Only ever returns a genuine, byte-verified PDF."""
    doi = rec.get("doi") or ""
    pmid = rec.get("pmid") or ""
    pmcid = rec.get("pmcid") or ""

    blob = try_download(known_pdf_url)
    if blob:
        return blob, "search-time-oa", pmcid
    blob = try_download(unpaywall_pdf_url(doi, email))
    if blob:
        return blob, "unpaywall", pmcid
    look = europepmc_lookup(doi, pmid)
    if look:
        source, epmc_id, epmc_pmcid, has_pdf = look
        pmcid = pmcid or (epmc_pmcid or "")
        if has_pdf:
            blob = europepmc_pdf(source, epmc_id)
            if blob:
                return blob, "europepmc", pmcid
    blob = pmc_pdf(pmcid)
    if blob:
        return blob, "pmc", pmcid
    blob = try_download(openalex_pdf_url(doi, email))
    if blob:
        return blob, "openalex", pmcid
    blob = try_download(semanticscholar_pdf_url(doi))
    if blob:
        return blob, "s2", pmcid
    for url in crossref_pdf_urls(doi):
        blob = try_download(url)
        if blob:
            return blob, "crossref", pmcid
    return None, "manual", pmcid
