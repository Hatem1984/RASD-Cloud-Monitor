"""Offline checks for gzip-encoded publisher feeds.

UN News serves its RSS body gzip-compressed and urllib does not decode it, so
the XML parser used to see the container instead of the document and the
source was reported rss_xml_malformed on every poll. No network traffic here.
"""
from __future__ import annotations

import gzip
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

import monitor
from monitor import inspect, read_feed, safe_source_failure_code

UN_URL = "https://news.un.org/feed/subscribe/en/news/all/rss.xml"
RSS = (b'<?xml version="1.0" encoding="utf-8"?><rss><channel>'
       b"<item><title>t</title><link>https://news.un.org/x</link>"
       b"<pubDate>Tue, 13 Oct 2026 09:00:00 +0300</pubDate></item>"
       b"</channel></rss>")


class FakeResponse:
    def __init__(self, data: bytes, url: str = UN_URL, status: int = 200):
        self._data = data
        self._url = url
        self.status = status
        self.headers = {}

    def read(self, size: int = -1) -> bytes:
        return self._data if size < 0 else self._data[:size]

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, response):
        self._response = response

    def open(self, request, timeout=None):
        return self._response


class GzipFeedTests(unittest.TestCase):
    def read(self, body: bytes, limit: int = 1_000_000) -> bytes:
        with patch.object(monitor, "build_opener",
                          lambda *a, **k: FakeOpener(FakeResponse(body))):
            return read_feed(UN_URL, limit)

    def test_gzip_body_is_decoded_before_parsing(self):
        self.assertEqual(self.read(gzip.compress(RSS)), RSS)

    def test_plain_body_is_untouched(self):
        self.assertEqual(self.read(RSS), RSS)

    def test_decompressed_size_limit_still_applies(self):
        with self.assertRaisesRegex(ValueError, "rss_size_limit_exceeded"):
            self.read(gzip.compress(RSS + b" " * 5000), limit=1000)

    def test_corrupt_gzip_is_a_bounded_failure_code(self):
        with self.assertRaisesRegex(ValueError, "rss_gzip_decode_failed"):
            self.read(b"\x1f\x8b" + b"not a gzip stream")

    def test_new_code_is_publishable(self):
        self.assertEqual(
            safe_source_failure_code(ValueError("rss_gzip_decode_failed")),
            "rss_gzip_decode_failed")

    def test_failed_source_names_itself_in_the_run_log(self):
        config = {"feeds": [{"id": "un_news", "url": UN_URL,
                             "allowed_article_hosts": ["news.un.org"]}],
                  "keywords": ["x"], "recent_hours": 72,
                  "max_feed_bytes": 1_000_000}

        def fetch(url, limit):
            raise ValueError("feed_http_or_redirect_error")

        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(RuntimeError):
                inspect(config, fetch=fetch,
                        now=datetime(2026, 12, 20, 7, tzinfo=timezone.utc))
        self.assertIn(
            "::warning::RASD_SOURCE_FAILED feed=un_news"
            " reason=feed_http_or_redirect_error", out.getvalue())


if __name__ == "__main__":
    unittest.main()
