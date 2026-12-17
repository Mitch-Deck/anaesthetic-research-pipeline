import argparse
import datetime
import unittest

from pipeline import ledger as L
from pipeline.download import bulk, libkey
from pipeline.state import load_json, utc_now, Progress
from tests.helpers import TempWorkspace


def _row(pmid, folder, doi="10.1111/anae.1", status="manual", **extra):
    r = {"key": L.make_key(pmid, folder), "pmid": pmid, "doi": doi, "pmcid": "", "title": "T",
         "year": "2020", "first_author": "Smith J", "journal": "Anaesthesia", "tier": "A",
         "publisher": "Wiley", "links": {"pubmed": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                                         "doi": f"https://doi.org/{doi}"},
         "target": {"domain": "conditions", "folder": folder, "filename": f"2020_Smith_Anaesthesia_{pmid}.pdf"},
         "oa": {"is_oa": False, "pdf_url": ""}, "selected_by": "user", "selected_at": utc_now(),
         "run_id": "r1", "status": status, "source": "manual" if status == "manual" else "", "filed_at": ""}
    r.update(extra)
    return r


FOLDER_A = "Medical Research/Medical Conditions/Cardiac/Aortic Stenosis"
FOLDER_B = "Medical Research/Medical Conditions/Respiratory/Asthma"
PDF = b"%PDF-1.5\n" + b"x" * 3000


def _args(**kw):
    base = dict(publisher="", pmid="", limit=0, retry=False, include_pending=False, dry_run=False,
                login=False, headed=False)
    base.update(kw)
    return argparse.Namespace(**base)


class PureHelperTests(unittest.TestCase):
    def test_urls_and_login_detection(self):
        with TempWorkspace() as ws:
            cfg = ws.config
            self.assertEqual(libkey.libkey_url(cfg, "10.1111/anae.1"), "https://libkey.io/libraries/1231/10.1111/anae.1")
            p = libkey.proxied(cfg, "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1111/anae.1?download=true")
            self.assertTrue(p.startswith("https://login.ezproxy.anzca.edu.au/login?qurl=https%3A%2F%2Fonlinelibrary"))
            self.assertEqual(libkey.unproxied_host(cfg, "www-clinicalkey-com-au.ezproxy.anzca.edu.au"), "www.clinicalkey.com.au")
            self.assertEqual(libkey.unproxied_host(cfg, "www.sciencedirect.com"), "www.sciencedirect.com")
            land = "https://journals-sagepub-com.ezproxy.anzca.edu.au/doi/10.1177/x"
            self.assertEqual(libkey.proxied_like(cfg, land, "https://journals.sagepub.com/doi/pdf/10.1177/x?download=true"),
                             "https://journals-sagepub-com.ezproxy.anzca.edu.au/doi/pdf/10.1177/x?download=true")
            self.assertTrue(libkey.proxied_like(cfg, land, "https://www.clinicalkey.com.au/a.pdf").startswith(
                "https://login.ezproxy.anzca.edu.au/login?qurl="))
            self.assertTrue(libkey.proxied_like(cfg, "https://libkey.io/x", "https://journals.sagepub.com/a").startswith(
                "https://login.ezproxy.anzca.edu.au/login?qurl="))
            self.assertTrue(libkey.is_login_url(cfg, "https://login.ezproxy.anzca.edu.au/login?url=https://x"))
            self.assertFalse(libkey.is_login_url(cfg, "https://onlinelibrary-wiley-com.ezproxy.anzca.edu.au/doi/x"))
            self.assertTrue(libkey.is_proxied_host(cfg, "https://onlinelibrary-wiley-com.ezproxy.anzca.edu.au/doi/x"))
            self.assertFalse(libkey.is_proxied_host(cfg, "https://login.ezproxy.anzca.edu.au/login"))
            self.assertFalse(libkey.is_proxied_host(cfg, "https://libkey.io/libraries/1231/x"))

    def test_publisher_templates(self):
        self.assertEqual(libkey.publisher_pdf_urls("10.1111/j.1365-2044.2006.04834.x")[0],
                         "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1111/j.1365-2044.2006.04834.x?download=true")
        self.assertEqual(libkey.publisher_pdf_urls("10.1177/0310057X251355288"),
                         ["https://journals.sagepub.com/doi/pdf/10.1177/0310057X251355288?download=true"])
        self.assertEqual(libkey.publisher_pdf_urls("10.1007/s00134-020-1"),
                         ["https://link.springer.com/content/pdf/10.1007/s00134-020-1.pdf"])
        # Elsevier needs the PII from the ClinicalKey / ScienceDirect landing URL
        self.assertEqual(libkey.publisher_pdf_urls("10.1016/j.accpm.2018.02.021"), [])
        urls = libkey.publisher_pdf_urls(
            "10.1016/j.accpm.2018.02.021",
            "https://www-clinicalkey-com-au.ezproxy.anzca.edu.au/#!/content/journal/1-s2.0-S2352556818300171")
        self.assertEqual(len(urls), 1)
        self.assertIn("watermarked/1-s2.0-S2352556818300171.pdf", urls[0])
        # a ScienceDirect landing gets no template (it refuses automated delivery)
        self.assertEqual(libkey.publisher_pdf_urls(
            "10.1016/j.accpm.2018.02.021",
            "https://www-sciencedirect-com.ezproxy.anzca.edu.au/science/article/pii/S2352556818300171"), [])
        self.assertEqual(libkey.publisher_pdf_urls("10.1097/ALN.0"), [])
        self.assertEqual(libkey.publisher_pdf_urls(""), [])

    def test_pii_and_link_ranking(self):
        self.assertEqual(libkey.pii_from_url("https://x/1-s2.0-S0007091222000691"), "S0007091222000691")
        self.assertIsNone(libkey.pii_from_url("https://x/doi/10.1111/anae"))
        ranked = libkey.rank_pdf_links([
            ("Supporting Information", "https://p/x/supp.pdf"),
            ("Download PDF", "https://p/doi/epdf/10.1/x"),
            ("PDF", "https://p/doi/pdfdirect/10.1/x?download=true"),
            ("citation_pdf_url", "https://p/doi/pdf/10.1/x"),
            ("PDF", "https://p/doi/pdfdirect/10.1/x?download=true"),
        ])
        self.assertEqual([h for _, h in ranked], [
            "https://p/doi/pdf/10.1/x",
            "https://p/doi/pdfdirect/10.1/x?download=true",
            "https://p/x/supp.pdf",
            "https://p/doi/epdf/10.1/x",
        ])

    def test_own_links_prefers_this_article_and_drops_references(self):
        P = "https://www-sciencedirect-com.ezproxy.anzca.edu.au/science/article/pii/"
        links = [("View PDF", P + "S0300957296009768/pdfft?md5=1&pid=1-s2.0-S0300957296009768-main.pdf"),
                 ("View PDF", P + "S1521689605000595/pdfft?md5=2&pid=1-s2.0-S1521689605000595-main.pdf"),
                 ("Download", "https://x/some/other.pdf"),
                 ("Ref", "https://x/doi/pdf/10.1000/other")]
        out = libkey.own_links(links, "10.1016/j.bpa.2005.08.002", "S1521689605000595")
        self.assertEqual([h for _, h in out],
                         [P + "S1521689605000595/pdfft?md5=2&pid=1-s2.0-S1521689605000595-main.pdf",
                          "https://x/some/other.pdf"])
        # DOI-named links and no PII known
        out = libkey.own_links([("PDF", "https://p/doi/pdf/10.1177/0310057X20945325?download=true"),
                                ("PDF", "https://p/doi/pdf/10.1177/other")], "10.1177/0310057X20945325")
        self.assertEqual([h for _, h in out], ["https://p/doi/pdf/10.1177/0310057X20945325?download=true"])

    def test_proxy_host_and_viewer_urls(self):
        with TempWorkspace() as ws:
            self.assertEqual(libkey.proxy_host_url(ws.config, "https://www.clinicalkey.com.au/service/x.pdf?a=1"),
                             "https://www-clinicalkey-com-au.ezproxy.anzca.edu.au/service/x.pdf?a=1")
        page, pdf = libkey.clinicalkey_urls("S2352556824000717")
        self.assertTrue(page.endswith("playContent/1-s2.0-S2352556824000717"))
        self.assertIn("watermarked/1-s2.0-S2352556824000717.pdf", pdf)
        self.assertEqual(libkey.clinicalkey_urls(None), (None, None))
        frames = ["about:blank", "https://www.googletagmanager.com/ns.html?id=x",
                  "https://oce-ovid-com.ezproxy.anzca.edu.au/pdfviewer/web/viewer.html?file=https://assets.ovid.com/J/a/root/v/x/r/application-pdf?tok",
                  "https://p/embed/paper.pdf?x=1", ""]
        self.assertEqual(libkey.viewer_file_urls(frames),
                         ["https://assets.ovid.com/J/a/root/v/x/r/application-pdf?tok", "https://p/embed/paper.pdf?x=1"])

    def test_verify_blob(self):
        ours = b"%PDF-1.4\ndoi:10.1016/j.bpa.2005.08.002 ref 10.1000/zzz\n" + b"x" * 3000
        self.assertEqual(libkey.verify_blob(ours, "10.1016/j.bpa.2005.08.002"), (True, ""))
        none = b"%PDF-1.4\nno identifiers here\n" + b"x" * 3000
        self.assertEqual(libkey.verify_blob(none, "10.1016/j.bpa.2005.08.002"), (True, "doi not embedded in pdf"))
        glued = b"%PDF-1.4\nhttps://doi.org/10.1097/EJA.0000000000001536)/s/url\n" + b"x" * 3000
        self.assertEqual(libkey.verify_blob(glued, "10.1097/EJA.0000000000001536"), (True, ""))
        other = b"%PDF-1.4\ndoi:10.1000/other.1\n" + b"x" * 3000
        ok, why = libkey.verify_blob(other, "10.1016/j.bpa.2005.08.002")
        self.assertFalse(ok)
        self.assertIn("10.1000/other.1", why)
        self.assertEqual(libkey.verify_blob(other, ""), (True, ""))

    def test_recently_tried_and_anti_bot(self):
        now = datetime.datetime(2026, 9, 24, tzinfo=datetime.timezone.utc)
        self.assertFalse(libkey.recently_tried({}, 7, now))
        self.assertTrue(libkey.recently_tried({"libkey": {"tried_at": "2026-09-20T00:00:00Z"}}, 7, now))
        self.assertFalse(libkey.recently_tried({"libkey": {"tried_at": "2026-09-10T00:00:00Z"}}, 7, now))
        self.assertFalse(libkey.recently_tried({"libkey": {"tried_at": "2026-09-23T00:00:00Z"}}, 0, now))
        self.assertFalse(libkey.recently_tried({"libkey": {"tried_at": "garbage"}}, 7, now))
        self.assertTrue(libkey.looks_anti_bot("Just a moment...", ""))
        self.assertFalse(libkey.looks_anti_bot("Anaesthesia | Wiley", "Diabetes mellitus: anaesthetic management"))

    def test_libkey_buttons(self):
        links = [("Find another article", "https://libkey.io/"),
                 ("DOWNLOAD PDF", "https://libkey.io/libraries/1231/articles/29673663/full-text-file"),
                 ("ARTICLE LINK", "https://libkey.io/libraries/1231/articles/29673663/content-location")]
        self.assertEqual(libkey._libkey_buttons(links), {
            "full-text-file": "https://libkey.io/libraries/1231/articles/29673663/full-text-file",
            "content-location": "https://libkey.io/libraries/1231/articles/29673663/content-location"})
        self.assertEqual(libkey._libkey_buttons([("x", "https://libkey.io/")]), {})

    def test_settings_overlay_defaults(self):
        with TempWorkspace() as ws:
            s = libkey.settings(ws.config)
            self.assertEqual(s["keychain_service"], "anzca-library")
            self.assertEqual(s["ezproxy_login"], "https://login.ezproxy.anzca.edu.au/login")
            self.assertIn("login_wait_seconds", s)


class CmdLibkeyTests(unittest.TestCase):
    def _ledger(self, ws, rows):
        ws.config.library_access = dict(ws.config.library_access, delay_seconds=0)
        L.save(ws.config, rows)

    def test_files_into_every_target_and_stamps_failures(self):
        with TempWorkspace() as ws:
            cfg = ws.config
            self._ledger(ws, [_row("1", FOLDER_A), _row("1", FOLDER_B),   # one guideline, two topics
                              _row("2", FOLDER_A, doi="10.1016/j.bja.1"),
                              _row("3", FOLDER_A, doi=""),                  # no DOI → skipped
                              _row("4", FOLDER_A, status="pending")])       # pending → not tried by default
            calls = []

            def fetch(rec):
                calls.append(rec["pmid"])
                if rec["pmid"] == "1":
                    return PDF, "libkey:full-text-file", ""
                return None, "", "no PDF captured (landed on clinicalkey)"

            rc = bulk.cmd_libkey(cfg, _args(), fetch_fn=fetch)
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["1", "2"])
            rows = {r["key"]: r for r in L.load(cfg)}
            one_a, one_b = rows[L.make_key("1", FOLDER_A)], rows[L.make_key("1", FOLDER_B)]
            self.assertEqual((one_a["status"], one_a["source"]), ("downloaded", "libkey:full-text-file"))
            self.assertEqual(one_b["status"], "downloaded")
            self.assertTrue((cfg.resources_root / FOLDER_A / "2020_Smith_Anaesthesia_1.pdf").exists())
            self.assertTrue((cfg.resources_root / FOLDER_B / "2020_Smith_Anaesthesia_1.pdf").exists())
            self.assertEqual(one_a["libkey"]["attempts"], 1)
            two = rows[L.make_key("2", FOLDER_A)]
            self.assertEqual(two["status"], "manual")
            self.assertEqual(two["reason"], "no PDF captured (landed on clinicalkey)")
            self.assertTrue(two["libkey"]["tried_at"].endswith("Z"))
            self.assertEqual(rows[L.make_key("4", FOLDER_A)]["status"], "pending")
            manifest = (cfg.resources_root / FOLDER_A / "manifest.csv").read_text(encoding="utf-8")
            self.assertIn("2020_Smith_Anaesthesia_1.pdf,downloaded,libkey:full-text-file", manifest)
            self.assertIn(",manual,manual,", manifest)
            snap = load_json(cfg.state_dir / "library_snapshot.json")
            self.assertEqual(snap["totals"]["pdfs"], 2)

    def test_recent_failures_skipped_unless_retry_and_filters(self):
        with TempWorkspace() as ws:
            cfg = ws.config
            recent = {"tried_at": utc_now(), "attempts": 1, "note": "x"}
            self._ledger(ws, [_row("1", FOLDER_A, libkey=recent),
                              _row("2", FOLDER_A, publisher="Elsevier"),
                              _row("3", FOLDER_A, status="pending")])
            calls = []
            fetch = lambda rec: (calls.append(rec["pmid"]), (None, "", "nope"))[1]  # noqa: E731
            bulk.cmd_libkey(cfg, _args(), fetch_fn=fetch)
            self.assertEqual(calls, ["2"])
            calls.clear()
            bulk.cmd_libkey(cfg, _args(retry=True, include_pending=True, publisher="wiley"), fetch_fn=fetch)
            self.assertEqual(calls, ["1", "3"])
            self.assertEqual({r["pmid"]: r["status"] for r in L.load(cfg)}["3"], "manual")
            calls.clear()
            bulk.cmd_libkey(cfg, _args(retry=True, pmid="2", limit=5), fetch_fn=fetch)
            self.assertEqual(calls, ["2"])
            calls.clear()
            bulk.cmd_libkey(cfg, _args(retry=True, limit=1), fetch_fn=fetch)
            self.assertEqual(len(calls), 1)

    def test_needs_login_stops_cleanly_and_keeps_rows_untouched(self):
        with TempWorkspace() as ws:
            cfg = ws.config
            self._ledger(ws, [_row("1", FOLDER_A), _row("2", FOLDER_A)])

            def fetch(rec):
                raise libkey.NeedsLogin("session expired")

            rc = bulk.cmd_libkey(cfg, _args(), fetch_fn=fetch)
            self.assertEqual(rc, 3)
            for r in L.load(cfg):
                self.assertEqual(r["status"], "manual")
                self.assertNotIn("libkey", r)

    def test_unexpected_error_is_per_article(self):
        with TempWorkspace() as ws:
            cfg = ws.config
            self._ledger(ws, [_row("1", FOLDER_A), _row("2", FOLDER_A)])

            def fetch(rec):
                if rec["pmid"] == "1":
                    raise RuntimeError("Target closed")
                return PDF, "libkey:page-link", "PDF"

            rc = bulk.cmd_libkey(cfg, _args(), fetch_fn=fetch)
            self.assertEqual(rc, 0)
            rows = {r["pmid"]: r for r in L.load(cfg)}
            self.assertEqual(rows["1"]["reason"], "error: Target closed")
            self.assertEqual(rows["2"]["status"], "downloaded")

    def test_dry_run_writes_nothing(self):
        with TempWorkspace() as ws:
            cfg = ws.config
            self._ledger(ws, [_row("1", FOLDER_A)])
            before = (cfg.state_dir / "selections.jsonl").read_text(encoding="utf-8")
            rc = bulk.cmd_libkey(cfg, _args(dry_run=True), fetch_fn=lambda rec: (PDF, "x", ""))
            self.assertEqual(rc, 0)
            self.assertEqual((cfg.state_dir / "selections.jsonl").read_text(encoding="utf-8"), before)
            self.assertFalse((cfg.resources_root / FOLDER_A).exists())


class MarkCompletedTopicsTests(unittest.TestCase):
    def test_marks_only_fully_filed_collected_topics(self):
        with TempWorkspace() as ws:
            cfg = ws.config
            L.save(cfg, [_row("1", FOLDER_A, status="filed"), _row("2", FOLDER_A, status="skipped"),
                         _row("3", FOLDER_B, status="filed"), _row("4", FOLDER_B, status="manual")])
            prog = Progress(cfg.state_dir / "progress.json")
            prog.mark("conditions|cardiac|aortic stenosis", "collected", run_id="r1",
                      domain="conditions", category="Cardiac", item="Aortic Stenosis")
            prog.mark("conditions|respiratory|asthma", "collected", run_id="r2",
                      domain="conditions", category="Respiratory", item="Asthma")
            prog.mark("conditions|x|legacy", "collected")  # no folder fields → left alone
            prog.save()
            marked = bulk.mark_completed_topics(cfg)
            self.assertEqual(marked, ["conditions|cardiac|aortic stenosis"])
            prog = Progress(cfg.state_dir / "progress.json")
            self.assertEqual(prog.get("conditions|cardiac|aortic stenosis")["status"], "downloaded")
            self.assertEqual(prog.get("conditions|cardiac|aortic stenosis")["run_id"], "r1")
            self.assertEqual(prog.get("conditions|respiratory|asthma")["status"], "collected")
            self.assertEqual(prog.get("conditions|x|legacy")["status"], "collected")


if __name__ == "__main__":
    unittest.main()
