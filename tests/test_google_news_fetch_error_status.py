"""Offline: the redirect failure names the HTTP status, not just the class.

google_news_article_page_unavailable covers several different situations.
Google answering 429 or 503 is a throttle, 404 or 410 means the item's article
page is really gone, and 403 is a refusal. The warning now prints the numeric
status so the run log can tell them apart. No network traffic here.
"""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.error import HTTPError

import google_news

GOOGLE_URL = "https://news.google.com/rss/articles/CBMiExampleArticleId?oc=5"


class RaisingFetch:
    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    def __call__(self, url, data=None):
        self.calls += 1
        raise self.exc


def run(exc):
    fetch = RaisingFetch(exc)
    with patch.object(google_news.time, "sleep", lambda s: None):
        out = io.StringIO()
        with redirect_stdout(out):
            result = google_news.resolve_publisher_url(GOOGLE_URL, fetch=fetch)
    return result, out.getvalue()


class FetchStatus(unittest.TestCase):
    def test_a_throttled_article_page_names_its_status(self):
        (url, reason), printed = run(HTTPError(GOOGLE_URL, 429, "throttled", {}, None))
        self.assertIsNone(url)
        self.assertEqual(reason, "google_news_article_page_unavailable")
        self.assertIn("::warning::RASD_GOOGLE_NEWS_FETCH_ERROR", printed)
        self.assertIn("error=http_429", printed)
        self.assertIn("attempts=4", printed)

    def test_a_missing_article_page_names_its_status(self):
        (_, reason), printed = run(HTTPError(GOOGLE_URL, 404, "gone", {}, None))
        self.assertEqual(reason, "google_news_article_page_unavailable")
        self.assertIn("error=http_404", printed)

    def test_a_network_error_keeps_the_exception_name(self):
        (_, reason), printed = run(OSError("transient"))
        self.assertEqual(reason, "google_news_article_page_unavailable")
        self.assertIn("error=OSError", printed)


if __name__ == "__main__":
    unittest.main()
