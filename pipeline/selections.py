"""collect — read ticks from every review file into the selections ledger.

For each reviews/**/*.md: parse ticks, look each PMID up in that run's candidates.json,
upsert a ledger row per (pmid, target folder). A ticked PMID the agent pre-selected is
`selected_by: agent`; any other tick is `selected_by: user`. A previously ticked row
that is now unticked (and still pending) is marked `skipped`. Tier C ticks go to
state/anzca_links.jsonl (one row per catalogue id × folder, status `pending`), which
`download anzca` files as PDF copies into the topic folder; an unticked pending row is
`skipped` there too. Pending rows older than the configured window are re-checked
against PubMed for retraction.
"""

import datetime
import json
import subprocess
import sys
from pathlib import Path

from . import ledger as L
from . import pubmed
from .download.anzca import link_status, load_links, save_links
from .library import write_snapshot
from .review import parse_review_text, set_front_matter
from .state import load_json, utc_now, Progress
from .naming import topic_key


def _git_pull(repo_root):
    r = subprocess.run(["git", "pull", "--rebase", "--autostash"], cwd=str(repo_root),
                       capture_output=True, text=True, timeout=120)
    sys.stderr.write(r.stdout[-400:] + r.stderr[-400:])
    return r.returncode


def _resolve_candidates(cfg, cand_rel):
    """Front matter stores `runs/<domain>/<Category>/<Item>/candidates.json`; resolve it through
    the configured runs directory so a relocated runs_dir (tests, alternative config) still works."""
    p = Path(cand_rel)
    if p.is_absolute():
        return p
    parts = p.parts
    if parts and parts[0] == "runs":
        return cfg.runs_dir.joinpath(*parts[1:])
    return cfg.repo_root / p


def _older_than(ts, days):
    try:
        t = datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (ValueError, TypeError):
        return False
    return (datetime.datetime.now(datetime.timezone.utc) - t).days >= days


def collect(cfg, pull=False, dry_run=False):
    if pull:
        _git_pull(cfg.repo_root)
    rows = L.load(cfg)
    links = load_links(cfg)
    link_by_key = {(l.get("cid"), l.get("folder")): l for l in links}
    prog = Progress(cfg.state_dir / "progress.json")
    summary = {"reviews": 0, "ticked": 0, "new_rows": 0, "updated_rows": 0, "unticked_skipped": 0,
               "anzca_links": 0, "anzca_unticked_skipped": 0, "retracted_skipped": 0, "problems": []}
    touched_reviews = []

    for md in sorted(cfg.reviews_dir.rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        parsed = parse_review_text(text)
        meta = parsed["meta"]
        cand_rel = meta.get("candidates")
        if not cand_rel:
            summary["problems"].append(f"{md}: no candidates path in front matter")
            continue
        cand_path = _resolve_candidates(cfg, cand_rel)
        if not cand_path.exists():
            summary["problems"].append(f"{md}: candidates file missing: {cand_rel}")
            continue
        candidates = load_json(cand_path)
        topic = candidates.get("topic", {})
        domain = topic.get("domain") or meta.get("domain")
        folder = topic.get("folder") or meta.get("folder")
        run_id = candidates.get("run_id", meta.get("run_id", ""))
        by_pmid = {r["pmid"]: r for r in candidates.get("results", []) if r.get("pmid")}
        anz = {}
        for r in candidates.get("results", []):
            if r.get("source") == "anzca":
                for k in (r.get("catalogue_id"), r.get("doc_code")):
                    if k:
                        anz[k] = r
        summary["reviews"] += 1
        checked = set(parsed["checked_pmids"])
        pre = set(parsed["preselected"])
        changed = False
        for pmid in parsed["checked_pmids"]:
            rec = by_pmid.get(pmid)
            if rec is None:
                summary["problems"].append(f"{md.name}: ticked PMID {pmid} not in candidates")
                continue
            row = L.row_from_record(cfg, rec, domain, folder, "agent" if pmid in pre else "user", run_id)
            is_new = L.upsert(rows, row)
            summary["ticked"] += 1
            summary["new_rows" if is_new else "updated_rows"] += 1
            changed = True
        # unticked-but-pending rows for this folder → skipped
        for r in rows:
            if (r.get("target") or {}).get("folder") == folder and r.get("status") == "pending" \
                    and r.get("pmid") not in checked and r.get("run_id") == run_id:
                r["status"] = "skipped"
                r["reason"] = "unticked"
                summary["unticked_skipped"] += 1
                changed = True
        checked_cids = set()
        for cid in parsed["checked_cids"]:
            rec = anz.get(cid)
            if rec is None:
                summary["problems"].append(f"{md.name}: ticked cid {cid} not in candidates")
                continue
            # the review line carries catalogue_id when there is one, else doc_code; key on what it carries
            checked_cids.add(cid)
            link = link_by_key.get((cid, folder))
            if link is None:
                link = {"cid": cid, "doc_code": rec.get("doc_code", ""), "title": rec.get("title", ""),
                        "year": rec.get("year", ""), "issuer": rec.get("issuer") or "ANZCA",
                        "path": rec.get("path", ""),
                        "extracted": rec.get("extracted", ""), "url": rec.get("url", ""),
                        "folder": folder, "domain": domain, "run_id": run_id, "linked_at": utc_now(),
                        "status": "pending"}
                links.append(link)
                link_by_key[(cid, folder)] = link
                summary["anzca_links"] += 1
                changed = True
            else:
                # older rows predate url/year/status; a re-ticked skipped row goes back to pending
                for k in ("url", "year", "path", "extracted", "issuer"):
                    if not link.get(k) and rec.get(k):
                        link[k] = rec[k]
                if link_status(link) == "skipped":
                    link["status"] = "pending"
                    link.pop("reason", None)
                    changed = True
                elif not link.get("status"):
                    link["status"] = "pending"
        for l in links:
            if l.get("folder") == folder and l.get("run_id") == run_id and link_status(l) == "pending" \
                    and l.get("cid") not in checked_cids:
                l["status"], l["reason"] = "skipped", "unticked"
                summary["anzca_unticked_skipped"] += 1
                changed = True
        key = topic_key(domain, topic.get("category", meta.get("category", "")), topic.get("item", meta.get("item", "")))
        entry = prog.get(key) or {}
        if checked or parsed["checked_cids"]:
            if entry.get("status") in (None, "searched", "reviewed"):
                prog.mark(key, "collected", run_id=run_id, collected_at=utc_now(),
                          domain=domain, category=topic.get("category"), item=topic.get("item"))
            if meta.get("status") != "collected" and not dry_run:
                touched_reviews.append((md, set_front_matter(text, status="collected", collected=utc_now())))
        elif meta.get("reviewed"):
            # The user read the review (dashboard "Done reviewing" or a hand-set `reviewed:`)
            # and ticked nothing: the topic is reviewed, not collected.
            if entry.get("status") in (None, "searched"):
                prog.mark(key, "reviewed", run_id=run_id, reviewed_at=meta["reviewed"],
                          domain=domain, category=topic.get("category"), item=topic.get("item"))
                summary["reviewed_marked"] = summary.get("reviewed_marked", 0) + 1

    # retraction re-check for old pending rows
    days = int(cfg.default("retraction_recheck_days", 90))
    stale = [r for r in rows if r.get("status") == "pending" and _older_than(r.get("selected_at", ""), days)]
    if stale:
        pubmed.set_api_key(cfg.ncbi_api_key())
        try:
            fetched = {f["pmid"]: f for f in pubmed.fetch_all(sorted({r["pmid"] for r in stale}))}
            for r in stale:
                f = fetched.get(r["pmid"])
                if f and f.get("retracted"):
                    r["status"], r["reason"] = "skipped", "retracted"
                    summary["retracted_skipped"] += 1
                else:
                    r["selected_at"] = utc_now()  # re-checked; reset the clock
        except Exception as e:  # noqa: BLE001
            summary["problems"].append(f"retraction re-check failed: {e}")

    if not dry_run:
        L.save(cfg, rows)
        save_links(cfg, links)
        prog.save()
        for md, new_text in touched_reviews:
            md.write_text(new_text, encoding="utf-8")
        write_snapshot(cfg)  # dashboard: what is on disk (no-op when Resources is absent)
    summary["pending_total"] = sum(1 for r in rows if r.get("status") == "pending")
    summary["dry_run"] = dry_run
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0
