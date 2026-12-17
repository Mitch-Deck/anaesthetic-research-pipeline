"""Tier C ranking across collections (ANZCA + Association of Anaesthetists) — offline."""

import unittest

from pipeline.tierc import rank_anzca, to_candidate_record
from pipeline.aoa_refresh import filename_for
from tests.helpers import TempWorkspace

CATALOGUE = """\
- id: pg07-a-pre-anaesthesia-consultation-2024
  title: PG07(A) Pre-anaesthesia consultation 2024
  type: standard
  category: ANZCA Standards of Practice
  path: ANZCA Standards of Practice/Professional Documents/PG07(A)-Pre-anaesthesia-consultation-2024.pdf
  extracted: extracted/ANZCA Standards of Practice/Professional Documents/PG07(A)-Pre-anaesthesia-consultation-2024.md
  status: current
- id: malignant-hyperthermia-2020-2021-association-of-anaesthetists
  title: Malignant hyperthermia 2020 - 2021 - Association of Anaesthetists
  type: guideline
  category: Association of Anaesthetists
  path: Association of Anaesthetists/Guidelines/Malignant hyperthermia 2020 - 2021 - Association of Anaesthetists.pdf
  extracted: extracted/Association of Anaesthetists/Guidelines/Malignant hyperthermia 2020 - 2021 - Association of Anaesthetists.md
  status: current
- id: quick-reference-handbook-2023-association-of-anaesthetists
  title: Quick Reference Handbook - 2023 - Association of Anaesthetists
  type: handbook
  category: Association of Anaesthetists
  path: Association of Anaesthetists/Quick Reference Handbook/Quick Reference Handbook - 2023 - Association of Anaesthetists.pdf
  extracted: extracted/Association of Anaesthetists/Quick Reference Handbook/Quick Reference Handbook - 2023 - Association of Anaesthetists.md
  status: current
"""


def _seed(ws):
    r = ws.resources
    (r / "catalogue").mkdir(parents=True)
    (r / "catalogue" / "catalogue.yaml").write_text(CATALOGUE, encoding="utf-8")
    docs = {
        # the ranker drops a document with no title hit and fewer than three phrase hits
        "extracted/ANZCA Standards of Practice/Professional Documents/PG07(A)-Pre-anaesthesia-consultation-2024.md":
            "<!-- page 1 -->\nPre-anaesthesia consultation. Malignant hyperthermia susceptibility must be asked about; "
            "a family history of malignant hyperthermia matters.\n"
            "<!-- page 2 -->\nRefer suspected malignant hyperthermia to a testing centre.\n",
        "extracted/ANZCA Standards of Practice/Anaesthetic Incident Reporting/Mortality-form.md":
            "<!-- page 1 -->\nmalignant hyperthermia malignant hyperthermia malignant hyperthermia\n",
        "extracted/Association of Anaesthetists/Guidelines/Malignant hyperthermia 2020 - 2021 - Association of Anaesthetists.md":
            "<!-- page 1 -->\nMalignant hyperthermia crisis: dantrolene 2.5 mg/kg. Malignant hyperthermia is rare.\n"
            "<!-- page 2 -->\nMalignant hyperthermia follow-up.\n",
        "extracted/Association of Anaesthetists/Quick Reference Handbook/Quick Reference Handbook - 2023 - Association of Anaesthetists.md":
            "<!-- page 1 -->\nContents.\n<!-- page 3 -->\n3-8 Malignant hyperthermia crisis card. Suspect malignant "
            "hyperthermia when… Treat malignant hyperthermia with dantrolene.\n"
            "<!-- page 9 -->\nAnaphylaxis card.\n",
    }
    for rel, text in docs.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


class TierCTests(unittest.TestCase):
    def test_ranks_every_collection_and_tags_the_issuer(self):
        with TempWorkspace() as ws:
            _seed(ws)
            rows = rank_anzca(ws.config, "Malignant Hyperthermia", aliases=["MH"])
            titles = [r["title"] for r in rows]
            # the catalogue title carries the filename's ` - Year - Issuer` suffix; rows show the document's own title
            self.assertIn("Malignant hyperthermia 2020", titles)
            self.assertIn("Quick Reference Handbook", titles)
            self.assertIn("PG07(A) Pre-anaesthesia consultation 2024", titles)
            self.assertNotIn("Mortality form", " ".join(titles))       # excluded sub-folder still honoured
            by = {r["title"]: r for r in rows}
            mh = by["Malignant hyperthermia 2020"]
            self.assertEqual((mh["issuer"], mh["cite_as"], mh["collection_key"], mh["doc_code"], mh["year"]),
                             ("Association of Anaesthetists", "AoA", "aoa", "", "2021"))
            self.assertEqual(rows[0]["title"], mh["title"])             # title hits outrank a passing mention
            pg = by["PG07(A) Pre-anaesthesia consultation 2024"]
            self.assertEqual((pg["issuer"], pg["collection_key"], pg["doc_code"]), ("ANZCA", "anzca", "PG07(A)"))
            qrh = by["Quick Reference Handbook"]
            self.assertEqual([h["page"] for h in qrh["hits"]], [3])   # the card's page, for the review line
            rec = to_candidate_record(mh)
            self.assertEqual((rec["source"], rec["tier"], rec["journal"], rec["first_author"], rec["issuer"]),
                             ("anzca", "C", "Association of Anaesthetists", "Association of Anaesthetists",
                              "Association of Anaesthetists"))
            self.assertEqual(rec["catalogue_id"], "malignant-hyperthermia-2020-2021-association-of-anaesthetists")
            self.assertTrue(rec["path"].startswith("Association of Anaesthetists/Guidelines/"))

    def test_older_config_without_tierc_block_still_ranks_anzca(self):
        with TempWorkspace() as ws:
            _seed(ws)
            ws.config.tierc_collections = [dict(ws.config.anzca, key="anzca", label="ANZCA", cite_as="ANZCA",
                                                exclude_subfolders=["Anaesthetic Incident Reporting"],
                                                exclude_filename_patterns=[])]
            rows = rank_anzca(ws.config, "Malignant Hyperthermia")
            self.assertEqual([r["issuer"] for r in rows], ["ANZCA"])

    def test_filename_follows_the_guideline_convention(self):
        self.assertEqual(filename_for("Malignant hyperthermia 2020", "2021", "Association of Anaesthetists"),
                         "Malignant hyperthermia 2020 - 2021 - Association of Anaesthetists.pdf")
        self.assertEqual(filename_for("Audio/visual recording of doctors: guidance?", "", "AoA"),
                         "Audio-visual recording of doctors - guidance - n.d. - AoA.pdf")
        long = ("Fire safety and emergency evacuation guidelines for intensive care units and operating theatres - "
                "for use in the event of fire, flood, power cut, oxygen supply failure, noxious gas, structural "
                "collapse or other critical incidents")
        name = filename_for(long, "2021", "Association of Anaesthetists")
        self.assertLess(len(name.encode("utf-8")), 200)
        self.assertTrue(name.startswith("Fire safety and emergency evacuation guidelines for intensive care units"))
        self.assertTrue(name.endswith(" - 2021 - Association of Anaesthetists.pdf"))
        self.assertNotIn("  ", name)

    def test_download_links_with_spaces_are_made_request_safe(self):
        from pipeline.aoa_refresh import _abs
        self.assertEqual(_abs("/Portals/0/PDFs/Guidelines PDFs/Guideline_x 2014.pdf?ver=2018-07-11-163752-990",
                              "https://anaesthetists.org/Guidelines-and-publications/Guidelines/X"),
                         "https://anaesthetists.org/Portals/0/PDFs/Guidelines%20PDFs/Guideline_x%202014.pdf?ver=2018-07-11-163752-990")
        # already-encoded links are left alone
        self.assertEqual(_abs("https://anaesthetists.org/Portals/0/PDFs/Guidelines%20PDFs/anae15825_A.pdf", "https://x/"),
                         "https://anaesthetists.org/Portals/0/PDFs/Guidelines%20PDFs/anae15825_A.pdf")


if __name__ == "__main__":
    unittest.main()


class CatalogueScannerTests(unittest.TestCase):
    def test_wrapped_yaml_scalars_are_folded(self):
        """PyYAML (width=100) wraps a long path onto an indented continuation line; the
        scanner must fold it back so the extracted path matches the file on disk."""
        import tempfile, os
        from pipeline.tierc import load_catalogue_index
        text = (
            "- id: quick-reference-handbook-2023-association-of-anaesthetists\n"
            "  title: Quick Reference Handbook - 2023 - Association of Anaesthetists\n"
            "  type: handbook\n"
            "  category: Association of Anaesthetists\n"
            "  path: Association of Anaesthetists/Quick Reference Handbook/Quick Reference Handbook - 2023 - Association\n"
            "    of Anaesthetists.pdf\n"
            "  extracted: extracted/Association of Anaesthetists/Quick Reference Handbook/Quick Reference Handbook\n"
            "    - 2023 - Association of Anaesthetists.md\n"
            "  pages: 30\n"
            "  tags: []\n"
            "  status: current\n"
            "  summary: ''\n"
            "- id: pg07\n"
            "  title: 'PG07: it''s quoted'\n"
            "  path: ANZCA Standards of Practice/PG07.pdf\n"
            "  extracted: extracted/ANZCA Standards of Practice/PG07.md\n"
            "  status: current\n")
        fd, tmp = tempfile.mkstemp(suffix=".yaml"); os.close(fd)
        try:
            open(tmp, "w", encoding="utf-8").write(text)
            idx = load_catalogue_index(tmp)
        finally:
            os.unlink(tmp)
        key = "extracted/Association of Anaesthetists/Quick Reference Handbook/Quick Reference Handbook - 2023 - Association of Anaesthetists.md"
        self.assertIn(key, idx)
        self.assertEqual(idx[key]["id"], "quick-reference-handbook-2023-association-of-anaesthetists")
        self.assertEqual(idx[key]["path"], "Association of Anaesthetists/Quick Reference Handbook/Quick Reference Handbook - 2023 - Association of Anaesthetists.pdf")
        self.assertEqual(idx[key]["summary"], "")
        self.assertEqual(idx["extracted/ANZCA Standards of Practice/PG07.md"]["title"], "PG07: it's quoted")
