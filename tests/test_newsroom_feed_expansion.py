"""Contract for the widened production newsroom feed list (no network).

Every configured feed must be a reviewed endpoint, and every article host it
can yield must resolve to an approved publisher, otherwise a matched story
could never be captured and would hold the report.
"""
import json
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from capture_public import APPROVED_PUBLISHERS, allowed_url
from monitor import APPROVED_FEED_URLS


ROOT = Path(__file__).resolve().parents[1]
ACTIVE = json.loads((ROOT / "sources_newsroom_active.json").read_text(encoding="utf-8"))


class WidenedNewsroomFeeds(unittest.TestCase):
    def test_every_feed_is_a_reviewed_https_endpoint(self):
        for feed in ACTIVE["feeds"]:
            with self.subTest(feed=feed["id"]):
                self.assertIn(feed["url"], APPROVED_FEED_URLS)
                self.assertEqual(urlsplit(feed["url"]).scheme, "https")
                self.assertTrue(feed["name"])
                self.assertTrue(feed["allowed_article_hosts"])

    def test_no_duplicate_feed_id_url_or_name(self):
        for key in ("id", "url", "name"):
            with self.subTest(key=key):
                values = [f[key] for f in ACTIVE["feeds"]]
                self.assertEqual(len(set(values)), len(values))

    def test_every_article_host_resolves_to_an_approved_publisher(self):
        for feed in ACTIVE["feeds"]:
            for host in feed["allowed_article_hosts"]:
                with self.subTest(feed=feed["id"], host=host):
                    url = f"https://{host}/article/example"
                    self.assertTrue(
                        any(allowed_url(url, name) for name in APPROVED_PUBLISHERS),
                        f"{host} has no approved publisher profile")

    def test_widened_categories_are_present(self):
        ids = {f["id"] for f in ACTIVE["feeds"]}
        for expected in ("aawsat", "cnnarabic", "bbcarabic", "aljazeera_ar",
                         "bbcworld", "aljazeera_en", "guardian_world",
                         "cnbc_top", "techcrunch", "arstechnica", "un_news"):
            with self.subTest(feed=expected):
                self.assertIn(expected, ids)
        self.assertGreaterEqual(len(ids), 30)

    def test_keyword_scope_is_unchanged(self):
        # Widening sources must not widen the ministry brief.
        self.assertEqual(ACTIVE["scope"],
                         "Egyptian Ministry of Planning - publicly published news only")
        self.assertEqual(len(ACTIVE["keywords"]), 29)


if __name__ == "__main__":
    unittest.main()
