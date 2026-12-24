"""Offline: the source-failure line says whether a page came back instead of a feed.

The record already notes that a malformed body looked like HTML. Printing that
one flag is the difference between "the publisher was down" and "the feed is
broken", and it never prints the body. No network traffic here.
"""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

import monitor

FEED = {"id": "almasryalyoum", "name": "Al Masry Al Youm",
        "url": "https://www.almasryalyoum.com/rss/rssfeeds",
        "allowed_article_hosts": ["www.almasryalyoum.com"]}
HEALTHY = {"id": "alborsa", "name": "Alborsa", "url": "https://alborsa.example/rss",
           "allowed_article_hosts": ["alborsa.example"]}
GOOD = (b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        b'<title>t</title><item><title>news</title>'
        b'<link>https://alborsa.example/a</link>'
        b'<description>nothing</description>'
        b'<pubDate>Thu, 24 Dec 2026 07:00:00 +0000</pubDate>'
        b'</item></channel></rss>')
NOW = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def run(body):
    cfg = {"feeds": [FEED, HEALTHY], "keywords": ["وزير التخطيط"],
           "recent_hours": 24, "max_feed_bytes": 2_000_000}
    fetch = lambda url, limit: body if "almasryalyoum" in url else GOOD
    out = io.StringIO()
    with patch.object(monitor, "sleep", lambda s: None):
        with redirect_stdout(out):
            monitor.inspect(cfg, fetch=fetch, now=NOW)
    return out.getvalue()


class FailureLineFlag(unittest.TestCase):
    def test_an_html_page_is_flagged(self):
        printed = run(b"<!DOCTYPE html><html><body>Access denied</body></html>")
        self.assertIn("RASD_SOURCE_FAILED feed=almasryalyoum", printed)
        self.assertIn("html=1", printed)

    def test_broken_xml_is_not_flagged_as_html(self):
        printed = run(b"<?xml version=\"1.0\"?><rss><channel><title>t")
        self.assertIn("RASD_SOURCE_FAILED feed=almasryalyoum", printed)
        self.assertIn("html=0", printed)

    def test_the_body_never_reaches_the_log(self):
        printed = run(b"<!DOCTYPE html><html><body>Access denied</body></html>")
        self.assertNotIn("Access denied", printed)


if __name__ == "__main__":
    unittest.main()
