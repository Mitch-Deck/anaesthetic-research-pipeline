import unittest

from pipeline.workbook import load_topics, read_workbook, lookup, categories
from pipeline.naming import topic_key, norm, folder_safe, build_filename
from tests.helpers import TempWorkspace, write_xlsx, HEADER


class WorkbookTests(unittest.TestCase):
    def test_reads_all_sheets_by_header_and_tolerates_blank_leading_row(self):
        with TempWorkspace() as ws:
            topics, problems = load_topics(ws.config)
            self.assertEqual(problems, [])
            self.assertEqual(len(topics), 6)
            domains = {t["domain"] for t in topics}
            self.assertEqual(domains, {"conditions", "procedures", "complications"})
            cabg = [t for t in topics if t["item"] == "Coronary Artery Bypass Grafting"][0]
            self.assertEqual(cabg["aliases"], ["CABG"])
            self.assertEqual(cabg["row"], 3)  # header on Excel row 2 because of the blank row

    def test_sparse_cells_do_not_shift_columns(self):
        with TempWorkspace() as ws:
            topics, _ = load_topics(ws.config)
            lhf = [t for t in topics if t["item"] == "Left Heart Failure"][0]
            self.assertEqual(lhf["aliases"], ["Congestive Cardiac Failure"])
            self.assertEqual(lhf["lo_codes"], "")
            asth = [t for t in topics if t["item"] == "Asthma"][0]
            self.assertEqual(asth["aliases"], [])

    def test_problem_rows_are_reported_not_fatal(self):
        with TempWorkspace() as ws:
            sheets = {
                "Medical Conditions": [HEADER,
                                       ["conditions", "", "", "Orphan Item", "", "", ""],
                                       ["conditions", "Bad/Cat", "", "Slashy", "", "", ""],
                                       ["conditions", "Cardiac", "", "Dup", "", "", ""],
                                       ["conditions", "Cardiac", "", "Dup", "", "", ""]],
                "Procedures": [HEADER],
                "Complications": [HEADER],
            }
            write_xlsx(ws.workbook, sheets)
            topics, problems = load_topics(ws.config)
            self.assertEqual([t["item"] for t in topics], ["Dup"])
            self.assertEqual(len(problems), 3)

    def test_lookup_by_alias_and_categories(self):
        with TempWorkspace() as ws:
            topics, _ = load_topics(ws.config)
            hit = lookup(topics, "complications", "perioperative anaphylaxis")
            self.assertEqual(len(hit), 1)
            self.assertEqual(hit[0]["item"], "Anaphylaxis")
            self.assertEqual(categories(topics, "conditions"), ["Cardiac", "Respiratory"])


class NamingTests(unittest.TestCase):
    def test_norm_and_key(self):
        self.assertEqual(norm("Head, Neck, ENT & Dental"), "head neck ent and dental")
        self.assertEqual(norm("Shock - Hypovolaemic (acute)"), "shock hypovolaemic")
        self.assertEqual(topic_key("conditions", "Cardiac", "Aortic Stenosis"),
                         "conditions|cardiac|aortic stenosis")

    def test_folder_safe(self):
        self.assertEqual(folder_safe("Metabolic / Endocrine"), "Metabolic & Endocrine")

    def test_filename_is_canonical(self):
        rec = {"year": "2022", "first_author": "Halvorsen S", "journal": "Eur Heart J",
               "title": "2022 ESC Guidelines on cardiovascular assessment and management of patients undergoing non-cardiac surgery"}
        fn = build_filename(rec, {"eur heart j": "EurHeartJ"})
        self.assertTrue(fn.startswith("2022_Halvorsen_EurHeartJ_2022-ESC-Guidelines-on-cardiovascular"))
        self.assertTrue(fn.endswith(".pdf"))
        self.assertLessEqual(len(fn), 110)


if __name__ == "__main__":
    unittest.main()
