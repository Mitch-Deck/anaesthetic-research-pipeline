"""`aoa refresh` — the Association of Anaesthetists (UK) guidelines and Quick Reference
Handbook, from the society's public website into Resources.

The site lists every current guideline in the navigation of each page; each guideline page
carries a tab id, and the site's own resource API (config/aoa_sources.json → `api`, with
the tab id in a `TabId` header) returns the record the page is rendered from: title, tags
(year, category, state), `DOI` and `DownloadLink1` — the full-guideline PDF hosted on the
society's server. The Quick Reference Handbook is one complete PDF linked from its page.

Report-only by default: writes state/aoa_index.json and state/aoa_changes.md (new, changed,
vanished, not yet in Resources). `--fetch` saves each byte-verified PDF into
`Resources/Association of Anaesthetists/Guidelines/` (or `…/Quick Reference Handbook/`)
under `Title - Year - Association of Anaesthetists.pdf` (Resources CONVENTIONS §1,
guideline pattern). Existing files are never overwritten; a newer edition online is
reported, not applied. Resources' own intake (build_catalogue → extract_text) then makes
the documents rankable as Tier C. A guideline with no download link (journal-hosted
only) is listed in the report with its DOI for the reader.
"""

import html
import json
import re
import time
import urllib.parse
import urllib.request

from .download.oa import is_pdf
from .state import load_json, save_json, utc_now, write_text

TAB_RE = re.compile(r"tabId`:`(\d+)`|\"tabId\":\s*\"?(\d+)")
YEAR_TAG_PARENT = 29       # site tag group: publication year
CATEGORY_TAG_PARENT = 31   # site tag group: guideline category
STATE_TAG_PARENT = 30      # site tag group: Published / Under review


def _load_sources(config):
    return load_json(config.config_dir / "aoa_sources.json", {})


def _fetch(url, ua, timeout=45, headers=None, method="GET"):
    h = {"User-Agent": ua, "Accept": "*/*"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = b"" if method == "HEAD" else r.read()
        return r.status, dict(r.headers), body, r.geturl()


def _tag(tags, parent):
    for t in tags or []:
        if t.get("ParentTagId") == parent:
            return (t.get("Name") or "").strip()
    return ""


def _fields(record):
    out = {}
    for f in record.get("CustomFields") or []:
        name = f.get("CustomFieldDefinitionName")
        raw = f.get("RawFieldValue")
        if not name:
            continue
        try:
            out[name] = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            out[name] = raw
    return out


def _abs(url, base):
    """Absolute, request-safe URL: the site's download links carry literal spaces
    (`/Portals/0/PDFs/Guidelines PDFs/…`), which http.client refuses. Percent-encode the
    path and query without touching what is already encoded."""
    if not url:
        return ""
    full = urllib.parse.urljoin(base, html.unescape(url.strip()))
    p = urllib.parse.urlsplit(full)
    path = urllib.parse.quote(p.path, safe="/%()!$&'*+,;=:@-._~")
    query = urllib.parse.quote(p.query, safe="=&%()!$'*+,;:@/?-._~")
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, query, ""))


def _year(record_year, title):
    if record_year and record_year.strip().isdigit():
        return record_year.strip()
    m = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", title or "")
    return m[-1] if m else ""


def filename_for(title, year, issuer):
    """`Title - Year - Issuer.pdf` (CONVENTIONS §1 guideline pattern), folder-safe."""
    t = html.unescape(title or "Untitled").replace("/", "-").replace(":", " -").replace("?", "")
    t = re.sub(r"[\x00-\x1f\"<>|*\\]", "", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    if len(t) > MAX_TITLE_CHARS:   # a filename component is capped at 255 bytes; some titles run to 200+
        cut = t[:MAX_TITLE_CHARS]
        t = cut.rsplit(" ", 1)[0] if " " in cut else cut
    t = re.sub(r"[\s,;-]+$", "", t)
    return f"{t or 'Untitled'} - {year or 'n.d.'} - {issuer}.pdf"


MAX_TITLE_CHARS = 120


def list_guideline_pages(sources, log):
    ua = sources.get("user_agent", "Mozilla/5.0")
    _s, _h, body, final = _fetch(sources["seed_page"], ua)
    text = body.decode("utf-8", "replace")
    prefix = re.escape(sources["guideline_url_prefix"])
    pages = sorted(set(html.unescape(u) for u in re.findall(r'href="(' + prefix + r'[^"]+)"', text)))
    skip = tuple(sources.get("skip_page_suffixes", []))
    pages = [p for p in pages if not p.endswith(skip)]
    log(f"[aoa] {len(pages)} guideline page(s) in the site navigation")
    return pages, text


def fetch_record(sources, page_url, log):
    """{page, tab_id, title, year, category, state, doi, download_url, extra_links[]} or None."""
    ua = sources.get("user_agent", "Mozilla/5.0")
    _s, _h, body, final = _fetch(page_url, ua)
    t = body.decode("utf-8", "replace")
    m = TAB_RE.search(t)
    tab = (m.group(1) or m.group(2)) if m else ""
    if not tab:
        log(f"[aoa] no tab id on {page_url}")
        return None
    _s, _h, jb, _f = _fetch(sources["api"], ua, headers={"TabId": tab, "Accept": "application/json"})
    rec = json.loads(jb.decode("utf-8"))
    f = _fields(rec)
    title = html.unescape((rec.get("Title") or "").strip()) or page_url.rsplit("/", 1)[-1].replace("-", " ")
    extras = [_abs(str(f[k]), final) for k in sorted(f) if k.startswith("DownloadLink") and k != "DownloadLink1"
              and f.get(k) and str(f[k]).lower() != "none"]
    return {
        "page": final, "tab_id": tab, "title": title,
        "year": _year(_tag(rec.get("Tags"), YEAR_TAG_PARENT), title),
        "category": _tag(rec.get("Tags"), CATEGORY_TAG_PARENT),
        "state": _tag(rec.get("Tags"), STATE_TAG_PARENT),
        "doi": (str(f.get("DOI") or "")).strip(),
        "download_url": _abs(str(f.get("DownloadLink1") or ""), final) if f.get("DownloadLink1") else "",
        "extra_links": extras,
        "last_updated": rec.get("LastUpdated", ""),
    }


def qrh_record(sources, seed_html, log):
    q = sources.get("qrh") or {}
    if not q.get("page"):
        return None
    text = seed_html
    if q["page"] != sources.get("seed_page"):
        _s, _h, body, _f = _fetch(q["page"], sources.get("user_agent", "Mozilla/5.0"))
        text = body.decode("utf-8", "replace")
    m = re.search(r'href="(' + q.get("pdf_href_pattern", r"/Portals/0/PDFs/QRH/[^\"']*\.pdf[^\"']*") + r')"', text)
    if not m:
        log("[aoa] QRH: no handbook PDF link found on the page")
        return None
    url = _abs(m.group(1), q["page"])
    fname = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
    years = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", fname)
    return {"page": q["page"], "tab_id": "", "title": q.get("title", "Quick Reference Handbook"),
            "year": years[-1] if years else "", "category": "Quick Reference Handbook", "state": "Published",
            "doi": "", "download_url": url, "extra_links": [], "last_updated": "", "is_qrh": True,
            "source_filename": fname}


def _dest(config, sources, rec):
    issuer = sources.get("issuer", "Association of Anaesthetists")
    col = next((c for c in config.tierc_collections if c.get("key") == "aoa"), None)
    root = config.resources_root / (col["source_subdir"] if col else issuer)
    sub = (sources.get("qrh") or {}).get("subdir", "Quick Reference Handbook") if rec.get("is_qrh") \
        else sources.get("guidelines_subdir", "Guidelines")
    return root / sub / filename_for(rec["title"], rec["year"], issuer)


def refresh(config, fetch=False, dry_run=False):
    sources = _load_sources(config)
    if not sources.get("seed_page") or not sources.get("api"):
        print("[aoa] config/aoa_sources.json is missing seed_page/api")
        return 1
    log = lambda m: print(m)  # noqa: E731
    ua = sources.get("user_agent", "Mozilla/5.0")
    spacing = float(sources.get("request_spacing_seconds", 0.75))
    pages, seed_html = list_guideline_pages(sources, log)
    if not pages:
        print("[aoa] no guideline pages found — check seed_page / guideline_url_prefix in config/aoa_sources.json")
        return 1
    state_path = config.state_dir / "aoa_index.json"
    prev = load_json(state_path, {"docs": {}, "checked_at": ""}).get("docs", {})
    if dry_run:
        print(json.dumps({"guideline_pages": len(pages), "previously_known": len(prev),
                          "new_pages": len([p for p in pages if p not in prev])}, indent=2))
        return 0
    now = utc_now()
    docs, failed = {}, []
    for i, url in enumerate(pages):
        try:
            rec = fetch_record(sources, url, log)
        except Exception as e:  # noqa: BLE001 — one page must not end the run
            failed.append(f"{url} — {str(e)[:100]}")
            rec = None
        if rec:
            docs[rec["page"]] = rec
        if (i + 1) % 10 == 0:
            log(f"[aoa] {i + 1}/{len(pages)} pages")
        time.sleep(spacing)
    try:
        q = qrh_record(sources, seed_html, log)
        if q:
            docs[q["page"]] = q
    except Exception as e:  # noqa: BLE001
        failed.append(f"QRH — {str(e)[:100]}")

    new, changed, vanished = [], [], []
    for key, rec in docs.items():
        rec["local_file"] = str(_dest(config, sources, rec).relative_to(config.resources_root))
        old = prev.get(key)
        if old is None:
            rec["first_seen"] = now
            new.append(key)
        else:
            rec["first_seen"] = old.get("first_seen", now)
            if any(old.get(k, "") != rec.get(k, "") for k in ("download_url", "year", "title", "last_updated")):
                changed.append(key)
        rec["last_seen"] = now
    for key, old in prev.items():
        if key not in docs:
            vanished.append(key)
            docs[key] = dict(old, vanished_at=old.get("vanished_at") or now)

    not_local = [k for k, r in docs.items() if not r.get("vanished_at")
                 and not (config.resources_root / r["local_file"]).exists()]
    no_link = [k for k, r in docs.items() if not r.get("vanished_at") and not r.get("download_url")]

    fetched, fetch_failed = [], []
    if fetch:
        for key in not_local:
            rec = docs[key]
            if not rec.get("download_url"):
                continue
            dest = config.resources_root / rec["local_file"]
            if dest.exists():
                continue
            try:
                _s, _h, body, _f = _fetch(rec["download_url"], ua, timeout=90)
            except Exception as e:  # noqa: BLE001 — a bad link is reported, the run goes on
                fetch_failed.append(f"{rec['title']} — {str(e)[:100]}")
                time.sleep(spacing)
                continue
            if is_pdf(body):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(body)
                rec["fetched_at"] = now
                fetched.append(rec["local_file"])
                log(f"[fetch] {dest.name} ({len(body) // 1024} KB)")
            else:
                fetch_failed.append(f"{rec['title']} — not a PDF at {rec['download_url'][:80]}")
            time.sleep(spacing)
        not_local = [k for k in not_local if not (config.resources_root / docs[k]["local_file"]).exists()]

    save_json(state_path, {"checked_at": now, "docs": docs})

    def li(keys):
        return [f"- {docs[k].get('year') or '—'} — {docs[k].get('title')} — <{docs[k].get('download_url') or docs[k].get('page')}>"
                + (f" — DOI {docs[k]['doi']}" if docs[k].get("doi") else "") for k in keys] or ["- none"]

    md = ["# Association of Anaesthetists — guideline changes", "",
          f"_Checked {now}: {len(pages)} guideline pages on the society website"
          f"{' + Quick Reference Handbook' if any(r.get('is_qrh') for r in docs.values()) else ''}_", ""]
    if not prev:
        md += [f"Baseline taken ({len(new)} documents indexed); later runs list what changed.", ""]
    else:
        md += ["## New on the website since last check", ""] + li(new) + \
              ["", "## Changed (title / year / download link / last updated)", ""] + li(changed) + [""]
    md += ["## On the website but not in Resources", ""] + li(not_local) + \
          ["", "## No download link on the website (journal-hosted — consult by DOI)", ""] + li(no_link) + \
          ["", "## No longer listed", ""] + li(vanished) + [""]
    if fetched:
        md += ["## Fetched into Resources", ""] + [f"- `{f}`" for f in fetched] + [""]
    if fetch_failed or failed:
        md += ["## Problems", ""] + [f"- {x}" for x in fetch_failed + failed] + [""]
    write_text(config.state_dir / "aoa_changes.md", "\n".join(md))
    print(json.dumps({"guideline_pages": len(pages), "indexed": len([r for r in docs.values() if not r.get("vanished_at")]),
                      "new": len(new), "changed": len(changed), "vanished": len(vanished),
                      "not_in_resources": len(not_local), "no_download_link": len(no_link),
                      "fetched": len(fetched), "failed": len(fetch_failed) + len(failed),
                      "report": "state/aoa_changes.md"}, indent=2))
    return 0


def web_urls_by_local_file(config):
    """{Resources-relative local path: page or download url} from the last refresh (decorates Tier C rows)."""
    docs = load_json(config.state_dir / "aoa_index.json", {}).get("docs", {})
    out = {}
    for _key, r in docs.items():
        if r.get("local_file") and not r.get("vanished_at"):
            out[r["local_file"]] = r.get("download_url") or r.get("page", "")
    return out
