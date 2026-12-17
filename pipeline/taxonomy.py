"""Export the workbook as the legacy anzca-taxonomy-concise.csv snapshot.

The workbook (Directory.xlsx) is the source of truth. The CSV is a generated,
git-diffable snapshot that the workspace's scripts/sync_taxonomy.py still reads for
folder moves (--plan-moves / --apply-moves).
"""

import csv
import io
from pathlib import Path

from .workbook import FIELDS, load_topics, to_csv_rows


def export_csv(config, out_path=None, workbook_path=None):
    topics, problems = load_topics(config, workbook_path)
    out = Path(out_path) if out_path else config.taxonomy_csv_export
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(FIELDS)
    for r in to_csv_rows(topics):
        w.writerow(r)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())
    return out, len(topics), problems
