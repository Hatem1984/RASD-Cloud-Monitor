"""Offline: one spaced retry for a Google News 429, and none for anyone else.

Google's search endpoint throttles a burst of queries from one runner address
and clears after a pause, which is why the four search feeds are spaced and a
single 429 on them is retried once. Every other publisher 429 is still a hold,
and a retry never bypasses a refusal. No network, no mail, no private state.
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


GOOGLE = {"id": "gnews_planning_minister", "name": "Google News: وزير التخطيط",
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


class RateLimitRetry(unittest.TestCase):
    def run_inspect(self, feed, outcomes):
        fetch = ScriptedFetch(outcomes)
        with patch.object(monitor, "sleep") as sleeper:
            with redirect_stdout(io.StringIO()) as out:
                result = monitor.inspect(config(feed), fetch=fetch)
        self.output = out.getvalue()
        return result, fetch, sleeper

    def test_google_news_429_is_retried_once(self):
        result, fetch, sleeper = self.run_inspect(
            GOOGLE, [http_error(GOOGLE["url"], 429),
                     http_error(GOOGLE["url"], 500), HEALTHY_XML])
        self.assertEqual(sum(1 for c in fetch.calls if c == GOOGLE["url"]), 2)
        record = result["sources"][0]
        self.assertTrue(record.get("google_news_rate_limit_retry_delayed"))
        self.assertEqual(record["error_code"], "http_500")
        sleeper.assert_called_with(monitor.GOOGLE_NEWS_RATE_LIMIT_RETRY_SECONDS)
        # The retry names itself in the run log, with the feed id only.
        self.assertIn("::warning::RASD_GOOGLE_NEWS_RATE_LIMIT_RETRY", self.output)
        self.assertIn("feed=gnews_planning_minister", self.output)

    def test_a_publisher_429_is_still_never_retried(self):
        result, fetch, _ = self.run_inspect(
            NATIVE, [http_error(NATIVE["url"], 429), HEALTHY_XML])
        self.assertEqual(sum(1 for c in fetch.calls if c == NATIVE["url"]), 1)
        record = result["sources"][0]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error_code"], "http_429")
        self.assertNotIn("google_news_rate_limit_retry_delayed", record)
        self.assertNotIn("RASD_GOOGLE_NEWS_RATE_LIMIT_RETRY", self.output)

    def test_a_google_news_403_is_still_never_retried(self):
        result, fetch, _ = self.run_inspect(
            GOOGLE, [http_error(GOOGLE["url"], 403), HEALTHY_XML])
        self.assertEqual(sum(1 for c in fetch.calls if c == GOOGLE["url"]), 1)
        self.assertEqual(result["sources"][0]["error_code"], "http_403")

    def test_search_feeds_are_spaced_apart(self):
        second = dict(GOOGLE, id="gnews_planning_ministry",
                      url="https://news.google.com/rss/search?q=y")
        cfg = {"feeds": [GOOGLE, second, HEALTHY], "keywords": ["وزير التخطيط"],
               "recent_hours": 24, "max_feed_bytes": 2_000_000}
        fetch = ScriptedFetch([http_error(GOOGLE["url"], 500),
                               http_error(second["url"], 500), HEALTHY_XML])
        with patch.object(monitor, "sleep") as sleeper:
            monitor.inspect(cfg, fetch=fetch)
        sleeper.assert_any_call(monitor.GOOGLE_NEWS_FEED_SPACING_SECONDS)


if __name__ == "__main__":
    unittest.main()
