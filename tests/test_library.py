import argparse
import unittest

from pipeline import library
from pipeline.download import bulk
from pipeline.state import load_json
from tests.helpers import TempWorkspace


def _seed_library(ws):
    root = ws.config.library_root
    af = root / "Medical Conditions" / "Cardiac" / "Atrial Fibrillation"
    af.mkdir(parents=True)
    (af / "2017_Leitch_CJA_Managing-the-perioperative-patient.pdf").write_bytes(b"%PDF-1.4 x")
    (af / "2025_Haysley_BJAEd_Perioperative-atrial-fibrillation.pdf").write_bytes(b"%PDF-1.4 yy")
    (af / "manifest.csv").write_text(
        "pmid,year,first_author,journal,doi,filename,status,source,pubmed_url,best_link,free_resource\n"
        "40034815,2025,Haysley J,BJA Educ,10.1016/x,2025_Haysley_BJAEd_Perioperative-atrial-fibrillation.pdf,filed,manual,https://pubmed.ncbi.nlm.nih.gov/40034815/,https://doi.org/10.1016/x,\n",
        encoding="utf-8")
    (af / "SUMMARY.md").write_text("# AF\n", encoding="utf-8")
    ph = root / "Medical Conditions" / "Cardiac" / "Phaeochromocytoma"
    ph.mkdir(parents=True)
    (ph / "legacy.pdf").write_bytes(b"%PDF-1.4 z")
    (ph / ".hidden.pdf").write_bytes(b"%PDF-1.4 hidden")
    empty = root / "Surgical Procedures" / "Cardiac Surgery" / "CABG"
    empty.mkdir(parents=True)
    (root / "Not A Domain" / "X" / "Y").mkdir(parents=True)
    (root / "Not A Domain" / "X" / "Y" / "ignored.pdf").write_bytes(b"%PDF-1.4")
    return af


class LibrarySnapshotTests(unittest.TestCase):
    def test_scan_and_write_snapshot(self):
        with TempWorkspace() as ws:
            _seed_library(ws)
            totals = library.write_snapshot(ws.config)
            self.assertEqual(totals, {"folders": 3, "pdfs": 3, "with_pdfs": 2, "with_manifest": 1, "with_summary": 1})
            snap = load_json(library.snapshot_path(ws.config))
            self.assertEqual(snap["schema"], 1)
            self.assertTrue(snap["taken_at"].endswith("Z"))
            af = snap["folders"]["Medical Research/Medical Conditions/Cardiac/Atrial Fibrillation"]
            self.assertEqual((af["domain"], af["category"], af["item"]), ("conditions", "Cardiac", "Atrial Fibrillation"))
            self.assertEqual([p["name"] for p in af["pdfs"]],
                             ["2017_Leitch_CJA_Managing-the-perioperative-patient.pdf",
                              "2025_Haysley_BJAEd_Perioperative-atrial-fibrillation.pdf"])
            self.assertEqual(af["pdfs"][0]["bytes"], 10)
            self.assertTrue(af["has_manifest"] and af["has_summary"])
            self.assertEqual(af["manifest"], [{"pmid": "40034815", "status": "filed", "source": "manual",
                                               "filename": "2025_Haysley_BJAEd_Perioperative-atrial-fibrillation.pdf"}])
            ph = snap["folders"]["Medical Research/Medical Conditions/Cardiac/Phaeochromocytoma"]
            self.assertEqual([p["name"] for p in ph["pdfs"]], ["legacy.pdf"])  # dotfiles skipped
            self.assertFalse(ph["has_manifest"])
            cabg = snap["folders"]["Medical Research/Surgical Procedures/Cardiac Surgery/CABG"]
            self.assertEqual(cabg["pdfs"], [])
            self.assertFalse(any("Not A Domain" in k for k in snap["folders"]))
            # idempotent apart from taken_at
            again = load_json(library.snapshot_path(ws.config))
            library.write_snapshot(ws.config)
            self.assertEqual(again["folders"], load_json(library.snapshot_path(ws.config))["folders"])

    def test_dry_run_and_missing_root(self):
        with TempWorkspace() as ws:
            _seed_library(ws)
            totals = library.write_snapshot(ws.config, dry_run=True)
            self.assertEqual(totals["pdfs"], 3)
            self.assertFalse(library.snapshot_path(ws.config).exists())
            ws.config.library_subdir = "Nowhere"
            self.assertIsNone(library.write_snapshot(ws.config))

    def test_download_status_refreshes_snapshot(self):
        with TempWorkspace() as ws:
            _seed_library(ws)
            rc = bulk.dispatch(ws.config, argparse.Namespace(cmd="status", fix=False))
            self.assertEqual(rc, 0)
            snap = load_json(library.snapshot_path(ws.config))
            self.assertEqual(snap["totals"]["pdfs"], 3)


if __name__ == "__main__":
    unittest.main()
