"""A social platform is refused as a publisher, with its own reason code.

Google News occasionally resolves an item to a Facebook page. That is a
data-quality defect, not an outlet waiting for approval, so it must not land
in the publisher-approval queue. Offline only.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from google_news import is_social_platform_host, parse_search_feed

NOW = datetime(2026, 12, 22, 6, 30, tzinfo=timezone.utc)
KEYWORDS = ["وزارة التخطيط"]
FACEBOOK_URL = "https://www.facebook.com/somepage/posts/123"


def feed_xml(source_host: str, title: str = "وزارة التخطيط تعلن خطة جديدة") -> bytes:
    return (
        "<rss><channel><item>"
        f"<title>{title}</title>"
        "<link>https://news.google.com/rss/articles/CBMiExample?oc=5</link>"
        "<pubDate>Tue, 22 Dec 2026 06:00:00 +0000</pubDate>"
        f'<source url="{source_host}">Facebook</source>'
        "</item></channel></rss>"
    ).encode("utf-8")


class SocialPlatformRefusalTests(unittest.TestCase):
    def test_platform_hosts_are_recognised(self):
        for host in ("www.facebook.com", "facebook.com", "m.facebook.com",
                     "x.com", "mobile.twitter.com", "instagram.com"):
            self.assertTrue(is_social_platform_host(host), host)

    def test_news_hosts_are_not_platforms(self):
        for host in ("gate.ahram.org.eg", "www.almasryalyoum.com",
                     "facebook.com.example.org", "notfacebook.com", "", None):
            self.assertFalse(is_social_platform_host(host), host)

    def test_facebook_item_is_refused_not_queued_for_approval(self):
        def resolve(link):
            return FACEBOOK_URL, "ok"

        count, matched, held = parse_search_feed(
            feed_xml("https://www.facebook.com/somepage"), {"id": "gnews"},
            KEYWORDS, NOW, 72, resolve=resolve)
        self.assertEqual(count, 1)
        self.assertEqual(matched, [])
        self.assertEqual([row["reason"] for row in held],
                         ["google_news_social_platform_refused"])
        self.assertEqual(held[0]["publisher_host"], "www.facebook.com")

    def test_an_approved_publisher_still_passes(self):
        def resolve(link):
            return "https://www.almasryalyoum.com/news/details/1", "ok"

        count, matched, held = parse_search_feed(
            feed_xml("https://www.almasryalyoum.com"), {"id": "gnews"},
            KEYWORDS, NOW, 72, resolve=resolve)
        self.assertEqual(len(matched), 1)
        self.assertEqual(held, [])


if __name__ == "__main__":
    unittest.main()
