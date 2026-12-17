"""`anzca refresh` — detect new or updated ANZCA documents on the public website.

Fetches the index pages in config/anzca_sources.json (sitemap fallback), extracts PDF
links and document codes, HEADs each PDF for Last-Modified / Content-Length / ETag,
and writes state/anzca_index.json. The diff against the previous run and against the
Resources catalogue (by document code + year) goes to state/anzca_changes.md.
Report-only by default; `--fetch-new-to-inbox` saves byte-verified PDFs into
Resources/_inbox/anzca/ for the normal Resources intake. ANZCA documents are public.
"""

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from .download.oa import is_pdf
from .state import load_json, save_json, utc_now, write_text
from .tierc import DOC_CODE_RE, YEAR_RE, load_catalogue_index

HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+?\.pdf(?:\?[^"']*)?)["'][^>]*>(.*?)</a>""", re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")


def _load_sources(config):
    p = config.config_dir / "anzca_sources.json"
    return load_json(p, {})


def _fetch(url, ua, timeout=30, method="GET"):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = b"" if method == "HEAD" else r.read()
        return r.status, dict(r.headers), body, r.geturl()


def _code_from(text):
    # No trailing \b: after ")" the next char is usually "-" (both non-word), which would
    # make the optional "(A)" group backtrack and truncate "PG03(A)" to "PG03".
    m = re.search(r"\b((?:PS|PG|CP|PP)\d{2}(?:\([A-Z]+\))?(?:BP)?)(?![A-Za-z0-9])", text or "", re.I)
    return m.group(1).upper() if m else ""


GENERIC_LINK_TEXT = {"", "view", "download", "pdf", "read", "open", "view pdf", "download pdf"}


def canonical_url(url):
    """ANZCA serves each PDF as a 'View' and a 'Download' link (same path, different case
    and query). Key on scheme + host + lower-cased path, query dropped."""
    p = urllib.parse.urlparse(url)
    return urllib.parse.urlunparse((p.scheme.lower(), p.netloc.lower(), p.path.lower(), "", "", ""))


def _title_from_filename(fname):
    stem = re.sub(r"\.pdf$", "", fname, flags=re.I)
    stem = re.sub(r"[-_]+", " ", stem)
    return re.sub(r"\s+", " ", stem).strip()


def scan_index_pages(sources, log):
    """{canonical_url: {url, code, filename, title, page}} from the configured index pages."""
    ua = sources.get("user_agent", "Mozilla/5.0")
    spacing = float(sources.get("request_spacing_seconds", 0.75))
    found = {}
    for page in sources.get("index_pages", []):
        url = page["url"]
        try:
            status, _h, body, final = _fetch(url, ua)
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
            log(f"[index] {page['name']}: FAILED {e}")
            continue
        text = body.decode("utf-8", "replace")
        n = 0
        for m in HREF_RE.finditer(text):
            href, inner = m.group(1), m.group(2)
            pdf = urllib.parse.urljoin(final, html.unescape(href))
            link_text = re.sub(r"\s+", " ", html.unescape(TAG_RE.sub(" ", inner))).strip()
            fname = urllib.parse.unquote(urllib.parse.urlparse(pdf).path.rsplit("/", 1)[-1])
            title = link_text if link_text.lower() not in GENERIC_LINK_TEXT else _title_from_filename(fname)
            code = _code_from(fname) or _code_from(title)
            key = canonical_url(pdf)
            if key not in found:
                found[key] = {"url": pdf, "code": code, "filename": fname, "title": title, "page": page["name"]}
                n += 1
            elif "download=1" not in pdf.lower() and "download=1" in found[key]["url"].lower():
                found[key]["url"] = pdf  # prefer the View link as the canonical url
        log(f"[index] {page['name']}: {n} PDF link(s)")
        time.sleep(spacing)
    if not found and sources.get("sitemap"):
        try:
            _s, _h, body, _f = _fetch(sources["sitemap"], ua)
            root = ET.fromstring(body)
            for loc in root.iter():
                if loc.tag.endswith("loc") and (loc.text or "").lower().endswith(".pdf"):
                    pdf = loc.text.strip()
                    fname = urllib.parse.unquote(pdf.rsplit("/", 1)[-1])
                    found[canonical_url(pdf)] = {"url": pdf, "code": _code_from(fname), "filename": fname,
                                                 "title": _title_from_filename(fname), "page": "sitemap"}
            log(f"[sitemap] {len(found)} PDF url(s)")
        except Exception as e:  # noqa: BLE001
            log(f"[sitemap] FAILED {e}")
    return found


def head_all(found, sources, log, only=None):
    ua = sources.get("user_agent", "Mozilla/5.0")
    spacing = float(sources.get("request_spacing_seconds", 0.75))
    out = {}
    urls = [u for u in found if (only is None or u in only)]
    for i, key in enumerate(urls):
        url = found[key].get("url", key)
        meta = {}
        try:
            _s, h, _b, _f = _fetch(url, ua, method="HEAD")
            meta = {"last_modified": h.get("Last-Modified", ""), "length": h.get("Content-Length", ""),
                    "etag": h.get("ETag", "")}
        except Exception as e:  # noqa: BLE001
            meta = {"last_modified": "", "length": "", "etag": "", "head_error": str(e)[:120]}
        out[key] = meta
        if (i + 1) % 25 == 0:
            log(f"[head] {i + 1}/{len(urls)}")
        time.sleep(spacing)
    return out


def local_docs(config):
    """{code: {year, path, title}} for ANZCA documents already in Resources (by filename code)."""
    idx = load_catalogue_index(config.resources_root / config.anzca.get("catalogue", "catalogue/catalogue.yaml"))
    out = {}
    subdir = config.anzca.get("source_subdir") or next(
        (c["source_subdir"] for c in config.tierc_collections if c.get("key") == "anzca"), "ANZCA Standards of Practice")
    for _ext, e in idx.items():
        p = e.get("path", "")
        if not p.startswith(subdir):
            continue
        fname = p.rsplit("/", 1)[-1]
        m = DOC_CODE_RE.match(fname)
        if not m:
            continue
        code = m.group(1).upper() + ("BP" if m.group(2) else "")
        years = YEAR_RE.findall(fname)
        year = years[-1] if years else ""
        cur = out.get(code)
        if cur is None or year > cur["year"]:
            out[code] = {"year": year, "path": p, "title": e.get("title", "")}
    return out


def refresh(config, fetch_new=False, dry_run=False):
    sources = _load_sources(config)
    if not sources.get("index_pages"):
        print("[anzca] no index pages configured in config/anzca_sources.json")
        return 1
    log = lambda m: print(m)  # noqa: E731
    found = scan_index_pages(sources, log)
    if not found:
        print("[anzca] no PDF links found — check the URLs in config/anzca_sources.json")
        return 1
    state_path = config.state_dir / "anzca_index.json"
    prev = load_json(state_path, {"docs": {}, "checked_at": ""}).get("docs", {})
    first_run = not prev
    if dry_run:
        print(json.dumps({"pdf_links": len(found), "with_code": sum(1 for v in found.values() if v["code"]),
                          "previously_known": len(prev), "new_urls": len([u for u in found if u not in prev])}, indent=2))
        return 0
    heads = head_all(found, sources, log)
    now = utc_now()
    docs = {}
    new, changed, vanished = [], [], []
    for url, info in found.items():
        h = heads.get(url, {})
        entry = dict(info, **h)
        old = prev.get(url)
        if old is None:
            entry["first_seen"] = now
            new.append(url)
        else:
            entry["first_seen"] = old.get("first_seen", now)
            if any(old.get(k, "") != entry.get(k, "") for k in ("last_modified", "length", "etag")) and not entry.get("head_error"):
                changed.append(url)
        entry["last_seen"] = now
        docs[url] = entry
    for url, old in prev.items():
        if url not in docs:
            vanished.append(url)
            docs[url] = dict(old, vanished_at=old.get("vanished_at") or now)

    local = local_docs(config)
    not_local, newer_online = [], []
    for url, e in docs.items():
        if e.get("vanished_at") or not e.get("code"):
            continue
        base = e["code"]
        loc = local.get(base)
        if loc is None:
            not_local.append(url)
        else:
            y = YEAR_RE.findall(e.get("filename", "") + " " + e.get("title", ""))
            if y and loc["year"] and y[-1] > loc["year"]:
                newer_online.append((url, loc["year"], y[-1]))

    save_json(state_path, {"checked_at": now, "docs": docs})
    fetched = []
    if fetch_new:
        inbox = config.resources_root / "_inbox" / "anzca"
        inbox.mkdir(parents=True, exist_ok=True)
        ua = sources.get("user_agent", "Mozilla/5.0")
        for key in sorted(set(not_local) | {u for u, _o, _n in newer_online}):
            url = docs[key].get("url", key)
            fname = docs[key]["filename"] or "document.pdf"
            dest = inbox / fname
            if dest.exists():
                continue
            try:
                _s, _h, body, _f = _fetch(url, ua, timeout=60)
            except Exception as e:  # noqa: BLE001
                log(f"[fetch] {fname}: FAILED {e}")
                continue
            if is_pdf(body):
                dest.write_bytes(body)
                fetched.append(str(dest))
                log(f"[fetch] {fname} ({len(body) // 1024} KB) → _inbox/anzca/")
            else:
                log(f"[fetch] {fname}: not a PDF (skipped)")
            time.sleep(float(sources.get("request_spacing_seconds", 0.75)))

    def li(keys):
        return [f"- {docs[k].get('code') or '—'} — {docs[k].get('title') or docs[k].get('filename')} — "
                f"<{docs[k].get('url', k)}>" for k in keys] or ["- none"]

    md = ["# ANZCA document changes", "", f"_Checked {now}: {len(found)} PDF documents on the ANZCA site; "
          f"{len(local)} coded documents in Resources_", ""]
    if first_run:
        md += [f"Baseline taken ({len(new)} documents indexed); later runs list what changed.", ""]
    else:
        md += ["## New on the website since last check", ""] + li(new) + \
              ["", "## Changed (Last-Modified / size / ETag)", ""] + li(changed) + [""]
    md += ["## On the website but not in Resources (by document code)", ""] + li(not_local) + \
          ["", "## Newer edition online than the copy in Resources", ""] + \
          ([f"- {docs[k]['code']} — Resources has {o}, website has {n} — <{docs[k].get('url', k)}>"
            for k, o, n in newer_online] or ["- none"]) + \
          ["", "## No longer listed", ""] + li(vanished) + [""]
    if fetched:
        md += ["## Fetched to `_inbox/anzca/`", ""] + [f"- {f}" for f in fetched] + [""]
    write_text(config.state_dir / "anzca_changes.md", "\n".join(md))
    print(json.dumps({"pdf_links": len(found), "new": len(new), "changed": len(changed), "vanished": len(vanished),
                      "not_in_resources": len(not_local), "newer_online": len(newer_online), "fetched": len(fetched),
                      "report": "state/anzca_changes.md"}, indent=2))
    return 0


def web_urls_by_code(config):
    """{doc_code: url} from the last refresh (used to decorate Tier C rows)."""
    docs = load_json(config.state_dir / "anzca_index.json", {}).get("docs", {})
    out = {}
    for key, e in docs.items():
        if e.get("code") and not e.get("vanished_at"):
            out.setdefault(e["code"], e.get("url", key))
    return out
