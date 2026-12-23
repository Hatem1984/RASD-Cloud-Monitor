"""Offline: the article-redirect requests are spaced like the search feeds.

Google throttles a burst of article-redirect requests from one runner address.
The search feeds are already spaced, but the redirects that follow a feed's
matches were fired back to back, so a single item could fail with
google_news_article_page_unavailable while the same publisher resolved in a
quieter hour. No network traffic here.
"""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import google_news

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
FEED = {"id": "gnews_planning_minister"}
KEYWORDS = ["وزير التخطيط"]


def feed_xml(count):
    items = []
    for n in range(count):
        items.append(
            '<item><title>وزير التخطيط يعلن عن شيء %d</title>'
            '<link>https://news.google.com/rss/articles/AAA%d?oc=5</link>'
            '<pubDate>Wed, 23 Dec 2026 08:1%d:00 GMT</pubDate>'
            '<source url="https://www.example-eg.com">مثال</source>'
            '<description>خبر</description></item>' % (n, n, n))
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0">'
            '<channel><title>t</title>%s</channel></rss>'
            % "".join(items)).encode("utf-8")


class ResolveSpacing(unittest.TestCase):
    def run_parser(self, count, resolve=None):
        sleeps = []
        calls = []

        def stub(link):
            calls.append(link)
            return None, "google_news_article_page_unavailable"

        with patch.object(google_news.time, "sleep", sleeps.append):
            with patch.object(google_news, "resolve_publisher_url", stub):
                eligible, matched, held = google_news.parse_search_feed(
                    feed_xml(count), FEED, KEYWORDS, NOW, 24, resolve=resolve)
        return sleeps, calls, held

    def test_real_redirects_are_spaced(self):
        sleeps, calls, held = self.run_parser(3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(held), 3)
        self.assertEqual(sleeps, [google_news.GOOGLE_NEWS_RESOLVE_SPACING_SECONDS] * 2)

    def test_the_first_redirect_never_waits(self):
        sleeps, calls, _ = self.run_parser(1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_an_injected_resolver_is_never_spaced(self):
        sleeps, calls, _ = self.run_parser(
            3, resolve=lambda link: (None, "google_news_article_page_unavailable"))
        self.assertEqual(len(calls), 0)
        self.assertEqual(sleeps, [])

    def test_the_spacing_is_the_same_as_the_feed_spacing(self):
        import monitor
        self.assertEqual(google_news.GOOGLE_NEWS_RESOLVE_SPACING_SECONDS,
                         monitor.GOOGLE_NEWS_FEED_SPACING_SECONDS)


if __name__ == "__main__":
    unittest.main()
