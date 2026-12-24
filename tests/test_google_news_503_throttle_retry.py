"""Offline: a Google News 503 gets the same spaced retry as its 429.

Google's search endpoint throttles a burst of queries from one runner address
with 429, and answers 503 for the same burst once it has started refusing. Both
clear after a pause, so a 503 on a Google News search feed takes the long
throttle pause instead of the short transient retry. Every other publisher
keeps the short retry, and a retry never bypasses a refusal. No network, no
mail, no private state.
"""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.error import HTTPError

import monitor


HEALTHY = {"id": "alborsa", "name": "Alborsa native Egyptian Economy RSS",
           "url": "https://alborsa.example/rss",
           "allowed_article_hosts": ["alborsa.example"]}
HEALTHY_XML = (b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0">'
               b'<channel><title>t</title><item><title>news</title>'
               b'<link>https://alborsa.example/a</link>'
               b'<description>nothing about planning</description>'
               b'<pubDate>Thu, 17 Dec 2026 18:00:00 +0000</pubDate>'
               b'</item></channel></rss>')


def config(feed):
    # A healthy feed keeps inspect() from failing the whole run, so the test
    # measures the retry policy rather than the all-sources-failed guard.
    return {"feeds": [feed, HEALTHY], "keywords": ["وزير التخطيط"],
            "recent_hours": 24, "max_feed_bytes": 2_000_000}


GOOGLE = {"id": "gnews_planning_ministry",
          "name": "Google News: وزارة التخطيط والتعاون الدولي",
          "url": "https://news.google.com/rss/search?q=x", "google_news": True,
          "allowed_article_hosts": []}
NATIVE = {"id": "shorouk", "name": "Al Shorouk native Economy RSS",
          "url": "https://www.shourouknews.example/rss",
          "allowed_article_hosts": ["www.shourouknews.example"]}


class ScriptedFetch:
    """Answers each call with the next scripted outcome."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, url, limit):
        self.calls.append(url)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def http_error(url, code):
    return HTTPError(url, code, "scripted", {}, None)


class ThrottleRetry(unittest.TestCase):
    def run_inspect(self, feed, outcomes):
        fetch = ScriptedFetch(outcomes)
        with patch.object(monitor, "sleep") as sleeper:
            with redirect_stdout(io.StringIO()) as out:
                result = monitor.inspect(config(feed), fetch=fetch)
        self.output = out.getvalue()
        return result, fetch, sleeper

    def test_google_news_503_is_retried_after_throttle_pause(self):
        result, fetch, sleeper = self.run_inspect(
            GOOGLE, [http_error(GOOGLE["url"], 503), HEALTHY_XML])
        self.assertEqual(sum(1 for c in fetch.calls if c == GOOGLE["url"]), 2)
        record = result["sources"][0]
        self.assertEqual(record["status"], "ok")
        self.assertTrue(record.get("google_news_rate_limit_retry_delayed"))
        sleeper.assert_called_once_with(
            monitor.GOOGLE_NEWS_RATE_LIMIT_RETRY_SECONDS)
        # The run log names the throttle code, so a 503 is provable later.
        self.assertIn(
            "RASD_GOOGLE_NEWS_RATE_LIMIT_RETRY feed=%s status=503 attempt=2"
            % GOOGLE["id"], self.output)
        self.assertNotIn("RASD_SOURCE_FAILED feed=%s" % GOOGLE["id"],
                         self.output)

    def test_google_news_503_is_retried_only_once(self):
        result, fetch, sleeper = self.run_inspect(
            GOOGLE, [http_error(GOOGLE["url"], 503),
                     http_error(GOOGLE["url"], 503), HEALTHY_XML])
        self.assertEqual(sum(1 for c in fetch.calls if c == GOOGLE["url"]), 2)
        record = result["sources"][0]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error_code"], "http_503")
        sleeper.assert_called_once_with(
            monitor.GOOGLE_NEWS_RATE_LIMIT_RETRY_SECONDS)

    def test_the_throttle_pause_is_long_enough_to_clear_a_throttle(self):
        # The 23:00Z run on 23 Dec did not recover after 8s; the pause must be
        # long enough to outlast a throttle and still bounded.
        self.assertGreaterEqual(monitor.GOOGLE_NEWS_RATE_LIMIT_RETRY_SECONDS, 15.0)
        self.assertLessEqual(monitor.GOOGLE_NEWS_RATE_LIMIT_RETRY_SECONDS, 60.0)

    def test_native_publisher_503_keeps_the_short_retry(self):
        result, fetch, sleeper = self.run_inspect(
            NATIVE, [http_error(NATIVE["url"], 503),
                     http_error(NATIVE["url"], 503), HEALTHY_XML])
        self.assertEqual(sum(1 for c in fetch.calls if c == NATIVE["url"]), 2)
        record = result["sources"][0]
        self.assertEqual(record["error_code"], "http_503")
        self.assertFalse(record.get("google_news_rate_limit_retry_delayed"))
        sleeper.assert_called_once_with(1.25)
        self.assertNotIn("RASD_GOOGLE_NEWS_RATE_LIMIT_RETRY", self.output)


if __name__ == "__main__":
    unittest.main()
