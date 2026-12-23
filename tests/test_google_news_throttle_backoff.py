"""Offline: a throttled redirect page gets a longer, still bounded, pause.

The 21:00Z run on 23 Dec answered HTTP 429 on all four redirect attempts over
about 14 seconds and held the item. Each attempt inside Google's throttle
window re-arms it, so a 429 or 503 now waits a longer gap than a plain network
error, while the attempt count stays the same. No network traffic here.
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
    sleeps = []
    with patch.object(google_news.time, "sleep", sleeps.append):
        out = io.StringIO()
        with redirect_stdout(out):
            result = google_news.resolve_publisher_url(GOOGLE_URL, fetch=fetch)
    return result, sleeps, fetch.calls


class ThrottleBackoff(unittest.TestCase):
    def test_a_429_waits_the_throttle_gaps(self):
        (url, reason), sleeps, calls = run(HTTPError(GOOGLE_URL, 429, "t", {}, None))
        self.assertIsNone(url)
        self.assertEqual(reason, "google_news_article_page_unavailable")
        self.assertEqual(calls, google_news.GOOGLE_NEWS_REDIRECT_ATTEMPTS)
        self.assertEqual(sleeps, list(google_news.GOOGLE_NEWS_REDIRECT_THROTTLE_BACKOFF_SECONDS))

    def test_a_503_waits_the_throttle_gaps(self):
        (_, reason), sleeps, _ = run(HTTPError(GOOGLE_URL, 503, "t", {}, None))
        self.assertEqual(reason, "google_news_article_page_unavailable")
        self.assertEqual(sleeps, list(google_news.GOOGLE_NEWS_REDIRECT_THROTTLE_BACKOFF_SECONDS))

    def test_a_network_error_keeps_the_short_gaps(self):
        (_, _reason), sleeps, _ = run(OSError("transient"))
        self.assertEqual(sleeps, list(google_news.GOOGLE_NEWS_REDIRECT_BACKOFF_SECONDS))

    def test_the_throttle_wait_is_bounded(self):
        self.assertEqual(len(google_news.GOOGLE_NEWS_REDIRECT_THROTTLE_BACKOFF_SECONDS),
                         google_news.GOOGLE_NEWS_REDIRECT_ATTEMPTS - 1)
        self.assertLess(sum(google_news.GOOGLE_NEWS_REDIRECT_THROTTLE_BACKOFF_SECONDS), 60)


if __name__ == "__main__":
    unittest.main()
