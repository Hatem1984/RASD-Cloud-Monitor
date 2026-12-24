"""Offline: a named HTML entity is normalised, counted, and disclosed.

almasryalyoum's feed is invalid XML because it uses &nbsp;, which XML does not
define. Only that fixed named set is rewritten, to the numeric reference, so
the character is preserved; everything else is left exactly as the publisher
sent it. No network traffic here.
"""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

import monitor

FEED = {"id": "almasryalyoum", "name": "Almasry Alyoum",
        "url": "https://www.almasryalyoum.com/rss/rssfeeds",
        "allowed_article_hosts": ["www.almasryalyoum.com"]}
NOW = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def rss(description):
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            '<title>t</title><item><title>وزير التخطيط يعلن شيئا</title>'
            '<link>https://www.almasryalyoum.com/news/1</link>'
            '<description>' + description + '</description>'
            '<pubDate>Thu, 24 Dec 2026 07:00:00 +0200</pubDate>'
            '</item></channel></rss>').encode("utf-8")


def config():
    return {"feeds": [FEED], "keywords": ["وزير التخطيط"],
            "recent_hours": 24, "max_feed_bytes": 2_000_000}


class EntityNormalisation(unittest.TestCase):
    def test_only_the_named_set_is_rewritten(self):
        data, count = monitor.normalise_named_entities(
            b"<a>&nbsp;&amp;&lt;&quot;&copy;</a>")
        self.assertEqual(count, 1)
        self.assertEqual(data, b"<a>&#160;&amp;&lt;&quot;&copy;</a>")

    def test_a_feed_using_nbsp_now_parses(self):
        out = io.StringIO()
        with patch.object(monitor, "sleep", lambda s: None):
            with redirect_stdout(out):
                result = monitor.inspect(
                    config(), fetch=lambda url, limit: rss("&nbsp;خبر"), now=NOW)
        record = result["sources"][0]
        self.assertEqual(record["status"], "ok")
        self.assertEqual(record.get("xml_entities_normalised"), 1)
        self.assertIn("RASD_XML_ENTITY_NORMALISED feed=almasryalyoum count=1",
                      out.getvalue())

    def test_a_feed_without_the_entity_records_nothing(self):
        out = io.StringIO()
        with patch.object(monitor, "sleep", lambda s: None):
            with redirect_stdout(out):
                result = monitor.inspect(
                    config(), fetch=lambda url, limit: rss("خبر"), now=NOW)
        record = result["sources"][0]
        self.assertEqual(record["status"], "ok")
        self.assertNotIn("xml_entities_normalised", record)
        self.assertNotIn("RASD_XML_ENTITY_NORMALISED", out.getvalue())

    def test_an_unknown_entity_is_still_a_hold(self):
        healthy = {"id": "alborsa", "name": "Alborsa", "url": "https://alborsa.example/rss",
                   "allowed_article_hosts": ["alborsa.example"]}
        cfg = config()
        cfg["feeds"] = [FEED, healthy]
        good = rss("خبر").replace(b"www.almasryalyoum.com", b"alborsa.example")
        bad = rss("&bogus;خبر")
        fetch = lambda url, limit: bad if "almasryalyoum" in url else good
        with patch.object(monitor, "sleep", lambda s: None):
            with redirect_stdout(io.StringIO()):
                result = monitor.inspect(cfg, fetch=fetch, now=NOW)
        record = result["sources"][0]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error_code"], "rss_xml_malformed")


if __name__ == "__main__":
    unittest.main()
