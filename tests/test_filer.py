import os
import tempfile
import unittest
from pathlib import Path

from pipeline.download.filer import match_pdf, file_into_targets, norm_doi
from pipeline.download.oa import is_pdf


def _fake_pdf(path, dois, size=4000):
    body = b"%PDF-1.7\n" + b"".join(b"doi:" + d.encode() + b"\n" for d in dois)
    body += b"x" * max(0, size - len(body))
    Path(path).write_bytes(body)


class FilerTests(unittest.TestCase):
    def test_is_pdf_requires_header_and_minimum_size(self):
        self.assertTrue(is_pdf(b"%PDF-1.4" + b"\0" * 2000))
        self.assertFalse(is_pdf(b"<html>" + b"\0" * 2000))
        self.assertFalse(is_pdf(b"%PDF-1.4"))

    def test_match_by_doi_in_file_ignores_reference_dois(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "download.pdf")
            _fake_pdf(p, ["10.1093/bja/aew123", "10.1016/j.ref.2019.01.001"])
            pending = [{"pmid": "1", "doi": "10.1093/bja/aew123", "doi_suffix": "bja/aew123", "pii": None},
                       {"pmid": "2", "doi": "10.1111/anae.99999", "doi_suffix": "anae.99999", "pii": None}]
            self.assertEqual(match_pdf(p, "download.pdf", pending), ("1", "doi-in-file"))

    def test_ambiguity_breaks_on_metadata_then_reports(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.pdf")
            _fake_pdf(p, ["10.1000/a"] + ["10.1000/b"] * 3)
            pending = [{"pmid": "1", "doi": "10.1000/a", "doi_suffix": "a", "pii": None},
                       {"pmid": "2", "doi": "10.1000/b", "doi_suffix": "b", "pii": None}]
            # both in metadata region → frequency tiebreak → b
            self.assertEqual(match_pdf(p, "x.pdf", pending), ("2", "doi-in-file:frequency-tiebreak"))

    def test_filename_id_fallback_and_unmatched(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "10.1097_ALN.0000000000001234.pdf")
            _fake_pdf(p, [])  # Lippincott-style: no extractable DOI in the bytes
            pending = [{"pmid": "7", "doi": "10.1097/aln.0000000000001234", "doi_suffix": "aln.0000000000001234", "pii": None}]
            self.assertEqual(match_pdf(p, os.path.basename(p), pending), ("7", "filename-id"))
            self.assertEqual(match_pdf(p, "random.pdf", pending)[0], None)

    def test_file_into_targets_moves_then_copies(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "dl.pdf")
            _fake_pdf(src, ["10.1000/z"])
            t1, t2 = os.path.join(d, "A"), os.path.join(d, "B")
            written = file_into_targets(src, [(t1, "z.pdf"), (t2, "z.pdf")])
            self.assertEqual(len(written), 2)
            self.assertFalse(os.path.exists(src))
            self.assertTrue(os.path.exists(os.path.join(t1, "z.pdf")))
            self.assertTrue(os.path.exists(os.path.join(t2, "z.pdf")))
            self.assertEqual(norm_doi("10.1093/BJA/AEW123."), "10.1093/bja/aew123")


if __name__ == "__main__":
    unittest.main()
