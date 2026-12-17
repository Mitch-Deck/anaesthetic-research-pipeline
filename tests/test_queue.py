import unittest

from pipeline.queue import next_topic, pending, review_workbook, status_counts
from pipeline.state import Progress, load_json
from pipeline.workbook import load_topics
from tests.helpers import TempWorkspace, write_xlsx, sample_sheets


class QueueTests(unittest.TestCase):
    def test_priority_order_and_progress_removes_topics(self):
        with TempWorkspace() as ws:
            topics, _ = load_topics(ws.config)
            prog = Progress(ws.config.state_dir / "progress.json")
            first = next_topic(ws.config, topics, prog)
            self.assertEqual(first["domain"], "conditions")
            self.assertEqual(first["item"], "Aortic Stenosis")
            prog.mark(first["key"], "searched", run_id="r1")
            prog.mark("conditions|cardiac|left heart failure", "error")
            self.assertEqual(next_topic(ws.config, topics, prog)["item"], "Left Heart Failure")  # retry allowed
            prog.mark("conditions|cardiac|left heart failure", "error")
            self.assertEqual(next_topic(ws.config, topics, prog)["item"], "Asthma")  # retry cap hit
            self.assertEqual(next_topic(ws.config, topics, prog, domain="procedures")["item"],
                             "Coronary Artery Bypass Grafting")
            counts = status_counts(ws.config, topics, prog)
            self.assertEqual(counts["conditions"]["searched"], 1)
            self.assertEqual(counts["conditions"]["error"], 1)
            self.assertEqual(len(pending(ws.config, topics, prog, "complications")), 2)

    def test_review_detects_add_remove_rename_recategorise(self):
        with TempWorkspace() as ws:
            prog = Progress(ws.config.state_dir / "progress.json")
            base = review_workbook(ws.config, prog)
            self.assertTrue(base["first_run"])
            self.assertEqual(base["topic_count"], 6)

            sheets = sample_sheets()
            mc = sheets["Medical Conditions"]
            mc.append(["conditions", "Respiratory", "Respiratory", "COPD", "", "", ""])   # added
            mc[1][1] = "Vascular"                                                       # Aortic Stenosis re-categorised
            mc[2][3] = "Left Ventricular Failure"                                       # renamed
            mc[2][4] = "Left Heart Failure|Congestive Cardiac Failure"                  # old name kept as alias
            del sheets["Complications"][1]                                              # Cardiac Arrest removed
            write_xlsx(ws.workbook, sheets)

            prog.mark("conditions|cardiac|aortic stenosis", "searched", run_id="r1")
            run_dir = ws.config.run_dir("conditions", "Cardiac", "Aortic Stenosis")
            run_dir.mkdir(parents=True)
            (run_dir / "candidates.json").write_text("{}")

            rep = review_workbook(ws.config, prog, apply_renames=True)
            self.assertEqual([a["item"] for a in rep["added"]], ["COPD"])
            self.assertEqual([r["item"] for r in rep["removed"]], ["Cardiac Arrest"])
            self.assertEqual(len(rep["recategorised"]), 1)
            self.assertEqual(rep["recategorised"][0]["new"]["category"], "Vascular")
            self.assertEqual(len(rep["renamed"]), 1)
            self.assertEqual(rep["renamed"][0]["new"]["item"], "Left Ventricular Failure")
            # key move applied: progress + run dir followed the topic
            self.assertIn("conditions|vascular|aortic stenosis", prog.topics)
            self.assertNotIn("conditions|cardiac|aortic stenosis", prog.topics)
            self.assertTrue(ws.config.run_dir("conditions", "Vascular", "Aortic Stenosis").exists())
            # the added topic is now pending
            topics, _ = load_topics(ws.config)
            self.assertIn("COPD", [t["item"] for t in pending(ws.config, topics, prog)])

    def test_second_review_with_no_change_is_quiet(self):
        with TempWorkspace() as ws:
            prog = Progress(ws.config.state_dir / "progress.json")
            review_workbook(ws.config, prog)
            rep = review_workbook(ws.config, prog)
            self.assertFalse(rep["first_run"])
            self.assertEqual((rep["added"], rep["removed"], rep["renamed"], rep["recategorised"]), ([], [], [], []))

    def test_snapshot_carries_the_full_workbook_row(self):
        with TempWorkspace() as ws:
            prog = Progress(ws.config.state_dir / "progress.json")
            review_workbook(ws.config, prog)
            snap = load_json(ws.config.state_dir / "workbook_snapshot.json")
            t = snap["topics"]["conditions|cardiac|aortic stenosis"]
            self.assertEqual(t["aliases"], ["AS"])
            self.assertEqual(t["lo_codes"], "BT_PO 1.5")
            self.assertEqual(t["category_syllabus"], "Cardiac / Cardiovascular")
            self.assertEqual(t["notes"], "")


if __name__ == "__main__":
    unittest.main()
