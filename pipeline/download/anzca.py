"""`download anzca` — file the ticked Tier C documents (ANZCA, Association of Anaesthetists)
into their topic folders.

A Tier C tick lands in `state/anzca_links.jsonl` (`collect`), one row per
`catalogue id × target folder`. This command copies each pending row's PDF from its
collection in Resources (`ANZCA Standards of Practice/…` or `Association of Anaesthetists/…`,
the `path` the catalogue records) into `Medical Research/<Domain>/<Category>/<Item>/`,
keeping the **filename it has in Resources** (CONVENTIONS §1). When the local PDF is
absent on this machine (iCloud not yet downloaded, or a catalogue entry that is
`missing`/`link-only`) and the row carries the document's public web URL, the PDF is
fetched from the issuer's website instead — byte-verified as `%PDF` like every other
download. Anything else stays `manual` with a reason, visible in the JSON summary.

Each filed copy is written into the folder's `manifest.csv` with `source: anzca-copy`
so the Resources intake knows it is a duplicate of an already-catalogued college
document (build_catalogue.py / extract_text.py skip it) and the dashboard can label it.
The copy is for reading in context; citations still go to the original by code and year.

Row fields: cid, doc_code, title, year, issuer, path, extracted, url, folder, domain,
run_id, linked_at, status (pending | filed | manual | skipped), filename, source
(library-copy | anzca-web), filed_at, reason, attempts.
"""

import json
import os
import shutil
import sys
import time
import urllib.error
from pathlib import Path

from ..state import read_jsonl, write_jsonl, utc_now
from .oa import is_pdf

LINKS_NAME = "anzca_links.jsonl"
MANIFEST_SOURCE = "anzca-copy"   # manifest.csv `source` for a college-document copy


def _log(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")


def links_path(cfg):
    return cfg.state_dir / LINKS_NAME


def load_links(cfg):
    return read_jsonl(links_path(cfg))


def save_links(cfg, links):
    write_jsonl(links_path(cfg), links)


def link_status(link):
    """Rows written before statuses existed are pending."""
    return link.get("status") or "pending"


def manifest_rows(links, folder_rel):
    """manifest.csv rows (v1 column layout) for the college copies filed into one folder."""
    out = []
    for l in links:
        if l.get("folder") == folder_rel and link_status(l) == "filed" and l.get("filename"):
            issuer = l.get("issuer") or "ANZCA"
            out.append({"pmid": "", "year": l.get("year", ""), "first_author": issuer, "journal": issuer,
                        "doi": "", "filename": l["filename"], "status": "filed", "source": MANIFEST_SOURCE,
                        "pubmed_url": "", "best_link": l.get("url", ""), "free_resource": ""})
    return out


def folder_complete(links, folder_rel):
    """(has_rows, all_done) for the college copies targeting one folder."""
    mine = [l for l in links if l.get("folder") == folder_rel]
    return bool(mine), all(link_status(l) in ("filed", "skipped", "unavailable") for l in mine)


# ------------------------------------------------------------------ sources

def _icloud_evicted(path):
    """macOS keeps an evicted iCloud file as `.<name>.icloud` beside where it would be."""
    return (path.parent / f".{path.name}.icloud").exists()


def local_source(cfg, link):
    """(path|None, reason) — the college PDF in Resources for this row, if it is on disk."""
    rel = (link.get("path") or "").strip()
    if not rel:
        return None, "no path recorded"
    p = cfg.resources_root / rel
    if p.exists():
        try:
            with p.open("rb") as fh:
                head = fh.read(2048)
        except OSError as e:
            return None, f"unreadable: {e}"
        if not is_pdf(head):
            return None, "library file is not a PDF"
        return p, ""
    if _icloud_evicted(p):
        return None, "library copy is in iCloud but not downloaded on this machine"
    return None, "library copy missing on disk"


def fetch_web(cfg, url, timeout=60):
    """(pdf_bytes|None, note) from the public ANZCA website. Uses the same UA and spacing
    as `anzca refresh`."""
    from ..anzca_refresh import _fetch, _load_sources
    sources = _load_sources(cfg)
    ua = sources.get("user_agent", "Mozilla/5.0")
    try:
        _s, _h, body, _f = _fetch(url, ua, timeout=timeout)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        return None, f"web fetch failed: {str(e)[:120]}"
    if not is_pdf(body):
        return None, "web fetch returned something that is not a PDF"
    time.sleep(float(sources.get("request_spacing_seconds", 0.75)))
    return body, ""


def target_path(cfg, link):
    name = os.path.basename((link.get("path") or "").strip()) or f"{link.get('cid', 'document')}.pdf"
    return cfg.resources_root / link["folder"] / name


def _already_filed(dest):
    if not dest.exists():
        return False
    try:
        with dest.open("rb") as fh:
            return is_pdf(fh.read(2048))
    except OSError:
        return False


# ------------------------------------------------------------------ command

def cmd_anzca(cfg, args, fetch_fn=None):
    """Copy every pending college-document tick into its topic folder.

    `fetch_fn(url) -> (bytes|None, note)` may be injected (tests); the default fetches
    from the ANZCA website. `--retry` re-tries rows left `manual`; `--no-web` never
    touches the network."""
    from .bulk import write_manifest, _refresh_library_snapshot
    links = load_links(cfg)
    retry = bool(getattr(args, "retry", False))
    no_web = bool(getattr(args, "no_web", False))
    dry_run = bool(getattr(args, "dry_run", False))
    todo = [l for l in links if link_status(l) == "pending" or (retry and link_status(l) == "manual")]
    _log(f"[anzca] {len(todo)} college document(s) to file{' (dry run)' if dry_run else ''}")
    done = {"copied": 0, "fetched": 0, "already": 0, "manual": 0, "processed": 0}
    touched = set()
    fetch = fetch_fn or (lambda url: fetch_web(cfg, url))
    for l in todo:
        label = f"{l.get('doc_code') or l.get('cid', '')} {l.get('title', '')}".strip()
        dest = target_path(cfg, l)
        if dry_run:
            _log(f"  would file {label} → {l['folder']}/{dest.name}")
            continue
        done["processed"] += 1
        touched.add(l["folder"])
        l["attempts"] = int(l.get("attempts", 0)) + 1
        if _already_filed(dest):
            _mark(l, "filed", l.get("source") or "on-disk", dest.name)
            done["already"] += 1
            _log(f"  [have] {label} — already in {l['folder']}")
            continue
        src, why = local_source(cfg, l)
        if src is not None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dest))
            _mark(l, "filed", "library-copy", dest.name)
            done["copied"] += 1
            _log(f"  [copy] {label} → {l['folder']}/{dest.name}")
            continue
        url = (l.get("url") or "").strip()
        if url and not no_web:
            blob, note = fetch(url)
            if blob:
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("wb") as fh:
                    fh.write(blob)
                _mark(l, "filed", "anzca-web", dest.name)
                done["fetched"] += 1
                _log(f"  [web]  {label} ({len(blob) // 1024} KB) → {l['folder']}/{dest.name}  ({why})")
                continue
            why = f"{why}; {note}"
        elif url and no_web:
            why = f"{why}; web fetch skipped (--no-web)"
        else:
            why = f"{why}; no web URL known (run `anzca refresh` / `aoa refresh`)"
        l["status"], l["reason"] = "manual", why
        done["manual"] += 1
        _log(f"  [manual] {label} — {why}")
    if not dry_run:
        save_links(cfg, links)
        from .. import ledger as L
        rows = L.load(cfg)
        for f in touched:
            write_manifest(cfg, rows, f, links=links)
        _refresh_library_snapshot(cfg)
    print(json.dumps(dict(done, planned=len(todo), dry_run=dry_run,
                          manual_total=sum(1 for l in links if link_status(l) == "manual")), indent=2))
    return 0


def _mark(link, status, source, filename):
    link["status"] = status
    link["source"] = source
    link["filename"] = filename
    link["filed_at"] = utc_now()
    link.pop("reason", None)
