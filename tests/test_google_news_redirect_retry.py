"""Offline checks for the Google News redirect-page retry.

Google throttles its redirect page under burst load. A transient failure used
to drop an article from an already-approved publisher, so the resolver now
retries with a widening gap. No network traffic here.
"""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import google_news

GOOGLE_URL = "https://news.google.com/rss/articles/CBMiExampleArticleId?oc=5"
PAGE = b'<c-wiz data-n-a-sg="signature-value" data-n-a-ts="1700000000"></c-wiz>'
BATCH_BODY = b'[[["wrb.fr",null,null,null,null,[["https://www.almasryalyoum.com/news/details/1"]]]]]'


class FailingFetch:
    def __init__(self, failures, then=PAGE):
        self.calls = 0
        self.failures = failures
        self.then = then

    def __call__(self, url, data=None):
        if data is not None:
            return BATCH_BODY
        self.calls += 1
        if self.calls <= self.failures:
            raise OSError("transient")
        return self.then


class RedirectRetryTests(unittest.TestCase):
    def run_resolver(self, fetch):
        sleeps = []
        with patch.object(google_news.time, "sleep", sleeps.append):
            out = io.StringIO()
            with redirect_stdout(out):
                result = google_news.resolve_publisher_url(GOOGLE_URL, fetch=fetch)
        return result, sleeps, out.getvalue()

    def test_transient_failures_are_retried_with_a_widening_gap(self):
        fetch = FailingFetch(failures=2)
        (url, reason), sleeps, _ = self.run_resolver(fetch)
        self.assertEqual(reason, "ok")
        self.assertEqual(url, "https://www.almasryalyoum.com/news/details/1")
        self.assertEqual(fetch.calls, 3)
        self.assertEqual(sleeps, [2.0, 4.0])

    def test_giving_up_uses_every_attempt_and_says_so(self):
        fetch = FailingFetch(failures=99)
        (url, reason), sleeps, printed = self.run_resolver(fetch)
        self.assertIsNone(url)
        self.assertEqual(reason, "google_news_article_page_unavailable")
        self.assertEqual(fetch.calls, google_news.GOOGLE_NEWS_REDIRECT_ATTEMPTS)
        self.assertEqual(sleeps, [2.0, 4.0, 8.0])
        self.assertIn("::warning::RASD_GOOGLE_NEWS_FETCH_ERROR", printed)
        self.assertIn("attempts=4", printed)

    def test_a_first_attempt_success_never_sleeps(self):
        fetch = FailingFetch(failures=0)
        (url, reason), sleeps, _ = self.run_resolver(fetch)
        self.assertEqual(reason, "ok")
        self.assertEqual(fetch.calls, 1)
        self.assertEqual(sleeps, [])

    def test_resolved_publisher_url_is_returned_unchanged(self):
        def fetch(url, data=None):
            return BATCH_BODY if data is not None else PAGE
        url, reason = google_news.resolve_publisher_url(GOOGLE_URL, fetch=fetch)
        self.assertEqual(reason, "ok")
        self.assertEqual(url, "https://www.almasryalyoum.com/news/details/1")

    def test_non_https_target_is_still_refused(self):
        def fetch(url, data=None):
            if data is not None:
                return b'[[["wrb.fr",null,null,null,null,[["http://example.com/a"]]]]]'
            return PAGE
        url, reason = google_news.resolve_publisher_url(GOOGLE_URL, fetch=fetch)
        self.assertIsNone(url)
        self.assertEqual(reason, "google_news_target_not_https")


if __name__ == "__main__":
    unittest.main()
