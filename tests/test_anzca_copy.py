"""`download anzca` — ticked Tier C documents are copied into their topic folders."""

import argparse
import csv
import json
import unittest

from pipeline import ledger as L
from pipeline.download import bulk
from pipeline.download.anzca import cmd_anzca, load_links, save_links, manifest_rows
from pipeline.review import render_from_files
from pipeline.selections import collect
from pipeline.state import load_json, Progress
from tests.helpers import TempWorkspace
from tests.test_review import _candidates, _ranking

FOLDER = "Medical Research/Medical Conditions/Cardiac/Aortic Stenosis"


def _link(cid="pg07", path="ANZCA Standards of Practice/Professional Documents/PG07(A)-Pre-anaesthesia-consultation-2024.pdf",
          url="", folder=FOLDER, status="pending", **extra):
    return dict({"cid": cid, "doc_code": "PG07", "title": "PG07 Pre-anaesthesia consultation 2024", "year": "2024",
                 "path": path, "extracted": "extracted/" + path[:-4] + ".md", "url": url, "folder": folder,
                 "domain": "conditions", "run_id": "r1", "linked_at": "2026-09-24T00:00:00Z", "status": status},
                **extra)


def _pdf(tag):
    """A byte-verifiable stand-in: is_pdf() wants %PDF and at least 1 KB."""
    return (b"%PDF-1.4 " + tag).ljust(1200, b"\n")


def _seed_college_pdf(ws, rel, blob=_pdf(b"college document")):
    p = ws.resources / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(blob)
    return p


def _args(**kw):
    return argparse.Namespace(**dict({"dry_run": False, "retry": False, "no_web": False}, **kw))


def _manifest(ws, folder=FOLDER):
    with (ws.resources / folder / "manifest.csv").open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


class CopyTests(unittest.TestCase):
    def test_copies_local_pdf_keeps_official_filename_and_writes_manifest(self):
        with TempWorkspace() as ws:
            _seed_college_pdf(ws, _link()["path"])
            save_links(ws.config, [_link()])
            cmd_anzca(ws.config, _args())
            dest = ws.resources / FOLDER / "PG07(A)-Pre-anaesthesia-consultation-2024.pdf"
            self.assertTrue(dest.exists())
            self.assertEqual(dest.read_bytes(), _pdf(b"college document"))
            link = load_links(ws.config)[0]
            self.assertEqual((link["status"], link["source"], link["filename"]),
                             ("filed", "library-copy", dest.name))
            self.assertTrue(link["filed_at"].endswith("Z"))
            rows = _manifest(ws)
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["pmid"], rows[0]["filename"], rows[0]["status"], rows[0]["source"],
                              rows[0]["journal"], rows[0]["year"]),
                             ("", dest.name, "filed", "anzca-copy", "ANZCA", "2024"))
            snap = load_json(ws.config.state_dir / "library_snapshot.json")
            self.assertEqual(snap["folders"][FOLDER]["manifest"][0]["source"], "anzca-copy")
            # second run: nothing pending, the copy stays as it is
            cmd_anzca(ws.config, _args())
            self.assertEqual(load_links(ws.config)[0]["attempts"], 1)
            self.assertEqual(dest.read_bytes(), _pdf(b"college document"))

    def test_same_document_ticked_for_two_topics_lands_in_both(self):
        with TempWorkspace() as ws:
            _seed_college_pdf(ws, _link()["path"])
            other = "Medical Research/Surgical Procedures/Cardiac Surgery/Coronary Artery Bypass Grafting"
            save_links(ws.config, [_link(), _link(folder=other, domain="procedures", run_id="r2")])
            cmd_anzca(ws.config, _args())
            for f in (FOLDER, other):
                self.assertTrue((ws.resources / f / "PG07(A)-Pre-anaesthesia-consultation-2024.pdf").exists())
                self.assertEqual(_manifest(ws, f)[0]["source"], "anzca-copy")
            self.assertEqual([l["status"] for l in load_links(ws.config)], ["filed", "filed"])

    def test_missing_local_copy_is_fetched_from_the_college_website(self):
        with TempWorkspace() as ws:
            save_links(ws.config, [_link(url="https://www.anzca.edu.au/x/PG07.pdf")])
            seen = []

            def fetch(url):
                seen.append(url)
                return _pdf(b"from the web"), ""
            cmd_anzca(ws.config, _args(), fetch_fn=fetch)
            self.assertEqual(seen, ["https://www.anzca.edu.au/x/PG07.pdf"])
            dest = ws.resources / FOLDER / "PG07(A)-Pre-anaesthesia-consultation-2024.pdf"
            self.assertEqual(dest.read_bytes(), _pdf(b"from the web"))
            link = load_links(ws.config)[0]
            self.assertEqual((link["status"], link["source"]), ("filed", "anzca-web"))
            self.assertFalse((ws.resources / _link()["path"]).exists())  # the college library is never written

    def test_web_fallback_rejects_non_pdf_and_marks_manual(self):
        with TempWorkspace() as ws:
            save_links(ws.config, [_link(url="https://www.anzca.edu.au/x/PG07.pdf")])
            cmd_anzca(ws.config, _args(), fetch_fn=lambda url: (None, "web fetch returned something that is not a PDF"))
            link = load_links(ws.config)[0]
            self.assertEqual(link["status"], "manual")
            self.assertIn("library copy missing on disk", link["reason"])
            self.assertIn("not a PDF", link["reason"])
            self.assertFalse((ws.resources / FOLDER / "PG07(A)-Pre-anaesthesia-consultation-2024.pdf").exists())
            self.assertFalse((ws.resources / FOLDER / "manifest.csv").exists())
            # not retried without --retry; retried with it
            calls = []
            cmd_anzca(ws.config, _args(), fetch_fn=lambda url: calls.append(url) or (_pdf(b"ok"), ""))
            self.assertEqual(calls, [])
            cmd_anzca(ws.config, _args(retry=True), fetch_fn=lambda url: calls.append(url) or (_pdf(b"ok"), ""))
            self.assertEqual(len(calls), 1)
            self.assertEqual(load_links(ws.config)[0]["status"], "filed")

    def test_missing_local_copy_without_url_or_with_no_web_stays_manual(self):
        with TempWorkspace() as ws:
            save_links(ws.config, [_link(cid="a"), _link(cid="b", url="https://www.anzca.edu.au/x/PG07.pdf")])
            cmd_anzca(ws.config, _args(no_web=True), fetch_fn=lambda url: self.fail("network must not be used"))
            links = {l["cid"]: l for l in load_links(ws.config)}
            self.assertEqual(links["a"]["status"], "manual")
            self.assertIn("no web URL known", links["a"]["reason"])
            self.assertEqual(links["b"]["status"], "manual")
            self.assertIn("--no-web", links["b"]["reason"])

    def test_dry_run_changes_nothing(self):
        with TempWorkspace() as ws:
            _seed_college_pdf(ws, _link()["path"])
            save_links(ws.config, [_link()])
            cmd_anzca(ws.config, _args(dry_run=True))
            self.assertFalse((ws.resources / FOLDER).exists())
            self.assertEqual(load_links(ws.config)[0]["status"], "pending")

    def test_rows_written_before_statuses_existed_are_pending(self):
        with TempWorkspace() as ws:
            _seed_college_pdf(ws, _link()["path"])
            old = _link()
            del old["status"]
            del old["url"]
            del old["year"]
            save_links(ws.config, [old])
            cmd_anzca(ws.config, _args())
            self.assertEqual(load_links(ws.config)[0]["status"], "filed")


class ManifestAndProgressTests(unittest.TestCase):
    def test_manifest_merges_ledger_rows_and_college_copies(self):
        with TempWorkspace() as ws:
            _seed_college_pdf(ws, _link()["path"])
            row = L.row_from_record(ws.config, {"pmid": "1", "doi": "10.1/1", "title": "Article 1", "year": "2021",
                                                "first_author": "Smith J", "journal": "Br J Anaesth", "tier": "A"},
                                    "conditions", FOLDER, "user", "r1")
            row["status"], row["source"] = "filed", "unpaywall"
            L.save(ws.config, [row])
            save_links(ws.config, [_link()])
            cmd_anzca(ws.config, _args())
            rows = _manifest(ws)
            self.assertEqual([r["pmid"] for r in rows], ["1", ""])
            self.assertEqual([r["source"] for r in rows], ["unpaywall", "anzca-copy"])
            # a later ledger-side manifest rewrite keeps the college row
            bulk.write_manifest(ws.config, L.load(ws.config), FOLDER)
            self.assertEqual([r["source"] for r in _manifest(ws)], ["unpaywall", "anzca-copy"])
            self.assertEqual(manifest_rows(load_links(ws.config), "somewhere/else"), [])

    def test_topic_with_only_college_documents_completes(self):
        with TempWorkspace() as ws:
            _seed_college_pdf(ws, _link()["path"])
            prog = Progress(ws.config.state_dir / "progress.json")
            prog.mark("conditions|cardiac|aortic stenosis", "collected", run_id="r1",
                      domain="conditions", category="Cardiac", item="Aortic Stenosis")
            prog.save()
            save_links(ws.config, [_link()])
            self.assertEqual(bulk.mark_completed_topics(ws.config), [])          # still pending
            cmd_anzca(ws.config, _args())
            self.assertEqual(bulk.mark_completed_topics(ws.config), ["conditions|cardiac|aortic stenosis"])

    def test_pending_college_copy_holds_a_topic_open(self):
        with TempWorkspace() as ws:
            prog = Progress(ws.config.state_dir / "progress.json")
            prog.mark("conditions|cardiac|aortic stenosis", "collected", run_id="r1",
                      domain="conditions", category="Cardiac", item="Aortic Stenosis")
            prog.save()
            row = L.row_from_record(ws.config, {"pmid": "1", "doi": "10.1/1", "title": "A", "year": "2021",
                                                "first_author": "Smith J", "journal": "Br J Anaesth"},
                                    "conditions", FOLDER, "user", "r1")
            row["status"] = "filed"
            L.save(ws.config, [row])
            save_links(ws.config, [_link()])
            self.assertEqual(bulk.mark_completed_topics(ws.config), [])
            links = load_links(ws.config)
            links[0]["status"] = "skipped"
            save_links(ws.config, links)
            self.assertEqual(bulk.mark_completed_topics(ws.config), ["conditions|cardiac|aortic stenosis"])


class CollectTests(unittest.TestCase):
    def test_collect_records_url_and_status_and_skips_unticked(self):
        with TempWorkspace() as ws:
            cands = _candidates()
            for r in cands["results"]:
                if r.get("source") == "anzca":
                    r["url"] = "https://www.anzca.edu.au/x/PG07.pdf"
            run_dir = ws.config.run_dir("conditions", "Cardiac", "Aortic Stenosis")
            run_dir.mkdir(parents=True)
            (run_dir / "candidates.json").write_text(json.dumps(cands))
            (run_dir / "ranking.json").write_text(json.dumps(_ranking()))
            render_from_files(ws.config, run_dir / "candidates.json", run_dir / "ranking.json")
            review = ws.config.review_path("conditions", "Cardiac", "Aortic Stenosis")
            text = review.read_text()
            self.assertIn("copy the PDF into the topic folder", text)
            review.write_text(text.replace("- [ ] **PG07", "- [x] **PG07"))
            collect(ws.config)
            link = load_links(ws.config)[0]
            self.assertEqual((link["cid"], link["status"], link["url"], link["year"], link["folder"]),
                             ("pg07", "pending", "https://www.anzca.edu.au/x/PG07.pdf", "2024", FOLDER))
            # untick → skipped; re-tick → pending again; a filed row is never touched
            review.write_text(review.read_text().replace("- [x] **PG07", "- [ ] **PG07"))
            collect(ws.config)
            self.assertEqual(load_links(ws.config)[0]["status"], "skipped")
            review.write_text(review.read_text().replace("- [ ] **PG07", "- [x] **PG07"))
            collect(ws.config)
            self.assertEqual(load_links(ws.config)[0]["status"], "pending")
            _seed_college_pdf(ws, "ANZCA Standards of Practice/PG07.pdf")
            cmd_anzca(ws.config, _args())
            self.assertEqual(load_links(ws.config)[0]["status"], "filed")
            review.write_text(review.read_text().replace("- [x] **PG07", "- [ ] **PG07"))
            collect(ws.config)
            self.assertEqual(load_links(ws.config)[0]["status"], "filed")


if __name__ == "__main__":
    unittest.main()
