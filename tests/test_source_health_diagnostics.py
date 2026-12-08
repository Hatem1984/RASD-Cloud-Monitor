"""A failing source-health observation must say what failed, and only that.

Six of the last forty scheduled observations failed with an artifact that
carried no per-source rows and no reason, so the failure notification was
undiagnosable. These tests lock the bounded reason code, the redaction, and
the single retry that stops one transient network blip becoming a HOLD.
"""
from __future__ import annotations

import json
import types
import unittest
from unittest.mock import Mock, patch

from gate69_source_health_readonly import (
    ProbeStageError, failure_report, public_live_probe,
)

SETTINGS = {"feeds": [{"id": "hapi"}, {"id": "almasryalyoum"}],
            "keywords": ["وزارة التخطيط", "وزير التخطيط",
                         "وزيرة التخطيط", "التخطيط والتنمية الاقتصادية"]}
HEALTHY = {"sources": [
    {"feed_id": "hapi", "status": "ok", "verified_links": 3},
    {"feed_id": "almasryalyoum", "status": "ok", "verified_links": 4}],
    "matched_public_articles": []}


def playwright_modules(player):
    pkg = types.ModuleType("playwright")
    pkg.__path__ = []
    api = types.ModuleType("playwright.sync_api")
    api.sync_playwright = Mock(return_value=player)
    return {"playwright": pkg, "playwright.sync_api": api}


class SourceHealthDiagnosticsTests(unittest.TestCase):
    def test_failure_report_names_the_stage_and_stays_redacted(self):
        report = failure_report("rss_inspection_failed")
        self.assertEqual(report["status"], "HOLD_ORIGINAL_SOURCE_HEALTH")
        self.assertEqual(report["probe_failure"], "rss_inspection_failed")
        for key in ("report_created", "email_sent", "r2_used",
                    "scheduler_enabled", "production_approved"):
            self.assertIs(report[key], False)

    def test_unknown_reason_code_is_rejected(self):
        for bad in ("publisher_broke", "", None, "rss_inspection_failed "):
            with self.subTest(code=bad), self.assertRaises(ValueError):
                failure_report(bad)
            with self.subTest(code=bad), self.assertRaises(ValueError):
                ProbeStageError(bad)

    def test_inspection_failure_is_bounded_and_not_forwarded(self):
        player = Mock()
        with patch.dict("sys.modules", playwright_modules(player)), \
                patch("pathlib.Path.read_text",
                      return_value=json.dumps(SETTINGS)), \
                patch("gate69_source_health_readonly.inspect",
                      side_effect=RuntimeError(
                          "SENSITIVE publisher text https://secret.example/1")):
            with self.assertRaises(ProbeStageError) as raised:
                public_live_probe()
        self.assertEqual(raised.exception.code, "rss_inspection_failed")
        self.assertNotIn("SENSITIVE", str(raised.exception))
        self.assertNotIn("secret.example", str(raised.exception))

    def test_one_transient_official_discovery_error_is_retried(self):
        official = Mock()
        official.request.new_context.return_value = Mock()
        player = Mock()
        player.__enter__ = Mock(return_value=Mock(request=official.request))
        player.__exit__ = Mock(return_value=False)
        with patch.dict("sys.modules", playwright_modules(player)), \
                patch("pathlib.Path.read_text",
                      return_value=json.dumps(SETTINGS)), \
                patch("gate69_source_health_readonly.inspect",
                      return_value=HEALTHY), \
                patch("gate69_source_health_readonly.time.sleep"), \
                patch("gate69_source_health_readonly.discover_official_newslist",
                      side_effect=[RuntimeError("transient blip"),
                                   ["https://mped.gov.eg/singlenews?id=1&lang=ar"]]) as discover:
            result = public_live_probe()
        self.assertEqual(discover.call_count, 2)
        self.assertTrue(result["all_sources_healthy"])
        self.assertEqual(result["status"],
                         "ALL_3_ORIGINAL_SOURCES_HEALTHY_QA_ONLY")

    def test_two_failures_still_hold_without_inventing_health(self):
        official = Mock()
        official.request.new_context.return_value = Mock()
        player = Mock()
        player.__enter__ = Mock(return_value=Mock(request=official.request))
        player.__exit__ = Mock(return_value=False)
        with patch.dict("sys.modules", playwright_modules(player)), \
                patch("pathlib.Path.read_text",
                      return_value=json.dumps(SETTINGS)), \
                patch("gate69_source_health_readonly.inspect",
                      return_value=HEALTHY), \
                patch("gate69_source_health_readonly.time.sleep"), \
                patch("gate69_source_health_readonly.discover_official_newslist",
                      side_effect=RuntimeError("still down")):
            result = public_live_probe()
        self.assertEqual(result["status"], "HOLD_ORIGINAL_SOURCE_HEALTH")
        self.assertFalse(result["all_sources_healthy"])
        official_row = [r for r in result["sources"] if r["id"] == "mped-official"][0]
        self.assertFalse(official_row["ok"])


if __name__ == "__main__":
    unittest.main()
