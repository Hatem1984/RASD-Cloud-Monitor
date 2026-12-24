"""Gate 11's dry-run summary must be parsed by content, not by position.

The dry run prints source-failure warnings to stdout before the JSON summary,
so the step that reads the summary used to fail with a JSON decode error
whenever any feed was degraded. This pins the workflow to picking the JSON line
instead of line 0.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github/workflows/gate11-ci.yml"


class Gate11SummaryParse(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_the_summary_is_not_read_from_line_zero(self):
        self.assertNotIn("json.loads(lines[0])", self.text)

    def test_the_summary_is_picked_by_content(self):
        self.assertIn('line.lstrip().startswith("{")', self.text)

    def test_a_warning_before_the_json_still_parses(self):
        # The same selection the workflow now uses, over a real log shape.
        lines = [
            "Warning: RASD_SOURCE_FAILED feed=almasryalyoum reason=rss_xml_malformed",
            '{"mode": "dry_run", "coverage_status": "degraded"}',
            "Warning: RASD news source coverage degraded; inspect source_health counts",
        ]
        result = json.loads(next(
            line for line in lines if line.lstrip().startswith("{")))
        self.assertEqual(result["coverage_status"], "degraded")


if __name__ == "__main__":
    unittest.main()
