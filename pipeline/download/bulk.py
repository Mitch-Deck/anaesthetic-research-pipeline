"""Ledger-driven bulk retrieval: `download auto | anzca | bulk | libkey | list | sweep | status | seed`.

  auto    collect → anzca → bulk → libkey → reconcile, in one command (the unattended path).
  anzca   the ticked Tier C college documents, copied from the ANZCA library in Resources
          into their topic folders (pipeline/download/anzca.py).
  bulk    OA waterfall for every pending ledger row (grouped by PMID; a guideline selected
          for many topics is fetched once and filed into every target folder). A PDF that
          already exists under Legacy for the same PMID is copied instead of re-fetched.
          Anything without a genuine OA PDF → status `manual`.
  libkey  the manual remainder through LibKey and the ANZCA library proxy in the user's
          own browser session (pipeline/download/libkey.py); success → `filed`.
  list    the manual remainder grouped by publisher, with PubMed + DOI links (LibKey Nomad
          works on both) and the canonical filename.
  sweep   DOI-match new PDFs in ~/Downloads into every target folder (status `filed`).
  status  reconcile the ledger against PDFs on disk (--fix rewrites statuses).
  seed    capture the ~/Downloads baseline before a manual download session.
  unavailable  mark articles the library cannot supply (status `unavailable`, with the
          reason); they leave the manual list and stop holding their topic open, so the
          topic becomes `downloaded`. --undo puts them back to manual.

Every write refreshes the target folder's manifest.csv in the v1 column layout so
Resources' build_catalogue.py keeps reading doi/pmid/url from it; the college copies
filed by `anzca` appear in the same manifest with `source: anzca-copy`.
"""

import json
import os
import sys
import time
from argparse import Namespace
from collections import OrderedDict
from pathlib import Path

from .. import ledger as L
from ..library import write_snapshot
from ..naming import unique_path
from ..state import load_json, save_json, utc_now, Progress
from . import oa, filer
from .anzca import cmd_anzca, folder_complete, load_links, manifest_rows

MANIFEST_COLUMNS = ["pmid", "year", "first_author", "journal", "doi", "filename", "status", "source",
                    "pubmed_url", "best_link", "free_resource"]


def _log(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")


def _csv_escape(v):
    v = "" if v is None else str(v)
    if any(c in v for c in [",", '"', "\n"]):
        return '"' + v.replace('"', '""') + '"'
    return v


def write_manifest(cfg, rows, folder_rel, links=None):
    """manifest.csv for one Resources folder: the ledger rows targeting it plus the college
    copies (`anzca_links.jsonl`, loaded when not given) filed into it."""
    mine = [r for r in rows if (r.get("target") or {}).get("folder") == folder_rel
            and r.get("status") in ("downloaded", "filed", "manual", "skipped", "unavailable")]
    college = manifest_rows(load_links(cfg) if links is None else links, folder_rel)
    if not mine and not college:
        return
    folder = cfg.resources_root / folder_rel
    folder.mkdir(parents=True, exist_ok=True)
    lines = [",".join(MANIFEST_COLUMNS)]
    for r in mine:
        links_ = r.get("links") or {}
        row = {"pmid": r.get("pmid"), "year": r.get("year"), "first_author": r.get("first_author"),
               "journal": r.get("journal"), "doi": r.get("doi"), "filename": r["target"].get("filename"),
               "status": r.get("status"), "source": r.get("source"),
               "pubmed_url": links_.get("pubmed"), "best_link": links_.get("doi") or links_.get("pubmed"),
               "free_resource": r.get("free_resource", "")}
        lines.append(",".join(_csv_escape(row.get(c, "")) for c in MANIFEST_COLUMNS))
    for row in college:
        lines.append(",".join(_csv_escape(row.get(c, "")) for c in MANIFEST_COLUMNS))
    (folder / "manifest.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def existing_pdf_for(cfg, pmid, rows):
    """A PDF already on disk for this PMID in any folder (fetched once, filed everywhere)."""
    for r in rows:
        if r.get("pmid") == pmid and r.get("status") in ("filed", "downloaded"):
            t = r.get("target") or {}
            p = cfg.resources_root / t.get("folder", "") / t.get("filename", "")
            if t.get("filename") and p.exists():
                return p
    return None


def _groups(rows, statuses):
    """OrderedDict pmid → [rows] for rows in the given statuses."""
    g = OrderedDict()
    for r in rows:
        if r.get("status") in statuses and r.get("pmid"):
            g.setdefault(r["pmid"], []).append(r)
    return g


def _targets(cfg, group):
    return [(str(cfg.resources_root / r["target"]["folder"]), r["target"]["filename"]) for r in group]


def _mark(group, status, source, filed=False):
    for r in group:
        r["status"] = status
        r["source"] = source
        if filed:
            r["filed_at"] = utc_now()


def _refresh_library_snapshot(cfg):
    """Keep state/library_snapshot.json (what the dashboard reads) in step with disk."""
    totals = write_snapshot(cfg)
    if totals:
        _log(f"[library] snapshot: {totals['pdfs']} PDF(s) in {totals['with_pdfs']} folder(s)")


def file_blob_for_group(cfg, group, blob, source, pmcid=""):
    """Write one byte-verified PDF into the first target folder under the ledger filename
    (suffixed if taken), copy it into the other targets, mark the rows `downloaded`.
    Returns the first destination path."""
    targets = _targets(cfg, group)
    first_folder, first_name = targets[0]
    os.makedirs(first_folder, exist_ok=True)
    dest = unique_path(first_folder, first_name)
    with open(dest, "wb") as fh:
        fh.write(blob)
    for r in group:
        r["target"]["filename"] = os.path.basename(dest)
    _copy_all(Path(dest), targets[1:])
    if pmcid:
        for r in group:
            r["pmcid"] = r.get("pmcid") or pmcid
    _mark(group, "downloaded", source, filed=True)
    return dest


def _finish(cfg, rows, touched_folders):
    """Persist the ledger, the manifests of every touched folder and the library snapshot."""
    L.save(cfg, rows)
    links = load_links(cfg)
    for f in touched_folders:
        write_manifest(cfg, rows, f, links=links)
    _refresh_library_snapshot(cfg)


def cmd_bulk(cfg, args):
    rows = L.load(cfg)
    groups = _groups(rows, ("pending",))
    if args.publisher:
        groups = OrderedDict((p, g) for p, g in groups.items()
                             if args.publisher.lower() in (g[0].get("publisher") or "").lower())
    if args.only_oa:
        groups = OrderedDict((p, g) for p, g in groups.items() if (g[0].get("oa") or {}).get("is_oa") is not False)
    items = list(groups.items())
    if args.limit:
        items = items[:args.limit]
    _log(f"[bulk] {len(items)} pending article(s){' (dry run)' if args.dry_run else ''}")
    email = cfg.unpaywall_email()
    done = {"downloaded": 0, "copied_from_library": 0, "manual": 0}
    touched_folders = set()
    for pmid, group in items:
        rec = group[0]
        targets = _targets(cfg, group)
        label = f"{rec.get('year', '')} {rec.get('first_author', '')} — {rec.get('journal', '')}"
        if args.dry_run:
            _log(f"  would fetch {pmid}  {label}  → {len(targets)} folder(s)")
            continue
        have = existing_pdf_for(cfg, pmid, rows)
        if have:
            written = _copy_all(have, targets)
            _mark(group, "filed", "library-copy", filed=True)
            done["copied_from_library"] += 1
            _log(f"  [copy] {pmid} {label} → {len(written)} folder(s) (already in the library)")
        else:
            blob, source, pmcid = oa.resolve_one(rec, email, known_pdf_url=(rec.get("oa") or {}).get("pdf_url", ""))
            if blob:
                file_blob_for_group(cfg, group, blob, source, pmcid=pmcid)
                done["downloaded"] += 1
                _log(f"  [ok] {source:12s} {pmid} {label} ({len(blob) // 1024} KB) → {len(targets)} folder(s)")
            else:
                free = oa.pubmed_free_resource(pmid)
                for r in group:
                    r["free_resource"] = "yes" if free else ""
                _mark(group, "manual", "manual")
                done["manual"] += 1
                _log(f"  [manual] {pmid} {label}{' (free resource)' if free else ''}")
        for r in group:
            touched_folders.add(r["target"]["folder"])
        time.sleep(0.3)
    if not args.dry_run:
        _finish(cfg, rows, touched_folders)
    print(json.dumps(dict(done, processed=len(items), dry_run=args.dry_run,
                          pending_left=sum(1 for r in rows if r.get("status") == "pending"),
                          manual_total=sum(1 for r in rows if r.get("status") == "manual")), indent=2))
    return 0


# ------------------------------------------------------------------ libkey (library proxy)

def cmd_libkey(cfg, args, fetch_fn=None):
    """Paywalled rows through LibKey + the ANZCA EZproxy in the user's browser session.

    `fetch_fn(rec) -> (pdf_bytes|None, how, note)` may be injected (tests); otherwise a
    BrowserSession is opened for the whole run. Exit 3 = a login is needed (nothing else
    is lost: rows stay `manual` and the ledger is saved), 2 = Playwright missing."""
    from . import libkey as LK
    s = LK.settings(cfg)
    login_only = bool(getattr(args, "login", False))
    headed = login_only or bool(getattr(args, "headed", False))
    rows = L.load(cfg)
    statuses = ("manual", "pending") if getattr(args, "include_pending", False) else ("manual",)
    groups = _groups(rows, statuses)
    only_pmids = {p.strip() for p in (getattr(args, "pmid", "") or "").split(",") if p.strip()}
    skipped = {"no_doi": 0, "recently_tried": 0}
    items = []
    for pmid, g in groups.items():
        r = g[0]
        if args.publisher and args.publisher.lower() not in (r.get("publisher") or "").lower():
            continue
        if only_pmids and pmid not in only_pmids:
            continue
        if not (r.get("doi") or "").strip():
            skipped["no_doi"] += 1
            continue
        if not getattr(args, "retry", False) and LK.recently_tried(r, int(s["retry_after_days"])):
            skipped["recently_tried"] += 1
            continue
        items.append((pmid, g))
    limit = args.limit or int(s["batch_limit"])
    items = items[:limit]
    _log(f"[libkey] {len(items)} article(s) to try{' (dry run)' if args.dry_run else ''}"
         f"; skipped {skipped['no_doi']} without DOI, {skipped['recently_tried']} tried recently")
    done = {"filed": 0, "failed": 0, "processed": 0, "stopped": ""}
    if args.dry_run:
        for pmid, g in items:
            r = g[0]
            _log(f"  would try {pmid}  {r.get('year', '')} {r.get('first_author', '')} — {r.get('journal', '')}"
                 f"  [{r.get('publisher') or '?'}] → {len(g)} folder(s)")
        print(json.dumps(dict(done, planned=len(items), skipped=skipped, dry_run=True), indent=2))
        return 0
    touched = set()
    delay = float(s["delay_seconds"])

    def run(fetch):
        for i, (pmid, group) in enumerate(items):
            rec = group[0]
            label = f"{rec.get('year', '')} {rec.get('first_author', '')} — {rec.get('journal', '')}"
            _log(f"  [{i + 1}/{len(items)}] {pmid} {label}")
            try:
                blob, how, note = fetch(rec)
            except LK.LibraryAccessError:
                raise
            except Exception as e:  # noqa: BLE001 — one article must not kill the batch
                blob, how, note = None, "", f"error: {str(e).splitlines()[0][:160]}"
            stamp = {"tried_at": utc_now(),
                     "attempts": int((rec.get("libkey") or {}).get("attempts", 0)) + 1, "note": note}
            if blob:
                dest = file_blob_for_group(cfg, group, blob, how)
                for r in group:
                    r["libkey"] = stamp
                    r.pop("reason", None)
                done["filed"] += 1
                _log(f"    [ok] {how} ({len(blob) // 1024} KB) → {os.path.basename(dest)} in {len(group)} folder(s)")
            else:
                for r in group:
                    r["libkey"] = stamp
                    r["reason"] = note
                _mark(group, "manual", "manual")
                done["failed"] += 1
                _log(f"    [manual] {note}")
            done["processed"] += 1
            for r in group:
                touched.add(r["target"]["folder"])
            if i < len(items) - 1 and delay > 0:
                time.sleep(delay)

    rc = 0
    try:
        if fetch_fn is not None:
            run(fetch_fn)
        elif items or login_only:
            with LK.BrowserSession(cfg, headed=headed) as session:
                if login_only:
                    session.navigate(s["ezproxy_login"])
                    session.ensure_logged_in()
                    if not session.has_session_cookie():
                        _log("[libkey] warning: no proxy cookie after the login page — the session may not have been established")
                    _log("[libkey] session ready" if items else "[libkey] session ready — nothing to fetch")
                run(lambda rec: LK.fetch_one(session, cfg, rec))
    except LK.NeedsLogin as e:
        done["stopped"] = "needs-login"
        rc = 3
        _log(f"[libkey] STOP — {e}")
    except LK.LoginFailed as e:
        done["stopped"] = "login-failed"
        rc = 3
        _log(f"[libkey] STOP — {e}")
    except LK.PlaywrightMissing as e:
        done["stopped"] = "playwright-missing"
        rc = 2
        _log(f"[libkey] STOP — {e}")
    finally:
        _finish(cfg, rows, touched)
    print(json.dumps(dict(done, planned=len(items), skipped=skipped, dry_run=False,
                          manual_left=sum(1 for r in rows if r.get("status") == "manual")), indent=2))
    return rc


def mark_completed_topics(cfg, rows=None, links=None):
    """progress.json: a `collected` topic whose every ledger row is filed/downloaded/skipped/
    unavailable and whose every college-document copy is filed/skipped/unavailable becomes
    `downloaded`.
    Returns the keys marked."""
    rows = rows if rows is not None else L.load(cfg)
    links = links if links is not None else load_links(cfg)
    prog = Progress(cfg.state_dir / "progress.json")
    by_folder = {}
    for r in rows:
        by_folder.setdefault((r.get("target") or {}).get("folder", ""), []).append(r)
    marked = []
    for key, entry in prog.topics.items():
        if entry.get("status") != "collected":
            continue
        if not all(entry.get(k) for k in ("domain", "category", "item")):
            continue
        folder = cfg.item_folder_rel(entry["domain"], entry["category"], entry["item"])
        mine = by_folder.get(folder) or []
        articles_done = all(r.get("status") in ("filed", "downloaded", "skipped", "unavailable") for r in mine)
        has_college, college_done = folder_complete(links, folder)
        if (mine or has_college) and articles_done and college_done:
            prog.mark(key, "downloaded", run_id=entry.get("run_id"), downloaded_at=utc_now())
            marked.append(key)
    if marked:
        prog.save()
    return marked


def cmd_auto(cfg, args):
    """collect → anzca (college copies) → bulk (OA) → libkey (library session) → reconcile.
    One command, unattended once the library session exists."""
    from ..selections import collect
    _log("[auto] 1/5 collect ticks → ledger")
    collect(cfg, pull=args.pull, dry_run=args.dry_run)
    _log("[auto] 2/5 ANZCA documents → topic folders")
    cmd_anzca(cfg, Namespace(dry_run=args.dry_run, retry=args.retry, no_web=False))
    _log("[auto] 3/5 open-access waterfall")
    cmd_bulk(cfg, Namespace(publisher="", only_oa=False, limit=0, dry_run=args.dry_run))
    rc = 0
    if not args.no_library:
        _log("[auto] 4/5 library session (LibKey + EZproxy)")
        rc = cmd_libkey(cfg, Namespace(publisher="", pmid="", limit=args.limit, dry_run=args.dry_run,
                                       login=args.login, headed=False, retry=args.retry, include_pending=True))
    else:
        _log("[auto] 4/5 library session skipped (--no-library)")
    _log("[auto] 5/5 reconcile")
    if not args.dry_run:
        marked = mark_completed_topics(cfg)
        if marked:
            _log(f"[auto] {len(marked)} topic(s) now fully downloaded: " + ", ".join(marked))
    cmd_status(cfg, Namespace(fix=False))
    return rc


def _copy_all(src, targets):
    import shutil
    written = []
    for folder, filename in targets:
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, filename)
        if not os.path.exists(dest):
            shutil.copy2(str(src), dest)
            written.append(dest)
    return written


def cmd_list(cfg, args):
    rows = L.load(cfg)
    show_unavailable = bool(getattr(args, "unavailable", False))
    groups = _groups(rows, ("unavailable",) if show_unavailable else ("manual",))
    by_pub = OrderedDict()
    for pmid, g in groups.items():
        pub = g[0].get("publisher") or "Unknown"
        if args.publisher and args.publisher.lower() not in pub.lower():
            continue
        by_pub.setdefault(pub, []).append(g)
    n_unavail = len(_groups(rows, ("unavailable",)))
    if not by_pub:
        if show_unavailable:
            print("No articles marked unavailable.")
        else:
            print("DONE — no manual articles pending."
                  + (f" ({n_unavail} marked unavailable; `download list --unavailable`)" if n_unavail else ""))
        return 0
    if show_unavailable:
        print(f"## Unavailable — confirmed not obtainable ({n_unavail}); `download unavailable --undo --pmid …` to retry")
    n = 0
    for pub, gs in sorted(by_pub.items(), key=lambda kv: -len(kv[1])):
        print(f"\n## {pub} ({len(gs)})")
        for g in gs:
            n += 1
            r = g[0]
            fan = "" if len(g) == 1 else f"  (→ {len(g)} folders)"
            free = "  [free resource]" if r.get("free_resource") else ""
            print(f"{n:3d}. {r.get('year', '')} {r.get('first_author', '')} — {r.get('journal', '')}{fan}{free}")
            print(f"     PubMed: {r['links'].get('pubmed', '')}")
            if r["links"].get("doi"):
                print(f"     DOI:    {r['links']['doi']}")
            print(f"     saves as: {r['target']['filename']}")
            if show_unavailable and r.get("reason"):
                print(f"     why: {r['reason']}" + (f" (marked {r['unavailable_at'][:10]})" if r.get("unavailable_at") else ""))
            lk = r.get("libkey") or {}
            if lk.get("tried_at"):
                print(f"     library: {lk.get('note') or 'not retrieved'} (tried {lk['tried_at'][:10]}, attempt {lk.get('attempts', 1)})")
            if args.limit and n >= args.limit:
                return 0
    if not show_unavailable and n_unavail:
        print(f"\n({n_unavail} article(s) marked unavailable are not listed; `download list --unavailable`)")
    return 0


def _seen_state_path(cfg):
    return cfg.state_dir / "downloads_seen.json"


def _downloads_dir(args):
    return args.downloads or os.path.join(os.path.expanduser("~"), "Downloads")


def cmd_seed(cfg, args):
    downloads = _downloads_dir(args)
    seen = sorted(filer.list_pdfs(downloads))
    save_json(_seen_state_path(cfg), {"downloads": downloads, "seen": seen, "seeded_at": utc_now()})
    print(f"baseline: {len(seen)} PDF(s) already in {downloads} will be ignored")
    return 0


def cmd_sweep(cfg, args):
    downloads = _downloads_dir(args)
    state = load_json(_seen_state_path(cfg), {})
    seen = set(state.get("seen", []))
    if not state:
        seen = set(filer.list_pdfs(downloads))
        _log("[sweep] no baseline — treating every PDF already in Downloads as seen; run `download seed` first next time")
    rows = L.load(cfg)
    groups = _groups(rows, ("manual", "unavailable"))
    if not groups:
        print("DONE — no manual articles pending.")
        return 0
    pending = []
    for pmid, g in groups.items():
        d = filer.norm_doi(g[0].get("doi"))
        pending.append({"pmid": pmid, "doi": d, "doi_suffix": (d.split("/", 1)[1] if d and "/" in d else None), "pii": None})
    ready = filer.ready_pdfs(downloads, seen)
    if not ready:
        print(f"No new PDFs in {downloads}. ({len(groups)} unique manual article(s) pending.)")
        return 0
    filed, unmatched, touched = 0, [], set()
    for name, full in ready:
        pmid, why = filer.match_pdf(full, name, pending)
        if pmid and pmid in groups:
            g = groups[pmid]
            if args.dry_run:
                _log(f"  would file {name} → {pmid} [{why}]")
                continue
            written = filer.file_into_targets(full, _targets(cfg, g))
            _mark(g, "filed", "browser", filed=True)
            seen.add(name)
            filed += 1
            for r in g:
                touched.add(r["target"]["folder"])
            _log(f"  FILED {g[0].get('year', '')} {g[0].get('first_author', '')} — {g[0].get('journal', '')} → {len(written)} folder(s) [{why}]")
        else:
            unmatched.append((name, why))
    if not args.dry_run:
        _finish(cfg, rows, touched)
        save_json(_seen_state_path(cfg), {"downloads": downloads, "seen": sorted(seen), "seeded_at": state.get("seeded_at", utc_now())})
    print(f"\n── sweep: filed {filed}, unmatched {len(unmatched)} ──")
    for name, why in unmatched:
        print(f"  ? {name[:70]}   ({why})")
    print(f"{sum(1 for r in rows if r.get('status') == 'manual')} manual row(s) still pending.")
    return 0


def cmd_status(cfg, args):
    rows = L.load(cfg)
    report = {"filed_ok": 0, "missing_file": [], "unexpected_file": [], "pending": 0, "manual": 0, "skipped": 0,
              "unavailable": 0}
    changed = False
    for r in rows:
        t = r.get("target") or {}
        p = cfg.resources_root / t.get("folder", "") / t.get("filename", "")
        exists = t.get("filename") and p.exists() and filer.stable_valid_pdf(str(p))
        st = r.get("status")
        if st in ("downloaded", "filed"):
            if exists:
                report["filed_ok"] += 1
            else:
                report["missing_file"].append(r["key"])
                if args.fix:
                    r["status"], r["reason"] = "manual", "file missing on disk"
                    changed = True
        else:
            report[st] = report.get(st, 0) + 1
            if exists:
                report["unexpected_file"].append(r["key"])
                if args.fix:
                    r["status"], r["source"], r["filed_at"] = "filed", r.get("source") or "on-disk", utc_now()
                    changed = True
    if args.fix and changed:
        L.save(cfg, rows)
        links = load_links(cfg)
        for f in {r["target"]["folder"] for r in rows}:
            write_manifest(cfg, rows, f, links=links)
    _refresh_library_snapshot(cfg)
    print(json.dumps(report, indent=2))
    return 0


DEFAULT_UNAVAILABLE_REASON = "not obtainable: no library subscription or open-access copy"


def _reopen_topics(cfg, rows, folders):
    """progress.json: a `downloaded` topic that has a manual row again (after --undo) goes
    back to `collected`, so it shows as still downloading. Returns the keys reopened."""
    prog = Progress(cfg.state_dir / "progress.json")
    open_folders = {(r.get("target") or {}).get("folder") for r in rows
                    if r.get("status") in ("pending", "manual")} & set(folders)
    reopened = []
    for key, entry in prog.topics.items():
        if entry.get("status") != "downloaded" or not all(entry.get(k) for k in ("domain", "category", "item")):
            continue
        if cfg.item_folder_rel(entry["domain"], entry["category"], entry["item"]) in open_folders:
            prog.mark(key, "collected", run_id=entry.get("run_id"), downloaded_at="")
            reopened.append(key)
    if reopened:
        prog.save()
    return reopened


def cmd_unavailable(cfg, args):
    """Mark the manual (or still pending) rows of the given PMIDs `unavailable`, with the
    reason, in every folder they target; with --undo, return unavailable rows to manual.
    Then rewrite the manifests and settle progress.json either way."""
    rows = L.load(cfg)
    pmids = [p.strip() for p in (args.pmid or "").split(",") if p.strip()]
    if not pmids:
        _log("[unavailable] --pmid is required: comma-separated PMIDs, as `download list` prints them")
        return 2
    undo = bool(args.undo)
    from_statuses = ("unavailable",) if undo else ("manual", "pending")
    to_status = "manual" if undo else "unavailable"
    reason = (args.reason or "").strip() or DEFAULT_UNAVAILABLE_REASON
    touched, marked, unknown = set(), [], []
    for pmid in pmids:
        mine = [r for r in rows if r.get("pmid") == pmid]
        if not mine:
            unknown.append(pmid)
            continue
        hit = [r for r in mine if r.get("status") in from_statuses]
        if not hit:
            have = ", ".join(sorted({r.get("status") or "pending" for r in mine}))
            _log(f"  {pmid}: no {'/'.join(from_statuses)} row (currently {have}) — left alone")
            continue
        for r in hit:
            r["status"] = to_status
            r["reason"] = "" if undo else reason
            r["unavailable_at"] = "" if undo else utc_now()
            touched.add(r["target"]["folder"])
        r = hit[0]
        marked.append(pmid)
        _log(f"  {to_status.upper():<11} {r.get('year', '')} {r.get('first_author', '')} — {r.get('journal', '')}"
             f" ({len(hit)} folder(s))")
    for pmid in unknown:
        _log(f"  {pmid}: not in the ledger")
    completed, reopened = [], []
    if marked and not args.dry_run:
        _finish(cfg, rows, touched)
        if undo:
            reopened = _reopen_topics(cfg, rows, touched)
        else:
            completed = mark_completed_topics(cfg, rows=rows)
        for k in completed:
            _log(f"  topic complete: {k}")
        for k in reopened:
            _log(f"  topic reopened: {k}")
    print(json.dumps({"status": to_status, "marked": len(marked), "pmids": marked, "unknown_pmids": unknown,
                      "topics_completed": completed, "topics_reopened": reopened,
                      "unavailable_total": len(_groups(rows, ("unavailable",))),
                      "manual_total": len(_groups(rows, ("manual",))),
                      "dry_run": bool(args.dry_run)}, indent=2))
    return 0


def dispatch(cfg, args):
    return {"bulk": cmd_bulk, "libkey": cmd_libkey, "auto": cmd_auto, "anzca": cmd_anzca, "list": cmd_list,
            "sweep": cmd_sweep, "status": cmd_status, "seed": cmd_seed,
            "unavailable": cmd_unavailable}[args.cmd](cfg, args)
