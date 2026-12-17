import json
import unittest

from pipeline.review import render, RankingError, parse_review_text, render_from_files, set_front_matter, SEL_RE
from pipeline.selections import collect
from pipeline import ledger as L
from pipeline.state import read_jsonl, load_json
from tests.helpers import TempWorkspace


def _rec(pmid, journal="Br J Anaesth", tier="A", year="2021", oa=True, strands=("tierA",), title=None, cites=12):
    return {"pmid": pmid, "title": title or f"Article {pmid} | with pipe", "journal": journal, "year": year,
            "first_author": "Smith J", "doi": f"10.1/{pmid}", "pmcid": "", "publication_types": ["Review"],
            "abstract": "Long abstract.", "abstract_snippet": "Long abstract.",
            "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/", "doi_url": f"https://doi.org/10.1/{pmid}",
            "tier": tier, "strands": list(strands), "source": "pubmed",
            "oa": {"is_oa": oa, "pdf_url": ""}, "publisher": {"name": "Elsevier"}, "cited_by_count": cites}


def _candidates():
    return {
        "schema": 2, "run_id": "r1", "created_at": "2026-09-23T00:00:00Z",
        "topic": {"domain": "conditions", "category": "Cardiac", "item": "Aortic Stenosis", "aliases": ["AS"],
                  "search_term": "aortic stenosis", "noun": "condition",
                  "folder": "Medical Research/Medical Conditions/Cardiac/Aortic Stenosis",
                  "term_substitutions": [], "society_guidance": []},
        "mesh": [{"heading": "Aortic Valve Stenosis", "uid": "68001024", "entry_terms": []}],
        "queries": [{"strand": "tierA", "term": "x AND y", "hits": 3, "total_hits": 9, "started_at": "t", "journals": ["Br J Anaesth"]}],
        "seed_pmids": [],
        "results": [_rec("1"), _rec("2"), _rec("3", journal="Eur Heart J", tier="B", strands=("guideline",)),
                    _rec("4", oa=False), _rec("5"), _rec("6"),
                    {"source": "anzca", "tier": "C", "strands": ["tierC"], "pmid": "", "catalogue_id": "pg07",
                     "doc_code": "PG07", "title": "PG07 Pre-anaesthesia consultation 2024", "year": "2024",
                     "path": "ANZCA Standards of Practice/PG07.pdf", "extracted": "extracted/ANZCA Standards of Practice/PG07.md",
                     "url": "", "collection": "Professional Documents", "status": "current", "score": 9.1,
                     "matched_terms": ["aortic stenosis"], "hits": [{"page": 3, "hits": 2, "snippet": "…"}],
                     "background_paper_id": "", "journal": "ANZCA", "first_author": "ANZCA", "doi": "",
                     "abstract": "", "abstract_snippet": ""}],
        "excluded": [{"pmid": "99", "title": "Retracted thing", "journal": "X", "year": "2019", "reason": "retracted", "strands": ["tierA"]}],
    }


def _ranking():
    return {"run_id": "r1", "tier_a_note": "", "journals_nominated": [{"nlm": "J Cardiothorac Vasc Anesth", "why": "cardiac anaesthesia"}],
            "notes": {"mesh_check": "ok"},
            "entries": [
                {"pmid": "1", "class": "overview", "note": "best overview"},
                {"pmid": "2", "class": "overview", "note": "second"},
                {"pmid": "3", "class": "guideline", "note": "ESC (EU) 2022", "issuing_body": "ESC"},
                {"pmid": "4", "class": "focused", "group": "Haemodynamics", "note": "narrow"},
                {"pmid": "5", "class": "focused", "note": "no group given"},
                {"cid": "pg07", "class": "anzca", "note": "pre-op"},
            ]}


class ReviewRenderTests(unittest.TestCase):
    def test_render_scores_picks_and_parse_round_trip(self):
        with TempWorkspace() as ws:
            text, log_rows = render(ws.config, _candidates(), _ranking())
            parsed = parse_review_text(text)
            self.assertEqual(parsed["meta"]["run_id"], "r1")
            # 2 overviews (only two ranked) + 1 guideline; focused papers are never filler
            self.assertEqual(sorted(parsed["checked_pmids"]), ["1", "2", "3"])
            self.assertEqual(sorted(parsed["preselected"]), ["1", "2", "3"])
            self.assertEqual(len([t for t in parsed["ticks"] if t["kind"] == "pmid"]), 6)  # 5 ranked + 1 unranked
            self.assertEqual(len([t for t in parsed["ticks"] if t["kind"] == "cid"]), 1)
            self.assertIn("## Why these picks", text)
            self.assertEqual(text.count("- ⭐"), 3)
            self.assertIn("region eu", text)
            self.assertIn("scope not tagged", text)
            self.assertTrue(any("only 2 overview" in l for l in text.splitlines()))
            self.assertIn("| 3 | 3 | [PubMed](https://pubmed.ncbi.nlm.nih.gov/3/) | Article 3 \\| with pipe | B | guideline |", text)
            self.assertIn("Excluded as retracted (1)", text)
            self.assertIn("#### Other", text)
            self.assertEqual(len(log_rows), 7)
            self.assertEqual(log_rows[6]["tier"], "C")
            self.assertEqual(sum(1 for r in log_rows if r["preselected"] == "yes"), 3)
            # starred tick lines still match the parser
            starred = [l for l in text.splitlines() if "⭐" in l and "<!-- sel" in l]
            self.assertEqual(len(starred), 3)
            self.assertTrue(all(SEL_RE.match(l) for l in starred))

    def test_legacy_preselect_flags_are_ignored_with_warning(self):
        with TempWorkspace() as ws:
            rk = _ranking()
            for e in rk["entries"]:
                e["preselect"] = False
            rk["entries"][4]["preselect"] = True
            text, _ = render(ws.config, _candidates(), rk)
            self.assertIn("legacy 'preselect'", text)
            self.assertEqual(len(parse_review_text(text)["checked_pmids"]), 3)

    def test_unknown_retracted_and_bad_flags_fail(self):
        with TempWorkspace() as ws:
            bad = _ranking()
            bad["entries"].append({"pmid": "99", "class": "overview"})
            with self.assertRaises(RankingError) as cm:
                render(ws.config, _candidates(), bad)
            self.assertIn("retracted", str(cm.exception))
            bad = _ranking()
            bad["entries"].append({"pmid": "12345", "class": "overview"})
            with self.assertRaises(RankingError):
                render(ws.config, _candidates(), bad)
            bad = _ranking()
            bad["entries"][0]["pin"] = ""
            with self.assertRaises(RankingError):
                render(ws.config, _candidates(), bad)
            bad = _ranking()
            bad["entries"][2]["region"] = "mars"
            with self.assertRaises(RankingError):
                render(ws.config, _candidates(), bad)

    def test_pin_and_exclude_change_the_picks(self):
        with TempWorkspace() as ws:
            rk = _ranking()
            rk["entries"][0]["exclude"] = "superseded by a 2024 update"
            rk["entries"].append({"pmid": "6", "class": "focused", "group": "Other", "pin": "the ANZ landmark series"})
            text, _ = render(ws.config, _candidates(), rk)
            checked = parse_review_text(text)["checked_pmids"]
            self.assertNotIn("1", checked)
            self.assertIn("6", checked)                      # a pinned focused paper is an extra pick
            self.assertIn("extra (pinned)", text)
            self.assertIn("pinned by the agent: the ANZ landmark series", text)
            self.assertIn("1 excluded by the agent: superseded by a 2024 update", text)

    def test_focused_adjuncts_capped_per_theme(self):
        """At most `focused_per_group` focused entries per theme, by score; pinned ones stay;
        the rest survive under 'Other retrieved articles' with the theme in the note."""
        with TempWorkspace() as ws:
            cand = _candidates()
            cand["results"] += [
                _rec("10", tier="A", year="2025", cites=50),
                _rec("11", tier="B", year="2024", cites=5),
                _rec("12", journal="Some J", tier="other", year="2015", cites=0),
                _rec("13", tier="A", year="2023", cites=20),
                _rec("14", journal="Some J", tier="other", year="2012", cites=1),
            ]
            rk = _ranking()
            rk["entries"] = [e for e in rk["entries"] if e.get("class") != "focused"] + [
                {"pmid": "12", "class": "focused", "group": "Haemodynamics", "note": "weak but pinned", "pin": "the only ANZ series"},
                {"pmid": "11", "class": "focused", "group": "Haemodynamics", "note": "b"},
                {"pmid": "10", "class": "focused", "group": "Haemodynamics", "note": "a"},
                {"pmid": "14", "class": "focused", "group": "Haemodynamics", "note": "old"},
                {"pmid": "13", "class": "focused", "group": "Haemodynamics", "note": "c"},
                {"pmid": "4", "class": "focused", "group": "Other theme", "note": "alone"},
            ]
            text, _ = render(ws.config, cand, rk)
            lines = text.splitlines()
            start = lines.index("#### Haemodynamics")
            end = lines.index("#### Other theme")
            block = [l for l in lines[start:end] if "<!-- sel" in l]
            self.assertEqual(len(block), 3)
            ids = [SEL_RE.match(l).group(3) for l in block]
            self.assertEqual(ids, ["12", "10", "13"])                     # agent order kept; 12 pinned, 10/13 Tier A
            other = lines.index(next(l for l in lines if l.startswith("<details><summary>Other retrieved articles")))
            tail = "\n".join(lines[other:])
            self.assertIn("beyond the 3-per-theme focused cap", lines[other])
            self.assertIn("*Haemodynamics: b* <!-- sel pmid=11 -->", tail)
            self.assertIn("*Haemodynamics: old* <!-- sel pmid=14 -->", tail)
            self.assertIn("(4)", lines[other])                             # trimmed 11, 14 + unranked 5, 6
            self.assertIn("capped at 3 per theme", text)
            parsed = parse_review_text(text)
            self.assertEqual(len([t for t in parsed["ticks"] if t["kind"] == "pmid"]), 6 + 5)
            # cap off → everything stays in its theme
            ws.config.preselect["focused_per_group"] = 0
            text2, _ = render(ws.config, cand, rk)
            self.assertNotIn("beyond the", text2)

    def test_render_from_files_writes_review_and_search_log_once(self):
        with TempWorkspace() as ws:
            run_dir = ws.config.run_dir("conditions", "Cardiac", "Aortic Stenosis")
            run_dir.mkdir(parents=True)
            (run_dir / "candidates.json").write_text(json.dumps(_candidates()))
            (run_dir / "ranking.json").write_text(json.dumps(_ranking()))
            rc = render_from_files(ws.config, run_dir / "candidates.json", run_dir / "ranking.json")
            self.assertEqual(rc, 0)
            self.assertTrue(ws.config.review_path("conditions", "Cardiac", "Aortic Stenosis").exists())
            log = (ws.config.state_dir / "search_log.csv").read_text()
            self.assertEqual(log.count("\nr1,"), 7)
            render_from_files(ws.config, run_dir / "candidates.json", run_dir / "ranking.json")
            self.assertEqual((ws.config.state_dir / "search_log.csv").read_text().count("\nr1,"), 7)


class CollectTests(unittest.TestCase):
    def test_collect_reads_ticks_into_ledger_and_marks_overrides(self):
        with TempWorkspace() as ws:
            run_dir = ws.config.run_dir("conditions", "Cardiac", "Aortic Stenosis")
            run_dir.mkdir(parents=True)
            (run_dir / "candidates.json").write_text(json.dumps(_candidates()))
            (run_dir / "ranking.json").write_text(json.dumps(_ranking()))
            render_from_files(ws.config, run_dir / "candidates.json", run_dir / "ranking.json")
            review = ws.config.review_path("conditions", "Cardiac", "Aortic Stenosis")
            # user unticks 2, ticks 6 (unranked) and the ANZCA doc
            text = review.read_text()
            text = text.replace("- [x] **2021 — Smith J — Br J Anaesth** — Article 2", "- [ ] **2021 — Smith J — Br J Anaesth** — Article 2")
            text = text.replace("- [ ] **2021 — Smith J — Br J Anaesth** — Article 6", "- [x] **2021 — Smith J — Br J Anaesth** — Article 6")
            text = text.replace("- [ ] **PG07", "- [x] **PG07")
            review.write_text(text)
            collect(ws.config)
            rows = L.load(ws.config)
            by = {r["pmid"]: r for r in rows}
            self.assertEqual(sorted(by), ["1", "3", "6"])
            self.assertEqual(by["1"]["selected_by"], "agent")
            self.assertEqual(by["3"]["selected_by"], "agent")
            self.assertEqual(by["6"]["selected_by"], "user")
            self.assertEqual(by["3"]["target"]["folder"], "Medical Research/Medical Conditions/Cardiac/Aortic Stenosis")
            self.assertTrue(by["3"]["target"]["filename"].startswith("2021_Smith_EurHeartJ_Article-3"))
            self.assertEqual(by["1"]["status"], "pending")
            links = read_jsonl(ws.config.state_dir / "anzca_links.jsonl")
            self.assertEqual(links[0]["cid"], "pg07")
            self.assertIn("status: collected", review.read_text())
            prog = load_json(ws.config.state_dir / "progress.json")
            self.assertEqual(prog["topics"]["conditions|cardiac|aortic stenosis"]["status"], "collected")
            # untick 1 later → skipped; re-collect is idempotent otherwise
            text = review.read_text().replace("- [x] **2021 — Smith J — Br J Anaesth** — Article 1", "- [ ] **2021 — Smith J — Br J Anaesth** — Article 1")
            review.write_text(text)
            collect(ws.config)
            by = {r["pmid"]: r for r in L.load(ws.config)}
            self.assertEqual(by["1"]["status"], "skipped")
            self.assertEqual(by["6"]["status"], "pending")
            self.assertTrue((ws.config.state_dir / "selections.csv").exists())

    def test_set_front_matter(self):
        t = "---\na: 1\nstatus: open\n---\nbody"
        self.assertEqual(set_front_matter(t, status="collected", x="y"), "---\na: 1\nstatus: collected\nx: y\n---\nbody")

    def test_collect_marks_reviewed_without_ticks(self):
        """The dashboard's 'Done reviewing' writes `reviewed:` into the front matter; with
        nothing ticked the topic becomes `reviewed`, not `collected`, and a later tick
        still moves it on to `collected`."""
        with TempWorkspace() as ws:
            run_dir = ws.config.run_dir("conditions", "Cardiac", "Aortic Stenosis")
            run_dir.mkdir(parents=True)
            (run_dir / "candidates.json").write_text(json.dumps(_candidates()))
            (run_dir / "ranking.json").write_text(json.dumps(_ranking()))
            render_from_files(ws.config, run_dir / "candidates.json", run_dir / "ranking.json")
            review = ws.config.review_path("conditions", "Cardiac", "Aortic Stenosis")
            text = review.read_text()
            self.assertIn("\nreviewed: \n", text)                       # render always emits the key
            text = text.replace("- [x] ", "- [ ] ")                     # user unticks everything
            text = set_front_matter(text, reviewed="2026-09-23T10:00:00Z")
            review.write_text(text)
            collect(ws.config)
            prog = load_json(ws.config.state_dir / "progress.json")
            entry = prog["topics"]["conditions|cardiac|aortic stenosis"]
            self.assertEqual(entry["status"], "reviewed")
            self.assertEqual(entry["reviewed_at"], "2026-09-23T10:00:00Z")
            self.assertEqual(L.load(ws.config), [])
            self.assertIn("status: open", review.read_text())
            # a tick afterwards → collected as usual
            text = review.read_text().replace("- [ ] **2021 — Smith J — Br J Anaesth** — Article 6", "- [x] **2021 — Smith J — Br J Anaesth** — Article 6")
            review.write_text(text)
            collect(ws.config)
            prog = load_json(ws.config.state_dir / "progress.json")
            self.assertEqual(prog["topics"]["conditions|cardiac|aortic stenosis"]["status"], "collected")
            self.assertIn("status: collected", review.read_text())
            self.assertIn("reviewed: 2026-09-23T10:00:00Z", review.read_text())


if __name__ == "__main__":
    unittest.main()


class RerenderTests(unittest.TestCase):
    def test_rerender_keeps_user_ticks_and_front_matter(self):
        """`review render` over an existing review must not undo the user: ticks and the
        status / collected / reviewed fields carry over; ids new to the review get the
        render default."""
        with TempWorkspace() as ws:
            run_dir = ws.config.run_dir("conditions", "Cardiac", "Aortic Stenosis")
            run_dir.mkdir(parents=True)
            (run_dir / "candidates.json").write_text(json.dumps(_candidates()))
            (run_dir / "ranking.json").write_text(json.dumps(_ranking()))
            render_from_files(ws.config, run_dir / "candidates.json", run_dir / "ranking.json")
            review = ws.config.review_path("conditions", "Cardiac", "Aortic Stenosis")
            text = review.read_text()
            text = text.replace("- [x] **2021 — Smith J — Br J Anaesth** — Article 2", "- [ ] **2021 — Smith J — Br J Anaesth** — Article 2")
            text = text.replace("- [ ] **2021 — Smith J — Br J Anaesth** — Article 6", "- [x] **2021 — Smith J — Br J Anaesth** — Article 6")
            text = text.replace("- [ ] **PG07", "- [x] **PG07")
            text = set_front_matter(text, status="collected", collected="2026-09-24T01:00:00Z", reviewed="2026-09-24T00:30:00Z")
            review.write_text(text)
            # a new Tier C record + ranking entry arrive (e.g. after `review refresh-tierc`)
            cands = _candidates()
            cands["results"].append({"source": "anzca", "tier": "C", "strands": ["tierC"], "pmid": "", "catalogue_id": "aoa-mh",
                                     "doc_code": "", "title": "Malignant hyperthermia 2020 - 2021 - Association of Anaesthetists",
                                     "year": "2021", "path": "Association of Anaesthetists/Guidelines/x.pdf", "extracted": "extracted/x.md",
                                     "url": "", "collection": "Guidelines", "issuer": "Association of Anaesthetists", "cite_as": "AoA",
                                     "status": "current", "score": 5.0, "matched_terms": [], "hits": [{"page": 2, "hits": 1, "snippet": "s"}],
                                     "background_paper_id": "", "journal": "Association of Anaesthetists",
                                     "first_author": "Association of Anaesthetists", "doi": "", "abstract": "", "abstract_snippet": ""})
            rk = _ranking()
            rk["entries"].append({"cid": "aoa-mh", "class": "anzca", "note": "new"})
            (run_dir / "candidates.json").write_text(json.dumps(cands))
            (run_dir / "ranking.json").write_text(json.dumps(rk))
            render_from_files(ws.config, run_dir / "candidates.json", run_dir / "ranking.json")
            parsed = parse_review_text(review.read_text())
            self.assertEqual(sorted(parsed["checked_pmids"]), ["1", "3", "6"])       # 2 stays unticked, 6 stays ticked
            self.assertEqual(parsed["checked_cids"], ["pg07"])                       # new cid unticked by default
            self.assertIn("— Association of Anaesthetists — p.2", review.read_text())
            self.assertEqual((parsed["meta"]["status"], parsed["meta"]["collected"], parsed["meta"]["reviewed"]),
                             ("collected", "2026-09-24T01:00:00Z", "2026-09-24T00:30:00Z"))

    def test_refresh_tierc_merges_new_documents_into_candidates(self):
        from pipeline.review import refresh_tierc
        from tests.test_tierc import _seed
        with TempWorkspace() as ws:
            _seed(ws)   # ANZCA PG07 + AoA malignant hyperthermia guideline + QRH, all mentioning MH
            run_dir = ws.config.run_dir("complications", "Drug & Allergy", "Malignant Hyperthermia")
            run_dir.mkdir(parents=True)
            cands = _candidates()
            cands["topic"].update({"domain": "complications", "category": "Drug & Allergy", "item": "Malignant Hyperthermia",
                                   "aliases": [], "search_term": "malignant hyperthermia"})
            cands["mesh"] = [{"heading": "Malignant Hyperthermia", "uid": "x", "entry_terms": ["Malignant Hyperpyrexia"]}]
            # the run already knows PG07 (older search: no issuer field)
            cands["results"] = [r for r in cands["results"] if r.get("pmid")] + [
                {"source": "anzca", "tier": "C", "strands": ["tierC"], "pmid": "", "catalogue_id": "pg07-a-pre-anaesthesia-consultation-2024",
                 "doc_code": "PG07(A)", "title": "PG07(A) Pre-anaesthesia consultation 2024", "year": "2024", "path": "p", "extracted": "e",
                 "url": "", "collection": "Professional Documents", "status": "current", "score": 1.0, "matched_terms": [], "hits": [],
                 "background_paper_id": "", "journal": "ANZCA", "first_author": "ANZCA", "doi": "", "abstract": "", "abstract_snippet": ""}]
            (run_dir / "candidates.json").write_text(json.dumps(cands))
            new, updated = refresh_tierc(ws.config, run_dir / "candidates.json", dry_run=True)
            self.assertEqual(sorted(r["catalogue_id"] for r in new),
                             ["malignant-hyperthermia-2020-2021-association-of-anaesthetists",
                              "quick-reference-handbook-2023-association-of-anaesthetists"])
            self.assertEqual(json.loads((run_dir / "candidates.json").read_text())["results"][-1]["catalogue_id"],
                             "pg07-a-pre-anaesthesia-consultation-2024")           # dry run wrote nothing
            new, updated = refresh_tierc(ws.config, run_dir / "candidates.json")
            saved = json.loads((run_dir / "candidates.json").read_text())
            tc = [r for r in saved["results"] if r.get("source") == "anzca"]
            self.assertEqual(len(tc), 3)
            self.assertEqual(tc[0]["issuer"], "ANZCA")                               # back-filled on the old record
            self.assertEqual(updated, 1)
            self.assertEqual({r["issuer"] for r in tc[1:]}, {"Association of Anaesthetists"})
            self.assertEqual(len([r for r in saved["results"] if r.get("pmid")]), 6)  # PubMed untouched
            self.assertTrue(saved.get("tierc_refreshed_at"))
            again, upd2 = refresh_tierc(ws.config, run_dir / "candidates.json")
            self.assertEqual((again, upd2), ([], 0))                                 # idempotent
