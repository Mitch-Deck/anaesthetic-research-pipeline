"""Small, atomic JSON / JSONL state files under state/.

Every write goes to a temp file in the same directory and is renamed into place, so a
crash mid-write never leaves a truncated file. Files are pretty-printed with sorted
keys so git diffs stay readable.
"""

import csv
import datetime
import json
import os
import tempfile
from pathlib import Path


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today():
    return datetime.date.today().isoformat()


def _atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, str(path))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_json(path, default=None):
    path = Path(path)
    if not path.exists():
        return default if default is not None else {}
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def save_json(path, data):
    _atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def write_jsonl(path, rows):
    _atomic_write(path, "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows))


def append_jsonl(path, row):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def write_csv(path, columns, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in columns})
        os.replace(tmp, str(path))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def append_csv(path, columns, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in columns})


def write_text(path, text):
    _atomic_write(path, text)


# ------------------------------------------------------------------ progress

PROGRESS_SCHEMA = 1
STATUSES = ("searched", "reviewed", "collected", "downloaded", "skipped", "error")


class Progress:
    """state/progress.json — one entry per topic key."""

    def __init__(self, path):
        self.path = Path(path)
        data = load_json(self.path, {"schema": PROGRESS_SCHEMA, "topics": {}})
        self.data = data
        self.topics = data.setdefault("topics", {})

    def get(self, key):
        return self.topics.get(key)

    def mark(self, key, status, **fields):
        if status not in STATUSES:
            raise ValueError(f"unknown status {status!r}; expected one of {STATUSES}")
        entry = self.topics.setdefault(key, {})
        entry["status"] = status
        entry["updated_at"] = utc_now()
        for k, v in fields.items():
            if v is not None:
                entry[k] = v
        if status == "error":
            entry["attempts"] = int(entry.get("attempts", 0)) + 1
        return entry

    def save(self):
        self.data["schema"] = PROGRESS_SCHEMA
        save_json(self.path, self.data)
