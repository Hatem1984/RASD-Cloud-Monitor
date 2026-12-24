"""Strict production newsroom publisher profile contract; no Gmail or network."""
import json
import unittest
from pathlib import Path

from capture_public import APPROVED_PUBLISHERS, allowed_url
from monitor import APPROVED_FEED_URLS


ROOT = Path(__file__).resolve().parents[1]


class ActiveNewsroomProfile(unittest.TestCase):
    def test_three_original_publisher_rss_feeds_are_existing_reviewed_profiles(self):
        a = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
        s = json.loads((ROOT / "sources_shorouk.json").read_text(encoding="utf-8"))
        active = json.loads((ROOT / "sources_newsroom_active.json").read_text(encoding="utf-8"))
        # Keep existing owner-approved terms untouched; expanded phrases
        # are production terms but NEW publisher candidates remain QA-only.
        self.assertEqual(active["keywords"][:len(a["keywords"])], a["keywords"])
        self.assertEqual(active["keywords"][:len(s["keywords"])], s["keywords"])
        self.assertEqual(len(active["keywords"]), 44)
        self.assertEqual(len(set(active["keywords"])), 44)
        self.assertEqual(active["feeds"][:2], a["feeds"])
        self.assertEqual(active["feeds"][2:3], s["feeds"])
        self.assertEqual(active["feeds"][3]["id"], "alborsa")
        self.assertEqual([x["id"] for x in active["feeds"]],
                         ['hapi', 'almasryalyoum', 'shorouk', 'alborsa', 'masrawy', 'almessa', 'elbalad', 'vetogate', 'dailynewsegypt', 'egyptindependent', 'egyptianstreets', 'skynewsarabia', 'inp_official', 'alnaharegypt', 'aawsat', 'cnnarabic', 'bbcarabic', 'aljazeera_ar', 'khaleejtimes_business', 'bbcworld', 'un_news', 'cnbc_top', 'techcrunch', 'amwalalghad', 'mit_tr', 'verge_ai', 'gnews_planning_minister', 'gnews_planning_ministry', 'gnews_planning_institute', 'gnews_planning_minister_f', 'elghad', 'fintechgate'])
        self.assertEqual(active["recent_hours"], a["recent_hours"])
        self.assertEqual(active["max_feed_bytes"], a["max_feed_bytes"])
        self.assertEqual(len(active["feeds"]), 32)
        self.assertEqual(active["feeds"][4]["id"], "masrawy")
        for item in active["feeds"]:
            self.assertIn(item["url"], APPROVED_FEED_URLS)
            self.assertTrue(item["url"].startswith("https://"))
            self.assertTrue(all(
                domain in {"hapijournal.com", "www.hapijournal.com",
                           "almasryalyoum.com", "www.almasryalyoum.com",
                           "www.shorouknews.com", "www.alborsaanews.com",
                           "alborsaanews.com", "masrawy.com",
                           "www.masrawy.com", "almessa.gomhuriaonline.com", "www.elbalad.news", "www.vetogate.com", "www.dailynewsegypt.com", "dailynewsegypt.com", "www.egyptindependent.com", "enterpriseam.com", "egyptianstreets.com", "www.skynewsarabia.com", "inp.edu.eg", "www.alnaharegypt.com", "alnaharegypt.com",
                           "aawsat.com", "arabic.cnn.com", "www.bbc.com",
                           "www.aljazeera.net", "www.khaleejtimes.com", "www.bbc.co.uk",
                           "www.aljazeera.com", "www.theguardian.com", "www.npr.org",
                           "news.un.org", "www.cnbc.com", "techcrunch.com",
                           "arstechnica.com", "huggingface.co", "arxiv.org",
                           "amwalalghad.com", "www.amwalalghad.com",
                           "www.technologyreview.com", "www.theverge.com",
                           "elghad.news", "www.elghad.news",
                           "fintechgate.net", "www.fintechgate.net"}
                for domain in item["allowed_article_hosts"]))

    def test_original_shorouk_page_is_an_approved_newsroom_publisher(self):
        url = "https://www.shorouknews.com/news/view.aspx?id=fixture"
        self.assertIn("shorouknews.com", APPROVED_PUBLISHERS)
        self.assertTrue(allowed_url(url, "shorouknews.com"))
        self.assertFalse(allowed_url("https://mped.gov.eg/singlenews?id=1",
                                     "shorouknews.com"))

    def test_no_railway_dependency_or_unreviewed_external_feed(self):
        active = json.loads((ROOT / "sources_newsroom_active.json").read_text(encoding="utf-8"))
        self.assertNotIn("railway", json.dumps(active).lower())
        self.assertEqual(len({x["url"] for x in active["feeds"]}), 32)


if __name__ == "__main__":
    unittest.main()
