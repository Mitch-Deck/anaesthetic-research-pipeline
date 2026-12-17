"""The queue is the workbook minus progress. Plus the Directory.xlsx review.

No hand-edited queue files: a topic is pending when its key has no progress entry (or
an `error` entry under the retry cap). Domains are worked in `domain_priority` order,
rows in workbook order. `review_workbook` diffs the workbook against the last snapshot
and against progress so additions, removals, renames and re-categorisations are
reported before every search iteration.
"""

import shutil
from pathlib import Path

from .naming import norm, topic_key
from .state import load_json, save_json, utc_now, write_text, append_jsonl
from .workbook import load_topics, workbook_hash


def pending(config, topics, progress, domain=None):
    retry = int(config.default("retry_attempts", 2))
    out = []
    for d in config.domain_priority:
        if domain and d != domain:
            continue
        for t in topics:
            if t["domain"] != d:
                continue
            entry = progress.get(t["key"])
            if entry is None:
                out.append(t)
            elif entry.get("status") == "error" and int(entry.get("attempts", 0)) < retry:
                out.append(t)
    return out


def next_topic(config, topics, progress, domain=None):
    p = pending(config, topics, progress, domain)
    return p[0] if p else None


def orphans(topics, progress):
    live = {t["key"] for t in topics}
    return {k: v for k, v in progress.topics.items() if k not in live}


def status_counts(config, topics, progress):
    counts = {}
    for d in config.domain_priority:
        c = {"total": 0, "pending": 0, "searched": 0, "reviewed": 0, "collected": 0,
             "downloaded": 0, "skipped": 0, "error": 0}
        for t in topics:
            if t["domain"] != d:
                continue
            c["total"] += 1
            e = progress.get(t["key"])
            if e is None:
                c["pending"] += 1
            else:
                c[e.get("status", "pending")] = c.get(e.get("status", "pending"), 0) + 1
        counts[d] = c
    counts["orphans"] = len(orphans(topics, progress))
    return counts


def render_status_md(config, topics, progress):
    counts = status_counts(config, topics, progress)
    lines = ["# Pipeline status", "", f"_Generated {utc_now()} from `{config.workbook.name}`_", "",
             "| Domain | Total | Pending | Searched | Reviewed | Collected | Downloaded | Skipped | Error |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for d in config.domain_priority:
        c = counts[d]
        lines.append(f"| {d} | {c['total']} | {c['pending']} | {c['searched']} | {c['reviewed']} | "
                     f"{c['collected']} | {c['downloaded']} | {c['skipped']} | {c['error']} |")
    if counts["orphans"]:
        lines += ["", f"Orphaned progress entries (topic removed from the workbook): {counts['orphans']} "
                      "— run `python3 -m pipeline queue status --orphans`."]
    lines += ["", "## Recently searched", ""]
    recent = sorted(((v.get("updated_at", ""), k, v) for k, v in progress.topics.items()), reverse=True)[:15]
    for _ts, _k, v in recent:
        lines.append(f"- {v.get('domain', '?')} / {v.get('category', '?')} / **{v.get('item', '?')}** — "
                     f"{v.get('status', '?')} ({v.get('updated_at', '')[:10]})")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------- workbook review

def _tokens(text):
    return set(norm(text).split())


def _similar(a, b):
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _snapshot_of(topics):
    """The tracked copy of the workbook (state/workbook_snapshot.json). Besides the diff
    fields it carries the syllabus/LO/notes columns so the dashboard, which cannot read
    the git-ignored workbook, has the full row."""
    return {t["key"]: {"domain": t["domain"], "category": t["category"], "item": t["item"],
                       "aliases": t["aliases"], "row": t["row"],
                       "category_syllabus": t.get("category_syllabus", ""),
                       "lo_codes": t.get("lo_codes", ""), "notes": t.get("notes", "")} for t in topics}


def review_workbook(config, progress, apply_renames=False, workbook_path=None):
    """Diff the workbook against the last snapshot + progress. Returns a report dict.

    Side effects: writes state/workbook_snapshot.json, state/workbook_changes.md and
    appends to state/workbook_changes.log. With apply_renames, progress keys and the
    runs/ + reviews/ paths of renamed or re-categorised topics are moved.
    """
    topics, problems = load_topics(config, workbook_path)
    snap_path = config.state_dir / "workbook_snapshot.json"
    snap = load_json(snap_path, {"hash": "", "topics": {}, "taken_at": ""})
    prev = snap.get("topics") or {}
    cur = _snapshot_of(topics)
    first_run = not prev

    added = {k: v for k, v in cur.items() if k not in prev}
    removed = {k: v for k, v in prev.items() if k not in cur}

    recategorised, renamed = [], []
    # Re-categorised: same domain + item, different category.
    for old_k, old in list(removed.items()):
        for new_k, new in list(added.items()):
            if old["domain"] == new["domain"] and norm(old["item"]) == norm(new["item"]) \
                    and norm(old["category"]) != norm(new["category"]):
                recategorised.append({"old_key": old_k, "new_key": new_k, "old": old, "new": new})
                removed.pop(old_k, None)
                added.pop(new_k, None)
                break
    # Renamed: same domain + category, item spelled differently (alias or token overlap).
    for old_k, old in list(removed.items()):
        best, best_score = None, 0.0
        for new_k, new in added.items():
            if old["domain"] != new["domain"] or norm(old["category"]) != norm(new["category"]):
                continue
            alias_hit = norm(old["item"]) in {norm(a) for a in new.get("aliases", [])}
            score = 1.0 if alias_hit else _similar(old["item"], new["item"])
            if score > best_score:
                best, best_score = new_k, score
        if best and best_score >= 0.6:
            renamed.append({"old_key": old_k, "new_key": best, "old": old, "new": added[best],
                            "confidence": round(best_score, 2)})
            removed.pop(old_k, None)
            added.pop(best, None)

    # Never searched (relative to progress, independent of the snapshot).
    never_searched = [t for t in topics if progress.get(t["key"]) is None]
    orphan_entries = orphans(topics, progress)

    applied = []
    if apply_renames:
        for change in recategorised + renamed:
            applied.append(_apply_key_move(config, progress, change))
        if applied:
            progress.save()

    report = {
        "checked_at": utc_now(),
        "workbook": str(config.workbook),
        "hash": workbook_hash(workbook_path or config.workbook),
        "first_run": first_run,
        "topic_count": len(topics),
        "problems": problems,
        "added": sorted(added.values(), key=lambda v: (v["domain"], v["row"])),
        "removed": sorted(removed.values(), key=lambda v: (v["domain"], v["row"])),
        "recategorised": recategorised,
        "renamed": renamed,
        "never_searched": len(never_searched),
        "orphans": len(orphan_entries),
        "applied": applied,
    }

    save_json(snap_path, {"hash": report["hash"], "taken_at": report["checked_at"], "topics": cur})
    write_text(config.state_dir / "workbook_changes.md", render_review_md(report))
    for kind in ("added", "removed", "recategorised", "renamed"):
        for ch in report[kind]:
            append_jsonl(config.state_dir / "workbook_changes.log",
                         {"at": report["checked_at"], "kind": kind, "change": ch})
    return report


def _apply_key_move(config, progress, change):
    old_k, new_k = change["old_key"], change["new_key"]
    old, new = change["old"], change["new"]
    moved = {"old_key": old_k, "new_key": new_k, "progress": False, "run_dir": False, "review": False}
    if old_k in progress.topics and new_k not in progress.topics:
        entry = progress.topics.pop(old_k)
        entry.update({"category": new["category"], "item": new["item"], "renamed_from": old_k,
                      "updated_at": utc_now()})
        progress.topics[new_k] = entry
        moved["progress"] = True
    old_run = config.run_dir(old["domain"], old["category"], old["item"])
    new_run = config.run_dir(new["domain"], new["category"], new["item"])
    if old_run.exists() and not new_run.exists():
        new_run.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_run), str(new_run))
        moved["run_dir"] = True
    old_rev = config.review_path(old["domain"], old["category"], old["item"])
    new_rev = config.review_path(new["domain"], new["category"], new["item"])
    if old_rev.exists() and not new_rev.exists():
        new_rev.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_rev), str(new_rev))
        moved["review"] = True
    return moved


def render_review_md(report):
    L = ["# Directory.xlsx review", "",
         f"_Checked {report['checked_at']} — {report['topic_count']} topics, "
         f"{report['never_searched']} never searched, {report['orphans']} orphaned progress entries_", ""]
    if report["first_run"]:
        L += ["Baseline snapshot taken; future runs report changes against it.", ""]
    if report["problems"]:
        L += ["## Workbook problems (rows skipped)", ""] + [f"- {p}" for p in report["problems"]] + [""]

    def row(v):
        return f"- {v['domain']} / {v['category']} / **{v['item']}** (row {v['row']})"

    L += ["## Added", ""] + ([row(v) for v in report["added"]] or ["- none"]) + [""]
    L += ["## Removed (progress entry kept as orphan)", ""] + ([row(v) for v in report["removed"]] or ["- none"]) + [""]
    L += ["## Re-categorised (folder move needed — export the CSV and run sync_taxonomy --apply-moves)", ""]
    L += ([f"- {c['old']['domain']}: **{c['old']['item']}** {c['old']['category']} → {c['new']['category']}"
           for c in report["recategorised"]] or ["- none"]) + [""]
    L += ["## Renamed (probable)", ""]
    L += ([f"- {c['old']['domain']} / {c['old']['category']}: **{c['old']['item']}** → **{c['new']['item']}** "
           f"(confidence {c['confidence']})" for c in report["renamed"]] or ["- none"]) + [""]
    if report["applied"]:
        L += ["## Applied key moves", ""] + [f"- {a['old_key']} → {a['new_key']} (progress={a['progress']}, "
                                              f"runs={a['run_dir']}, review={a['review']})" for a in report["applied"]] + [""]
    return "\n".join(L)
