"""`download unavailable`: articles the library cannot supply stop holding a topic open."""

import argparse
import csv
import io
import unittest
from contextlib import redirect_stdout, redirect_stderr

from pipeline import ledger as L
from pipeline.download import bulk
from pipeline.state import Progress
from tests.helpers import TempWorkspace

KEY = "conditions|cardiac|aortic stenosis"


def _args(**kw):
    base = {"pmid": "", "reason": "", "undo": False, "dry_run": False, "publisher": "", "limit": 0,
            "unavailable": False, "fix": False}
    base.update(kw)
    return argparse.Namespace(**base)


def _row(ws, folder, pmid, status):
    r = L.row_from_record(ws.config, {"pmid": pmid, "doi": f"10.1/{pmid}", "title": f"Article {pmid}",
                                      "year": "2021", "first_author": "Smith J", "journal": "JAMA"},
                          "conditions", folder, "user", "r1")
    r["status"] = status
    return r


def _setup(ws):
    folder = ws.config.item_folder_rel("conditions", "Cardiac", "Aortic Stenosis")
    prog = Progress(ws.config.state_dir / "progress.json")
    prog.mark(KEY, "collected", run_id="r1", domain="conditions", category="Cardiac", item="Aortic Stenosis")
    prog.save()
    L.save(ws.config, [_row(ws, folder, "1", "filed"), _row(ws, folder, "2", "manual")])
    return folder


def _run(fn, cfg, args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(cfg, args)
    return rc, out.getvalue(), err.getvalue()


class UnavailableTests(unittest.TestCase):
    def test_marking_unavailable_completes_the_topic(self):
        with TempWorkspace() as ws:
            folder = _setup(ws)
            self.assertEqual(bulk.mark_completed_topics(ws.config), [])      # the manual row holds it open
            rc, out, err = _run(bulk.cmd_unavailable, ws.config, _args(pmid="2", reason="no subscription"))
            self.assertEqual(rc, 0)
            self.assertIn("topic complete: " + KEY, err)
            rows = {r["pmid"]: r for r in L.load(ws.config)}
            self.assertEqual(rows["2"]["status"], "unavailable")
            self.assertEqual(rows["2"]["reason"], "no subscription")
            self.assertTrue(rows["2"]["unavailable_at"])
            self.assertEqual(rows["1"]["status"], "filed")
            self.assertEqual(Progress(ws.config.state_dir / "progress.json").get(KEY)["status"], "downloaded")
            # the manifest keeps the row, with its status, so Resources sees why the PDF is absent
            with open(ws.config.resources_root / folder / "manifest.csv", newline="", encoding="utf-8") as fh:
                by_pmid = {r["pmid"]: r for r in csv.DictReader(fh)}
            self.assertEqual(by_pmid["2"]["status"], "unavailable")
            # it leaves the manual list and shows under --unavailable
            _, listed, _ = _run(bulk.cmd_list, ws.config, _args())
            self.assertIn("DONE — no manual articles pending. (1 marked unavailable", listed)
            _, listed, _ = _run(bulk.cmd_list, ws.config, _args(unavailable=True))
            self.assertIn("Smith J — JAMA", listed)
            self.assertIn("why: no subscription", listed)
            # status report counts it
            _, report, _ = _run(bulk.cmd_status, ws.config, _args())
            self.assertIn('"unavailable": 1', report)

    def test_undo_returns_to_manual_and_reopens_the_topic(self):
        with TempWorkspace() as ws:
            _setup(ws)
            _run(bulk.cmd_unavailable, ws.config, _args(pmid="2"))
            rc, out, err = _run(bulk.cmd_unavailable, ws.config, _args(pmid="2", undo=True))
            self.assertEqual(rc, 0)
            self.assertIn("topic reopened: " + KEY, err)
            rows = {r["pmid"]: r for r in L.load(ws.config)}
            self.assertEqual(rows["2"]["status"], "manual")
            self.assertEqual(rows["2"]["reason"], "")
            self.assertEqual(Progress(ws.config.state_dir / "progress.json").get(KEY)["status"], "collected")

    def test_only_manual_or_pending_rows_change_and_dry_run_writes_nothing(self):
        with TempWorkspace() as ws:
            _setup(ws)
            rc, out, err = _run(bulk.cmd_unavailable, ws.config, _args(pmid="1,2,9", dry_run=True))
            self.assertEqual(rc, 0)
            self.assertIn("1: no manual/pending row (currently filed)", err)
            self.assertIn("9: not in the ledger", err)
            self.assertIn('"dry_run": true', out)
            rows = {r["pmid"]: r for r in L.load(ws.config)}
            self.assertEqual(rows["2"]["status"], "manual")
            self.assertEqual(Progress(ws.config.state_dir / "progress.json").get(KEY)["status"], "collected")
            rc, _, _ = _run(bulk.cmd_unavailable, ws.config, _args(pmid=""))
            self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
