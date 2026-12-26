"""A live source failure must name its cause, never "other".

inp_official failed twice in two days and the reader was told
«خلل غير محدد في المصدر», because every exception the fetcher did not
recognise folded into "other". These pin the classes that actually reach it,
so the next failure names itself in the log and in the sentence Hatem reads.
"""
import http.client
import ssl
import unittest
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree as ET

import monitor
import scheduled_rasd

XML = (b'<rss><channel><item><title>Normal news</title>'
       b'<link>https://one.example/news/1</link>'
       b'<pubDate>Tue, 17 Nov 2026 15:00:00 +0000</pubDate>'
       b'</item></channel></rss>')
CONFIG = {"feeds": [{"id": "one", "name": "One", "url": "https://one.example/rss",
                     "allowed_article_hosts": ["one.example"]}],
          "max_feed_bytes": 1_000_000, "recent_hours": 72,
          "keywords": ["وزارة التخطيط"]}


def http_error(code):
    return HTTPError("https://feed.example/rss", code, "x", None, None)


class NeverOther(unittest.TestCase):
    def test_no_live_failure_classifies_as_other(self):
        cases = [
            http_error(403), http_error(404), http_error(429),
            http_error(503), http_error(418), http_error(520),
            http_error(526), http_error(530), http_error(451),
            ET.ParseError("bad"), TimeoutError(), ssl.SSLError("handshake"),
            URLError(ssl.SSLError("handshake")), URLError("dns"),
            ConnectionResetError(),
            http.client.RemoteDisconnected("closed"),
            http.client.IncompleteRead(b"x"), ValueError("unreviewed"),
            RuntimeError("unreviewed"), KeyError("unexpected"),
        ]
        for exc in cases:
            code = monitor.safe_source_failure_code(exc)
            self.assertNotEqual(code, "other", msg=type(exc).__name__)
            self.assertIn(code, monitor.SOURCE_FAILURE_CODES,
                          msg=type(exc).__name__)

    def test_edge_gateway_status_keeps_its_own_code(self):
        self.assertEqual(monitor.safe_source_failure_code(http_error(520)),
                         "http_unexpected_status")
        self.assertEqual(monitor.safe_source_failure_code(http_error(526)),
                         "http_unexpected_status")

    def test_tls_and_reset_are_named_separately(self):
        self.assertEqual(monitor.safe_source_failure_code(ssl.SSLError("x")),
                         "tls_handshake_failed")
        self.assertEqual(monitor.safe_source_failure_code(
            URLError(ssl.SSLError("x"))), "tls_handshake_failed")
        self.assertEqual(monitor.safe_source_failure_code(
            ConnectionResetError()), "connection_reset")

    def test_edge_gateway_failure_is_retried_once_then_recovers(self):
        attempts = []

        def fetch(url, _limit):
            attempts.append(url)
            if len(attempts) == 1:
                raise http_error(520)
            return XML

        info = monitor.inspect(CONFIG, fetch=fetch, require_complete_items=True)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(info["sources"][0]["status"], "ok")

    def test_every_named_code_reads_as_an_arabic_sentence(self):
        """Whichever branch supplies it, the reader never sees a machine code."""
        for code in monitor.SOURCE_FAILURE_CODES:
            sentence = scheduled_rasd._reason_ar(code)
            self.assertTrue(sentence and sentence.strip(), msg=code)
            self.assertNotIn(code, sentence, msg=code)
            self.assertRegex(sentence, r"[\u0600-\u06FF]", msg=code)

    def test_unknown_exception_text_is_never_echoed(self):
        code = monitor.safe_source_failure_code(RuntimeError("token=SECRET"))
        self.assertNotIn("SECRET", code)


if __name__ == "__main__":
    unittest.main()
