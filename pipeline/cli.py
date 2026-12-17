"""`python3 -m pipeline <group> <command> …` — the deterministic half of the pipeline.

Every command is stdlib-only. Commands that write accept --dry-run where it makes sense.
Handlers import their modules lazily so a missing optional module never breaks the
rest of the CLI.
"""

import argparse
import json
import sys

from .config import DOMAINS, ConfigError, load_config
from .state import Progress


def _err(msg):
    sys.stderr.write(f"[error] {msg}\n")
    return 1


def _progress(cfg):
    return Progress(cfg.state_dir / "progress.json")


# ------------------------------------------------------------------ queue

def cmd_queue_next(cfg, args):
    from .queue import next_topic
    from .workbook import load_topics
    topics, problems = load_topics(cfg)
    if problems:
        sys.stderr.write(f"[workbook] {len(problems)} row problem(s) — see `queue review --md`\n")
    t = next_topic(cfg, topics, _progress(cfg), args.domain)
    if t is None:
        print(json.dumps({"empty": True, "domain": args.domain}) if args.json else "queue empty")
        return 0
    if args.json:
        out = dict(t)
        out["folder"] = cfg.item_folder_rel(t["domain"], t["category"], t["item"])
        out["run_dir"] = str(cfg.run_dir(t["domain"], t["category"], t["item"]).relative_to(cfg.repo_root))
        out["review"] = str(cfg.review_path(t["domain"], t["category"], t["item"]).relative_to(cfg.repo_root))
        out["noun"] = cfg.noun(t["domain"])
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"{t['domain']} | {t['category']} | {t['item']}"
              + (f" | aliases: {' / '.join(t['aliases'])}" if t["aliases"] else ""))
    return 0


def cmd_queue_find(cfg, args):
    from .workbook import load_topics, lookup
    topics, _ = load_topics(cfg)
    hits = []
    for d in ([args.domain] if args.domain else DOMAINS):
        hits.extend(lookup(topics, d, args.name))
    if not hits:
        # loose fallback: substring on normalised item
        from .naming import norm
        n = norm(args.name)
        hits = [t for t in topics if n and (n in norm(t["item"]) or any(n in norm(a) for a in t["aliases"]))
                and (not args.domain or t["domain"] == args.domain)]
    out = []
    for t in hits:
        o = dict(t)
        o["folder"] = cfg.item_folder_rel(t["domain"], t["category"], t["item"])
        o["noun"] = cfg.noun(t["domain"])
        o["progress"] = _progress(cfg).get(t["key"]) or {}
        out.append(o)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if hits else 1


def cmd_queue_status(cfg, args):
    from .queue import orphans, render_status_md, status_counts
    from .workbook import load_topics
    topics, problems = load_topics(cfg)
    prog = _progress(cfg)
    if args.orphans:
        for k, v in sorted(orphans(topics, prog).items()):
            print(f"{k}  status={v.get('status')}  run={v.get('run_id', '')}")
        return 0
    if args.md:
        text = render_status_md(cfg, topics, prog)
        (cfg.repo_root / "STATUS.md").write_text(text, encoding="utf-8")
        print(f"wrote STATUS.md")
        return 0
    counts = status_counts(cfg, topics, prog)
    print(json.dumps(counts, indent=2))
    for p in problems:
        sys.stderr.write(f"[workbook] {p}\n")
    return 0


def cmd_queue_review(cfg, args):
    from .queue import render_review_md, review_workbook
    prog = _progress(cfg)
    report = review_workbook(cfg, prog, apply_renames=args.apply_renames, workbook_path=args.workbook)
    if args.md:
        print(render_review_md(report))
    else:
        summary = {k: (len(v) if isinstance(v, list) else v) for k, v in report.items()
                   if k not in ("problems",)}
        summary["problems"] = report["problems"]
        summary["changes"] = {k: [f"{v['domain']}/{v['category']}/{v['item']}" for v in report[k]]
                              for k in ("added", "removed")}
        summary["changes"]["recategorised"] = [f"{c['old']['item']}: {c['old']['category']} → {c['new']['category']}"
                                               for c in report["recategorised"]]
        summary["changes"]["renamed"] = [f"{c['old']['item']} → {c['new']['item']}" for c in report["renamed"]]
        print(json.dumps(summary, indent=2, default=str, ensure_ascii=False))
    changes = report["added"] or report["removed"] or report["recategorised"] or report["renamed"]
    return 2 if (changes and args.fail_on_change) else 0


# ------------------------------------------------------------------ state

def cmd_state_mark(cfg, args):
    prog = _progress(cfg)
    fields = {}
    for kv in args.set or []:
        if "=" not in kv:
            return _err(f"--set expects key=value, got {kv!r}")
        k, v = kv.split("=", 1)
        fields[k] = v
    if args.run:
        fields["run_id"] = args.run
    entry = prog.mark(args.key, args.status, **fields)
    prog.save()
    print(json.dumps({args.key: entry}, indent=2))
    return 0


# ------------------------------------------------------------------ taxonomy

def cmd_taxonomy_export(cfg, args):
    from .taxonomy import export_csv
    out, n, problems = export_csv(cfg, out_path=args.out)
    for p in problems:
        sys.stderr.write(f"[workbook] {p}\n")
    print(f"wrote {n} rows to {out}")
    return 0


# ------------------------------------------------------------------ search / review / collect

def cmd_search(cfg, args):
    from .search import run_search
    return run_search(cfg, args)


def cmd_review_render(cfg, args):
    from .review import render_from_files
    return render_from_files(cfg, args.run, args.ranking, args.out)


def cmd_review_refresh_tierc(cfg, args):
    from .review import refresh_tierc
    new, updated = refresh_tierc(cfg, args.run, dry_run=args.dry_run,
                                 extra_terms=[t.strip() for t in (args.extra or "").split("|") if t.strip()])
    out = {"run": args.run, "new": [], "updated_existing": updated, "dry_run": args.dry_run}
    for r in new:
        out["new"].append({"cid": r.get("catalogue_id") or r.get("doc_code"), "issuer": r.get("issuer"),
                           "title": r.get("title"), "year": r.get("year"), "score": r.get("score"),
                           "matched_terms": r.get("matched_terms"),
                           "hits": [{"page": h["page"], "snippet": h["snippet"]} for h in (r.get("hits") or [])[:4]]})
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_review_check(cfg, args):
    from .review import parse_review_file
    parsed = parse_review_file(args.review)
    if not args.all:
        parsed = {"meta": parsed["meta"], "preselected": parsed["preselected"],
                  "checked_pmids": parsed["checked_pmids"], "checked_cids": parsed["checked_cids"],
                  "selectable_lines": len(parsed["ticks"])}
    print(json.dumps(parsed, indent=2, ensure_ascii=False))
    return 0


def cmd_collect(cfg, args):
    from .selections import collect
    return collect(cfg, pull=args.pull, dry_run=args.dry_run)


# ------------------------------------------------------------------ library

def cmd_library_snapshot(cfg, args):
    from .library import write_snapshot, snapshot_path
    totals = write_snapshot(cfg, dry_run=args.dry_run)
    if totals is None:
        return _err(f"Resources library not found at {cfg.library_root}")
    out = dict(totals, dry_run=args.dry_run)
    if not args.dry_run:
        out["snapshot"] = str(snapshot_path(cfg).relative_to(cfg.repo_root)) \
            if str(snapshot_path(cfg)).startswith(str(cfg.repo_root)) else str(snapshot_path(cfg))
    print(json.dumps(out, indent=2))
    return 0


# ------------------------------------------------------------------ download

def cmd_download(cfg, args):
    from .download import bulk as dl
    return dl.dispatch(cfg, args)


# ------------------------------------------------------------------ anzca

def cmd_anzca_refresh(cfg, args):
    from .anzca_refresh import refresh
    return refresh(cfg, fetch_new=args.fetch_new_to_inbox, dry_run=args.dry_run)


def cmd_anzca_rank(cfg, args):
    from .tierc import rank_anzca
    rows = rank_anzca(cfg, args.term, aliases=[a for a in (args.aliases or "").split("|") if a],
                      extra_terms=[a for a in (args.extra or "").split("|") if a],
                      limit=args.limit)
    for r in rows:
        pages = ", ".join(f"p.{h['page']}" for h in r["hits"][:3])
        print(f"{r['score']:6.1f}  {r.get('cite_as', ''):5s} {r['doc_code'] or '—':10s} {r['title'][:66]}  [{pages}]")
    return 0


def cmd_aoa_refresh(cfg, args):
    from .aoa_refresh import refresh
    return refresh(cfg, fetch=args.fetch, dry_run=args.dry_run)


# ------------------------------------------------------------------ parser

def build_parser():
    ap = argparse.ArgumentParser(prog="python3 -m pipeline",
                                 description="Anaesthetic Research literature pipeline (v2)")
    ap.add_argument("--config", help="alternative pipeline.json")
    sub = ap.add_subparsers(dest="group", required=True)

    # queue
    q = sub.add_parser("queue", help="workbook-driven topic queue").add_subparsers(dest="cmd", required=True)
    p = q.add_parser("next", help="next pending topic")
    p.add_argument("--domain", choices=DOMAINS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_queue_next)
    p = q.add_parser("find", help="look a topic name up in the workbook (item or alias; loose fallback)")
    p.add_argument("name")
    p.add_argument("--domain", choices=DOMAINS)
    p.set_defaults(func=cmd_queue_find)
    p = q.add_parser("status", help="counts per domain / status")
    p.add_argument("--orphans", action="store_true", help="list progress entries whose topic left the workbook")
    p.add_argument("--md", action="store_true", help="write STATUS.md")
    p.set_defaults(func=cmd_queue_status)
    p = q.add_parser("review", help="Directory.xlsx review: added / removed / renamed / re-categorised")
    p.add_argument("--md", action="store_true", help="print the Markdown report")
    p.add_argument("--apply-renames", action="store_true",
                   help="move progress keys and runs/reviews paths for renamed or re-categorised topics")
    p.add_argument("--fail-on-change", action="store_true", help="exit 2 when the workbook changed")
    p.add_argument("--workbook", help="review a different workbook file (testing)")
    p.set_defaults(func=cmd_queue_review)

    # state
    s = sub.add_parser("state", help="progress state").add_subparsers(dest="cmd", required=True)
    p = s.add_parser("mark", help="set a topic's status")
    p.add_argument("key", help="topic key: domain|norm(category)|norm(item)")
    p.add_argument("--status", required=True, choices=("searched", "reviewed", "collected", "downloaded", "skipped", "error"))
    p.add_argument("--run", help="run_id")
    p.add_argument("--set", action="append", help="extra field key=value (repeatable)")
    p.set_defaults(func=cmd_state_mark)

    # taxonomy
    t = sub.add_parser("taxonomy", help="taxonomy snapshot").add_subparsers(dest="cmd", required=True)
    p = t.add_parser("export-csv", help="write anzca-taxonomy-concise.csv from the workbook")
    p.add_argument("--out", help="alternative output path")
    p.set_defaults(func=cmd_taxonomy_export)

    # search
    p = sub.add_parser("search", help="run every strand for one topic → candidates.json")
    p.add_argument("term", help="search term (the clinical noun the agent chose)")
    p.add_argument("--domain", required=True, choices=DOMAINS)
    p.add_argument("--category", required=True)
    p.add_argument("--item", required=True)
    p.add_argument("--aliases", default="", help="pipe-separated aliases (from the workbook)")
    p.add_argument("--add-journals", default="", help="comma-separated nominated journals (NLM abbreviations)")
    p.add_argument("--years", type=int)
    p.add_argument("--guideline-years", type=int)
    p.add_argument("--max", type=int, help="max hits per strand")
    p.add_argument("--no-mesh", action="store_true")
    p.add_argument("--no-periop-filter", action="store_true")
    p.add_argument("--crisis-anchors", default=None, help="comma-separated specific phrases (complications)")
    p.add_argument("--seeds", default="auto", help="'auto' (config/seeds.csv), 'none', or comma-separated PMIDs")
    p.add_argument("--no-tierb", action="store_true")
    p.add_argument("--no-tierc", action="store_true")
    p.add_argument("--no-enrich", action="store_true", help="skip Unpaywall/OpenAlex/Crossref enrichment")
    p.add_argument("--widen-years", type=int, help="append a widened Tier A pass (e.g. 25) tagged tierA-wide")
    p.add_argument("--append", action="store_true", help="merge into an existing candidates.json instead of overwriting")
    p.add_argument("--out", help="alternative candidates.json path")
    p.set_defaults(func=cmd_search)

    # review
    r = sub.add_parser("review", help="review.md rendering and parsing").add_subparsers(dest="cmd", required=True)
    p = r.add_parser("render", help="ranking.json + candidates.json → review.md")
    p.add_argument("--run", required=True, help="candidates.json")
    p.add_argument("--ranking", required=True, help="ranking.json")
    p.add_argument("--out", help="alternative review.md path")
    p.set_defaults(func=cmd_review_render)
    p = r.add_parser("refresh-tierc", help="re-rank Tier C for an existing run and merge new college/society documents into its candidates.json")
    p.add_argument("--run", required=True, help="candidates.json")
    p.add_argument("--dry-run", action="store_true", help="print what would be added without writing")
    p.add_argument("--extra", default="", help="pipe-separated extra phrases to match (e.g. 'BCIS|cement'); the run's own terms are always used")
    p.set_defaults(func=cmd_review_refresh_tierc)
    p = r.add_parser("check", help="parse a review file and print its ticks")
    p.add_argument("review")
    p.add_argument("--all", action="store_true", help="print every selectable line, not just the checked ids")
    p.set_defaults(func=cmd_review_check)

    # collect
    p = sub.add_parser("collect", help="read ticks from every review → selections ledger")
    p.add_argument("--pull", action="store_true", help="git pull --rebase first")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_collect)

    # library
    lib = sub.add_parser("library", help="what is on disk in ../Resources/Medical Research").add_subparsers(dest="cmd", required=True)
    p = lib.add_parser("snapshot", help="write state/library_snapshot.json (PDFs, manifests, SUMMARY.md per folder)")
    p.add_argument("--dry-run", action="store_true", help="print the totals without writing")
    p.set_defaults(func=cmd_library_snapshot)

    # download
    d = sub.add_parser("download", help="bulk PDF retrieval from the ledger").add_subparsers(dest="cmd", required=True)
    p = d.add_parser("bulk", help="OA waterfall for pending selections")
    p.add_argument("--only-oa", action="store_true", help="skip items Unpaywall marks closed")
    p.add_argument("--publisher", default="")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("libkey", help="paywalled remainder through LibKey + the ANZCA library proxy (browser session)")
    p.add_argument("--login", action="store_true",
                   help="open a visible browser window and wait for you to log in to the library first")
    p.add_argument("--headed", action="store_true", help="visible browser window (debugging)")
    p.add_argument("--publisher", default="")
    p.add_argument("--pmid", default="", help="comma-separated PMIDs to try (default: every manual row)")
    p.add_argument("--limit", type=int, default=0, help="per-run cap (default: library_access.batch_limit)")
    p.add_argument("--retry", action="store_true", help="retry rows tried within retry_after_days")
    p.add_argument("--include-pending", action="store_true", help="also try rows the OA waterfall has not seen")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("anzca", help="copy the ticked ANZCA (Tier C) documents into their topic folders")
    p.add_argument("--retry", action="store_true", help="re-try rows left manual (missing locally and online)")
    p.add_argument("--no-web", action="store_true", help="never fetch from the ANZCA website; local copies only")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("auto", help="collect → anzca (college copies) → bulk (OA) → libkey (library) → reconcile, in one command")
    p.add_argument("--pull", action="store_true", help="git pull --rebase before collecting")
    p.add_argument("--login", action="store_true", help="visible browser window; log in when asked")
    p.add_argument("--limit", type=int, default=0, help="library-session cap for this run")
    p.add_argument("--retry", action="store_true", help="retry recently failed library rows")
    p.add_argument("--no-library", action="store_true", help="stop after the OA waterfall")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("list", help="manual remainder grouped by publisher")
    p.add_argument("--publisher", default="")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--unavailable", action="store_true", help="list the articles marked unavailable instead")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("sweep", help="DOI-match new PDFs in ~/Downloads into their folders")
    p.add_argument("--downloads", default="")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("status", help="reconcile the ledger against PDFs on disk")
    p.add_argument("--fix", action="store_true", help="update ledger statuses to match disk")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("seed", help="capture the ~/Downloads baseline before a manual session")
    p.add_argument("--downloads", default="")
    p.set_defaults(func=cmd_download)
    p = d.add_parser("unavailable", help="mark articles the library cannot supply; they stop holding their topic open")
    p.add_argument("--pmid", required=True, help="comma-separated PMIDs (as `download list` prints them)")
    p.add_argument("--reason", default="", help="why (stored on the row; shown by `download list --unavailable`)")
    p.add_argument("--undo", action="store_true", help="return the rows to manual (and the topic to collected)")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_download)

    # anzca
    a = sub.add_parser("anzca", help="Tier C — ANZCA documents").add_subparsers(dest="cmd", required=True)
    p = a.add_parser("refresh", help="diff the ANZCA web index against state and the catalogue")
    p.add_argument("--fetch-new-to-inbox", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_anzca_refresh)
    p = a.add_parser("rank", help="rank the local Tier C documents (every collection) for a term (debug)")
    p.add_argument("term")
    p.add_argument("--aliases", default="", help="pipe-separated")
    p.add_argument("--extra", default="", help="pipe-separated extra terms (e.g. MeSH entry terms)")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_anzca_rank)

    # aoa — Association of Anaesthetists (UK)
    o = sub.add_parser("aoa", help="Tier C — Association of Anaesthetists guidelines + Quick Reference Handbook").add_subparsers(dest="cmd", required=True)
    p = o.add_parser("refresh", help="index the society website; --fetch files new PDFs into Resources/Association of Anaesthetists/")
    p.add_argument("--fetch", action="store_true", help="download documents not yet in Resources (never overwrites)")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_aoa_refresh)

    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        return _err(str(e))
    try:
        return int(args.func(cfg, args) or 0)
    except ImportError as e:
        return _err(f"this command's module is not available yet: {e}")
    except KeyboardInterrupt:
        return 130
