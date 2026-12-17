"""The PubMed query builders must stay byte-stable.

The strings below were captured from the v1 script (scripts/pubmed_perioperative_search.py,
retired) and verified identical to the ported builders before v1 was deleted. Paths A/B/C
were live-tuned against real misses (2022 ESC non-cardiac-surgery guideline, DAS 2015,
ASA 2022); a change here is a recall regression unless proven otherwise."""

import unittest

from pipeline import pubmed
from pipeline.tiers import TierIndex
from pipeline.config import load_config

_J = ('("Anaesthesia"[Journal] OR "Br J Anaesth"[Journal] OR "BJA Educ"[Journal] OR "Anesthesiology"[Journal] OR '
      '"Anesth Analg"[Journal] OR "Anaesth Intensive Care"[Journal] OR "Can J Anaesth"[Journal] OR '
      '"Eur J Anaesthesiol"[Journal] OR "J Clin Anesth"[Journal] OR "Reg Anesth Pain Med"[Journal] OR '
      '"Anaesth Crit Care Pain Med"[Journal] OR "Int J Obstet Anesth"[Journal] OR "Minerva Anestesiol"[Journal] OR '
      '"Best Pract Res Clin Anaesthesiol"[Journal])')
_P = ('("perioperative"[Title/Abstract] OR "anaesthesia"[Title/Abstract] OR "anesthesia"[Title/Abstract] OR '
      '"anaesthetic"[Title/Abstract] OR "anesthetic"[Title/Abstract] OR "intraoperative"[Title/Abstract] OR '
      '"perioperative management"[All Fields])')
_PERIOP_STRICT = ('("Perioperative Care"[MeSH Terms] OR "perioperative"[Title/Abstract] OR "peri-operative"[Title/Abstract] OR '
                  '"noncardiac surgery"[Title/Abstract] OR "non-cardiac surgery"[Title/Abstract])')
_PUBTYPES = ('("Practice Guideline"[Publication Type] OR "Guideline"[Publication Type] OR '
             '"Consensus Development Conference"[Publication Type])')
_TITLE = '("guideline"[Title] OR "guidelines"[Title] OR "consensus"[Title] OR "recommendations"[Title])'
_PERIOP_TITLE = '("noncardiac surgery"[Title] OR "non-cardiac surgery"[Title] OR "perioperative"[Title] OR "peri-operative"[Title])'
_CRISIS = ('("anaesthesia"[Title/Abstract] OR "anesthesia"[Title/Abstract] OR "anaesthetic"[Title/Abstract] OR '
           '"anesthetic"[Title/Abstract] OR "anaesthesiology"[Title/Abstract] OR "anesthesiology"[Title/Abstract] OR '
           '"perioperative"[Title/Abstract] OR "peri-operative"[Title/Abstract] OR "intraoperative"[Title/Abstract] OR '
           '"resuscitation"[Title/Abstract] OR "crisis"[Title/Abstract])')

SNAPSHOT = {
    "core_phaeo": '("Pheochromocytoma"[MeSH Terms] OR (phaeochromocytoma)) AND ' + _P + ' AND ' + _J + ' AND ("last 10 years"[PDat])',
    "core_ihd": ('("Myocardial Ischemia"[MeSH Terms] OR "Coronary Artery Disease"[MeSH Terms] OR (ischaemic heart disease)) AND '
                 + _P + ' AND ' + _J + ' AND ("last 10 years"[PDat])'),
    "core_mh_noperiop": '(malignant hyperthermia) AND ' + _J + ' AND ("last 10 years"[PDat])',
    "guide_ihd": ('((((("Myocardial Ischemia"[MeSH Terms]) AND ' + _PERIOP_STRICT + ' AND ' + _PUBTYPES + ')) OR '
                  '((' + _PERIOP_TITLE + ' AND ' + _TITLE + ' AND ("Myocardial Ischemia"[MeSH Terms] OR "cardiovascular"[Title])))) '
                  'AND ("last 25 years"[PDat])').replace('(((((', '(((('),
    "guide_airway_crisis": (
        '(((("Tracheobronchomalacia"[MeSH Terms]) AND ' + _PERIOP_STRICT + ' AND ' + _PUBTYPES + ')) OR '
        '((' + _PERIOP_TITLE + ' AND ' + _TITLE + ' AND ("Tracheobronchomalacia"[MeSH Terms] OR "respiratory"[Title]))) OR '
        '(((' + _PUBTYPES + ' OR ("guideline"[Title] OR "guidelines"[Title] OR "consensus"[Title] OR "recommendations"[Title] OR '
        '"practice advisory"[Title] OR "practice parameter"[Title])) AND ("difficult intubation"[Title/Abstract] OR '
        '"difficult airway"[Title/Abstract]) AND ' + _CRISIS + '))) AND ("last 25 years"[PDat])'),
}


class QuerySnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tier_a = TierIndex(load_config().journals).journals("A")

    def test_tier_a_is_the_fourteen_journal_core(self):
        self.assertEqual(len(self.tier_a), 14)
        self.assertEqual(self.tier_a[0], "Anaesthesia")
        self.assertEqual(self.tier_a[-1], "Best Pract Res Clin Anaesthesiol")

    def test_core_terms(self):
        self.assertEqual(pubmed.build_term("phaeochromocytoma", self.tier_a, 10, ["Pheochromocytoma"], True), SNAPSHOT["core_phaeo"])
        self.assertEqual(pubmed.build_term("ischaemic heart disease", self.tier_a, 10,
                                           ["Myocardial Ischemia", "Coronary Artery Disease"], True), SNAPSHOT["core_ihd"])
        self.assertEqual(pubmed.build_term("malignant hyperthermia", self.tier_a, 10, None, False), SNAPSHOT["core_mh_noperiop"])

    def test_guideline_terms(self):
        self.assertEqual(pubmed.build_guideline_term("ischaemic heart disease", ["Myocardial Ischemia"],
                                                     ["Cardiovascular Diseases"], 25), SNAPSHOT["guide_ihd"])
        self.assertEqual(pubmed.build_guideline_term("difficult airway", ["Tracheobronchomalacia"], ["Respiratory Tract Diseases"],
                                                     25, crisis_anchors=["difficult intubation", "difficult airway"]),
                         SNAPSHOT["guide_airway_crisis"])

    def test_path_c_only_with_crisis_anchors(self):
        plain = pubmed.build_guideline_term("LAST", None, [], 25)
        crisis = pubmed.build_guideline_term("LAST", None, [], 25, crisis_anchors=[])
        self.assertNotIn("practice advisory", plain)
        self.assertIn("practice advisory", crisis)
        self.assertTrue(crisis.startswith("(((((LAST)) AND"))


class EfetchParseTests(unittest.TestCase):
    def test_parse_pmcid_doi_collective_author_and_retraction(self):
        xml = b"""<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123</PMID>
        <Article><Journal><ISOAbbreviation>Br J Anaesth</ISOAbbreviation><JournalIssue><PubDate><Year>2020</Year></PubDate></JournalIssue></Journal>
        <ArticleTitle>A title</ArticleTitle><Abstract><AbstractText Label="BACKGROUND">B.</AbstractText><AbstractText>C.</AbstractText></Abstract>
        <AuthorList><Author><CollectiveName>Writing Committee</CollectiveName></Author><Author><LastName>Smith</LastName><Initials>J</Initials></Author></AuthorList>
        <PublicationTypeList><PublicationType>Journal Article</PublicationType><PublicationType>Retracted Publication</PublicationType></PublicationTypeList>
        </Article><CommentsCorrectionsList><CommentsCorrections RefType="RetractionIn"><RefSource>x</RefSource></CommentsCorrections></CommentsCorrectionsList>
        </MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="doi">10.1/abc</ArticleId><ArticleId IdType="pmc">PMC999</ArticleId></ArticleIdList></PubmedData>
        </PubmedArticle></PubmedArticleSet>"""
        recs = pubmed.parse_efetch_xml(xml)
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual((r["pmid"], r["doi"], r["pmcid"], r["year"], r["first_author"]), ("123", "10.1/abc", "PMC999", "2020", "Writing Committee"))
        self.assertTrue(r["retracted"])
        self.assertEqual(r["abstract"], "BACKGROUND: B. C.")


if __name__ == "__main__":
    unittest.main()
