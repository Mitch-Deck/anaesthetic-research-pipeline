"""Library snapshot — what is actually on disk under ../Resources/Medical Research.

Resources git-ignores both the PDFs and each folder's manifest.csv, so nothing tracked
anywhere records which articles are physically in the library. This module walks the
three-level tree `<Domain folder>/<Category>/<Item>/` and writes the result to
`state/library_snapshot.json` (tracked here), which the dashboard reads through the
GitHub API. The download commands refresh it after every write so it never drifts.
"""

import csv
import datetime
from pathlib import Path

from .state import save_json, utc_now

SNAPSHOT_SCHEMA = 1
SNAPSHOT_NAME = "library_snapshot.json"


def snapshot_path(cfg):
    return cfg.state_dir / SNAPSHOT_NAME


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_manifest(path):
    rows = []
    try:
        with path.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                rows.append({"pmid": (r.get("pmid") or "").strip(),
                             "filename": (r.get("filename") or "").strip(),
                             "status": (r.get("status") or "").strip(),
                             "source": (r.get("source") or "").strip()})
    except (OSError, csv.Error):
        return []
    return rows


def _pdfs_in(folder):
    out = []
    for p in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
        if p.is_file() and p.suffix.lower() == ".pdf" and not p.name.startswith("."):
            st = p.stat()
            out.append({"name": p.name, "bytes": st.st_size, "mtime": _iso(st.st_mtime)})
    return out


def scan(cfg):
    """{folder_rel: {...}} for every item folder that exists on disk (empty ones included)."""
    root = cfg.library_root
    folders = {}
    if not root.exists():
        return folders
    by_folder_name = {v: k for k, v in cfg.domain_folders.items()}
    for domain_dir in sorted(root.iterdir()):
        if not domain_dir.is_dir() or domain_dir.name.startswith("."):
            continue
        domain = by_folder_name.get(domain_dir.name)
        if domain is None:
            continue
        for cat_dir in sorted(domain_dir.iterdir()):
            if not cat_dir.is_dir() or cat_dir.name.startswith("."):
                continue
            for item_dir in sorted(cat_dir.iterdir()):
                if not item_dir.is_dir() or item_dir.name.startswith("."):
                    continue
                rel = f"{cfg.library_subdir}/{domain_dir.name}/{cat_dir.name}/{item_dir.name}"
                manifest = item_dir / "manifest.csv"
                folders[rel] = {
                    "domain": domain,
                    "category": cat_dir.name,
                    "item": item_dir.name,
                    "pdfs": _pdfs_in(item_dir),
                    "has_manifest": manifest.exists(),
                    "has_summary": (item_dir / "SUMMARY.md").exists(),
                    "manifest": _read_manifest(manifest) if manifest.exists() else [],
                }
    return folders


def build(cfg):
    folders = scan(cfg)
    totals = {
        "folders": len(folders),
        "pdfs": sum(len(f["pdfs"]) for f in folders.values()),
        "with_pdfs": sum(1 for f in folders.values() if f["pdfs"]),
        "with_manifest": sum(1 for f in folders.values() if f["has_manifest"]),
        "with_summary": sum(1 for f in folders.values() if f["has_summary"]),
    }
    return {"schema": SNAPSHOT_SCHEMA, "taken_at": utc_now(), "root": cfg.library_subdir,
            "folders": folders, "totals": totals}


def write_snapshot(cfg, dry_run=False):
    """Write state/library_snapshot.json; returns the totals dict. A missing Resources
    root (another machine, iCloud not synced) leaves the existing snapshot untouched."""
    if not cfg.library_root.exists():
        return None
    data = build(cfg)
    if not dry_run:
        save_json(snapshot_path(cfg), data)
    return data["totals"]
