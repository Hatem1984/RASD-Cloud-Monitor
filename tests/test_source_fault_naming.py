"""A failing source is named in the report, and the failure names its defect.

The coverage note used to say "N RSS sources were unavailable". It now names
which source is short and why, in one clause. A publisher-side fault that
repeats hour after hour is still a real loss of coverage: it keeps the partial
label until it clears.
"""
from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import monitor
import scheduled_rasd

FEED_ID = "almasryalyoum"
OK_ROW = {"feed_id": "hapi", "status": "ok", "verified_links": 4}


def _row(code="rss_xml_malformed", status="failed", feed_id=FEED_ID):
    return {"feed_id": feed_id, "status": status, "verified_links": 0,
            "error_code": code}


def _config():
    return json.loads(Path("sources.json").read_text(encoding="utf-8"))


class CoverageAccountingTests(unittest.TestCase):
    def test_every_unavailable_source_counts(self):
        self.assertEqual(1, scheduled_rasd.coverage_degraded_count([OK_ROW, _row()]))
        self.assertEqual(2, scheduled_rasd.coverage_degraded_count(
            [OK_ROW, _row(), _row(code="http_503", feed_id="inp_official")]))

    def test_a_malformed_publisher_feed_still_degrades_the_report(self):
        # Repeats hour after hour, so it is a real loss of coverage.
        self.assertTrue(scheduled_rasd.coverage_degraded(0, 0, [OK_ROW, _row()]))

    def test_healthy_and_pending_paths_unchanged(self):
        self.assertFalse(scheduled_rasd.coverage_degraded(0, 0, [OK_ROW]))
        self.assertTrue(scheduled_rasd.coverage_degraded(1, 0, [OK_ROW]))
        self.assertTrue(scheduled_rasd.coverage_degraded(0, 2, [OK_ROW]))


class NamedCoverageClauseTests(unittest.TestCase):
    def test_one_source_is_named_with_its_reason(self):
        clause = scheduled_rasd.coverage_short_clause(_config(), [_row()])
        self.assertIn("المصري اليوم", clause)
        self.assertIn("خلل في صيغة RSS من جهة الناشر", clause)
        self.assertIn("التغطية جزئية", clause)

    def test_several_sources_are_counted_and_the_first_is_named(self):
        clause = scheduled_rasd.coverage_short_clause(
            _config(), [_row(), _row(code="http_503", feed_id="inp_official")])
        self.assertIn("مصادر", clause)
        self.assertIn("المصري اليوم", clause)
        self.assertIn("والسبب:", clause)

    def test_no_failure_produces_no_clause(self):
        self.assertEqual("", scheduled_rasd.coverage_short_clause(_config(), [OK_ROW]))

    def test_an_unknown_code_still_reads_as_a_plain_reason(self):
        clause = scheduled_rasd.coverage_short_clause(
            _config(), [_row(code="connection_reset")])
        self.assertIn("قطع الموقع الاتصال", clause)


class SearchFeedWordingTests(unittest.TestCase):
    """A Google News entry is a saved search, not a publisher."""

    def _config(self):
        config = _config()
        config["feeds"] = config["feeds"] + [
            {"id": "gnews_planning_minister", "name": "Google News: وزير التخطيط",
             "google_news": True}]
        return config

    def test_the_clause_does_not_claim_the_subject_could_not_be_read(self):
        clause = scheduled_rasd.coverage_short_clause(
            self._config(),
            [_row(code="http_429", feed_id="gnews_planning_minister")])
        self.assertIn("بحث جوجل عن وزير التخطيط", clause)
        self.assertNotIn("تعذّر قراءة وزير التخطيط", clause)
        self.assertIn("تقييد مؤقت من جوجل", clause)

    def test_the_email_sentence_says_the_same_thing(self):
        sentence = scheduled_rasd.unavailable_source_sentence(
            self._config(),
            [_row(code="http_429", feed_id="gnews_planning_minister")])
        self.assertIn("بحث جوجل عن وزير التخطيط", sentence)
        self.assertNotIn("وهو وزير التخطيط", sentence)

    def test_a_publisher_is_still_named_as_itself(self):
        clause = scheduled_rasd.coverage_short_clause(_config(), [_row()])
        self.assertIn("تعذّر قراءة المصري اليوم", clause)


class NamedEntityNormalisationTests(unittest.TestCase):
    """&zwnj; named by the diagnostic on 31 December must not fail the hour."""

    def test_zwnj_is_rewritten_to_its_numeric_reference(self):
        data, count = monitor.normalise_named_entities(
            b"<t>a &zwnj; b &nbsp; c</t>")
        self.assertEqual(2, count)
        self.assertIn(b"&#8204;", data)
        self.assertIn(b"&#160;", data)
        self.assertNotIn(b"&zwnj;", data)

    def test_a_feed_carrying_zwnj_now_parses(self):
        config = _config()
        feed = [f for f in config["feeds"] if f["id"] == FEED_ID][0]
        document = (
            b"<?xml version='1.0' encoding='utf-8'?><rss version='2.0'>"
            b"<channel><title>t</title>"
            b"<item><title>a &zwnj; b</title>"
            b"<link>https://www.almasryalyoum.com/news/details/1</link>"
            b"</item></channel></rss>")
        cfg = dict(config)
        cfg["feeds"] = [feed]
        out = io.StringIO()
        with redirect_stdout(out):
            result = monitor.inspect(cfg, fetch=lambda url, limit: document)
        self.assertEqual("ok", result["sources"][0]["status"])
        self.assertIn("entity=zwnj", out.getvalue())
        self.assertNotIn("entity=nbsp", out.getvalue())


class ParseErrorKindTests(unittest.TestCase):
    """The failure line names the kind of XML fault, never the parser message."""

    def test_reviewed_codes_map_to_fixed_names(self):
        self.assertEqual("invalid_token", monitor.xml_parse_error_kind(4))
        self.assertEqual("undefined_entity", monitor.xml_parse_error_kind(11))
        self.assertEqual("junk_after_document", monitor.xml_parse_error_kind(9))
        self.assertEqual("mismatched_tag", monitor.xml_parse_error_kind(7))

    def test_an_unseen_code_names_itself_by_number(self):
        # Better a bare number than a code invented to fit it.
        self.assertEqual("other:99", monitor.xml_parse_error_kind(99))
        self.assertEqual("", monitor.xml_parse_error_kind(None))

    def test_the_line_carries_the_kind(self):
        cfg = dict(_config())
        cfg["feeds"] = [f for f in cfg["feeds"] if f["id"] == FEED_ID]
        # A bare ampersand is Expat's invalid-token fault, not an entity one.
        bad = (b"<?xml version='1.0'?><rss version='2.0'><channel>"
               b"<title>t</title><item><title>a & b</title>"
               b"</item></channel></rss>")
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(RuntimeError):
                monitor.inspect(cfg, fetch=lambda url, limit: bad)
        text = out.getvalue()
        self.assertIn("xml=invalid_token", text)
        self.assertIn("entity=-", text)


class FailureDiagnosticTests(unittest.TestCase):
    def test_first_undefined_entity_is_a_bounded_token(self):
        self.assertEqual("laquo", monitor.first_undefined_entity(b"a &laquo; b"))
        self.assertEqual("", monitor.first_undefined_entity(b"a &amp; &lt; b"))
        self.assertEqual("", monitor.first_undefined_entity(b"plain"))
        # Publisher text can never become the token.
        self.assertEqual("", monitor.first_undefined_entity(b"&a b; &1x;"))

    def test_a_failure_with_no_document_reports_no_byte_count(self):
        from urllib.error import HTTPError

        def throttled(url, limit):
            raise HTTPError(url, 429, "Too Many Requests", None, None)

        cfg = dict(_config())
        cfg["feeds"] = [f for f in cfg["feeds"] if f["id"] == FEED_ID]
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(RuntimeError):
                monitor.inspect(cfg, fetch=throttled)
        text = out.getvalue()
        self.assertIn("reason=http_429", text)
        self.assertIn("bytes=-", text)
        self.assertNotIn("bytes=0 ", text)

    def test_failure_line_names_the_defect(self):
        cfg = dict(_config())
        cfg["feeds"] = [f for f in cfg["feeds"] if f["id"] == FEED_ID]
        bad = (b"<?xml version='1.0'?><rss version='2.0'><channel>"
               b"<title>t</title><item><title>a &laquo;b&raquo;</title>"
               b"</item></channel></rss>")
        out = io.StringIO()
        with redirect_stdout(out):
            # One failing feed is every feed: inspect refuses the empty set.
            with self.assertRaises(RuntimeError):
                monitor.inspect(cfg, fetch=lambda url, limit: bad)
        text = out.getvalue()
        self.assertIn("reason=rss_xml_malformed", text)
        self.assertIn("entity=laquo", text)
        self.assertIn("line=", text)
        self.assertIn("bytes=%d" % len(bad), text)
        self.assertIn("same_on_retry=1", text)


if __name__ == "__main__":
    unittest.main()
