import unittest

from pipeline.preselect import (DEFAULTS, PreselectError, choose, infer_region, merged_config,
                                reference_year, score_entry)

P = merged_config({})


def rec(pmid, tier="A", journal="Br J Anaesth", year="2024", cites=100, title="T"):
    return {"pmid": pmid, "tier": tier, "journal": journal, "year": year, "cited_by_count": cites,
            "title": title, "first_author": "A B", "source": "pubmed"}


def cand(*recs, created="2026-09-23T00:00:00Z"):
    return {"run_id": "r", "created_at": created, "results": list(recs), "topic": {}}


class ScoreTests(unittest.TestCase):
    def test_band_boundaries(self):
        for age, pts in ((0, 20), (1, 20), (2, 16), (3, 16), (4, 12), (5, 12), (6, 8), (10, 8), (11, 4), (15, 4), (16, 0)):
            total, parts, _ = score_entry(P, rec("1", year=str(2026 - age), cites=0), {"class": "focused"}, 2026, 5)
            self.assertEqual(dict(parts)[f"{2026 - age} ({age} y)"], pts, age)
        for cites, pts in ((0, 0), (1, 3), (9, 3), (10, 6), (49, 6), (50, 10), (199, 10), (200, 13), (499, 13), (500, 15)):
            total, parts, _ = score_entry(P, rec("1", year="2026", cites=cites), {"class": "focused"}, 2026, 5)
            self.assertEqual(dict(parts)[f"{cites} cites"], pts, cites)

    def test_tier_journal_class_and_order_points(self):
        total, parts, _ = score_entry(P, rec("1", tier="A", journal="Anaesth Intensive Care", year="2026", cites=0),
                                      {"class": "overview"}, 2026, 0)
        self.assertEqual(total, 30 + 10 + 20 + 0 + 10 + 8)
        total, parts, _ = score_entry(P, rec("1", tier="B", year="2026", cites=0), {"class": "overview", "near": True}, 2026, 1)
        self.assertEqual(total, 15 + 20 + 10 - 8 + 4)
        total, parts, _ = score_entry(P, rec("1", tier="other", year="2026", cites=0), {"class": "guideline", "region": "anz"}, 2026, 2)
        self.assertEqual(total, 10 + 20 + 0 + 10)  # flatter guideline tier table + untagged scope (general) + region
        total, parts, _ = score_entry(P, rec("1", tier="other", year="2026", cites=0),
                                      {"class": "guideline", "region": "intl", "scope": "topic"}, 2026, 2)
        self.assertEqual(total, 10 + 20 + 20 + 6)

    def test_topic_specific_guideline_beats_general_high_impact_one(self):
        c = cand(rec("ishlt", tier="other", year="2022", cites=60, journal="J Heart Lung Transplant"),
                 rec("aha", tier="B", year="2024", cites=333, journal="Circulation"))
        entries = [{"pmid": "aha", "class": "guideline", "region": "us", "scope": "general"},
                   {"pmid": "ishlt", "class": "guideline", "region": "intl", "scope": "topic"}]
        picks, _ = choose(P, c, {"entries": entries})
        self.assertEqual([p["pmid"] for p in picks], ["ishlt"])

    def test_missing_year_and_cites_score_zero(self):
        total, parts, notes = score_entry(P, rec("1", year="", cites=None), {"class": "focused"}, 2026, 5)
        self.assertEqual(total, 30)
        self.assertIn("year unknown", notes)

    def test_reference_year_from_created_at_not_today(self):
        self.assertEqual(reference_year(cand(rec("1"), created="2030-01-01T00:00:00Z")), 2030)
        self.assertEqual(reference_year({"results": [rec("1", year="2019"), rec("2", year="2021")]}), 2021)


class RegionTests(unittest.TestCase):
    def test_inference_chain(self):
        self.assertEqual(infer_region({"region": "UK"}, rec("1"), P), ("uk", "explicit"))
        self.assertEqual(infer_region({"note": "ESC (EU) 2022"}, rec("1"), P), ("eu", "note code"))
        self.assertEqual(infer_region({"note": "ISHLT (international)"}, rec("1"), P)[0], "intl")
        self.assertEqual(infer_region({"issuing_body": "ANZCA/ANZAAG"}, rec("1"), P)[0], "anz")
        self.assertEqual(infer_region({"note": "AHA/ACC scientific statement"}, rec("1"), P)[0], "us")
        # "American Association for Thoracic Surgery" is US via 'american', never via a bare 'asa'
        self.assertEqual(infer_region({"note": "American Association for Thoracic Surgery"}, rec("1"), P)[0], "us")
        self.assertEqual(infer_region({"note": "consensus"}, rec("1", journal="Can J Anaesth"), P), ("ca", "journal prefix 'can j'"))
        self.assertEqual(infer_region({"note": "consensus"}, rec("1", journal="J Heart Lung Transplant"), P), ("other", "unknown"))


class ChooseTests(unittest.TestCase):
    def test_slot_filling_three_overviews_one_guideline_no_filler(self):
        c = cand(*[rec(str(i), year="2024", cites=10 * i) for i in range(1, 9)])
        entries = ([{"pmid": str(i), "class": "overview"} for i in (1, 2, 3, 4, 5)]
                   + [{"pmid": "6", "class": "guideline", "region": "eu"}, {"pmid": "7", "class": "guideline", "region": "anz"}]
                   + [{"pmid": "8", "class": "focused", "group": "g"}])
        picks, warnings = choose(P, c, {"entries": entries})
        slots = {p["pmid"]: p["slot"] for p in picks}
        self.assertEqual(len(picks), 4)
        self.assertEqual(sum(1 for s in slots.values() if s == "overview"), 3)
        self.assertEqual(slots["7"], "guideline")          # ANZ beats EU despite fewer cites
        self.assertNotIn("8", slots)                        # focused papers are never filler
        self.assertEqual(warnings, [])
        self.assertEqual([p["star"] for p in picks], [1, 2, 3, 4])

    def test_shortfall_means_fewer_picks_and_warns(self):
        c = cand(*[rec(str(i)) for i in range(1, 7)])
        entries = [{"pmid": "1", "class": "overview"}] + [{"pmid": str(i), "class": "focused", "group": "g"} for i in range(2, 7)]
        picks, warnings = choose(P, c, {"entries": entries})
        self.assertEqual([p["pmid"] for p in picks], ["1"])
        self.assertTrue(any("only 1 overview" in w for w in warnings))
        self.assertTrue(any("no guideline" in w for w in warnings))

    def test_free_slots_only_when_configured(self):
        c = cand(rec("1"), rec("2", cites=5))
        entries = [{"pmid": "1", "class": "focused", "group": "g"}, {"pmid": "2", "class": "focused", "group": "g"}]
        picks, _ = choose(merged_config({"free_slots": 1}), c, {"entries": entries})
        self.assertEqual([(p["pmid"], p["slot"]) for p in picks], [("1", "free (focused)")])

    def test_tier_c_and_unranked_never_picked(self):
        c = cand(rec("1"), {"source": "anzca", "tier": "C", "pmid": "", "catalogue_id": "x", "title": "PG"})
        picks, _ = choose(P, c, {"entries": [{"pmid": "1", "class": "overview"}, {"cid": "x", "class": "anzca"}]})
        self.assertEqual([p["pmid"] for p in picks], ["1"])

    def test_tiebreak_tier_year_cites_order(self):
        # equal totals engineered: A/2020/0 cites (30+8+0) vs B/2024/500 (15+16+15)... use explicit equal cases
        c = cand(rec("1", tier="A", year="2022", cites=0), rec("2", tier="A", year="2022", cites=0),
                 rec("3", tier="A", year="2023", cites=0))
        entries = [{"pmid": "2", "class": "focused", "group": "g"}, {"pmid": "1", "class": "focused", "group": "g"},
                   {"pmid": "3", "class": "focused", "group": "g"}]
        picks, _ = choose(merged_config({"free_slots": 2, "overview_slots": 0, "guideline_slots": 0, "order_points": [0, 0]}), c, {"entries": entries})
        self.assertEqual([p["pmid"] for p in picks], ["3", "2"])  # newer first, then ranking order

    def test_pin_and_exclude(self):
        c = cand(rec("1", cites=900), rec("2", cites=0, year="2010"), rec("3", cites=500))
        entries = [{"pmid": "1", "class": "overview", "exclude": "wrong population"},
                   {"pmid": "2", "class": "focused", "group": "g", "pin": "the classic ANZ series"},
                   {"pmid": "3", "class": "overview"}]
        picks, warnings = choose(P, c, {"entries": entries})
        self.assertEqual(sorted((p["pmid"], p["slot"]) for p in picks), [("2", "extra (pinned)"), ("3", "overview")])
        self.assertTrue(any("excluded" in w for w in warnings))
        self.assertTrue(any("pinned" in n for n in [n for p in picks for n in p["notes"]]))
        with self.assertRaises(PreselectError):
            choose(P, c, {"entries": [{"pmid": "1", "class": "focused", "group": "g", "pin": "a", "exclude": "b"}]})
        with self.assertRaises(PreselectError):
            choose(P, cand({"source": "anzca", "pmid": "", "catalogue_id": "x"}), {"entries": [{"cid": "x", "class": "anzca", "pin": "z"}]})

    def test_twin_pools_citations(self):
        c = cand(rec("1", tier="B", cites=50), rec("2", tier="B", cites=600))
        picks, _ = choose(P, c, {"entries": [{"pmid": "1", "class": "guideline", "region": "us", "twin_pmid": "2"}]})
        self.assertIn(("600 cites", 15), picks[0]["breakdown"])
        with self.assertRaises(PreselectError):
            choose(P, c, {"entries": [{"pmid": "1", "class": "guideline", "twin_pmid": "2"},
                                      {"pmid": "2", "class": "guideline"}]})


if __name__ == "__main__":
    unittest.main()
