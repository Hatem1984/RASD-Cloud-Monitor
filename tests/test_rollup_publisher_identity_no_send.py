"""Offline: a delivered item must survive rollup re-validation.

Owner decision 2026-12-15: the 22:00 composite re-validates every item it
consolidates. A Google-discovered story stores the publisher's own name in
`source` and, before this change, no `feed_id`, so no config feed matched it
and the whole composite aborted with unapproved_news_publisher. It is
re-accepted ONLY when its host is an approved publisher, which is the same
check the discovery path already applies before delivery. No network, no
mail, no private state.
"""
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import scheduled_rasd as worker
from monitor import article_id

GOOGLE_ITEM_URL = "https://almalnews.com/2153736/%D9%88%D8%B2%D9%8A%D8%B1"
UNAPPROVED_URL = "https://not-a-reviewed-publisher.example/story/1"
CONFIG = {"feeds": []}


def story(url):
    return {
        "id": article_id(url),
        "headline": "وزير التخطيط: خبر تجريبي للاختبار فقط",
        "publisher_excerpt": "نص تجريبي",
        "source": "جريدة المال",
        "url": url,
        "published_at_cairo": "2026-12-14 12:21 EET",
        "published_display_cairo": "١٤ ديسمبر ٢٠٢٦، الساعة ١٢:٢١",
        "feed_id": "gnews_planning_ministry",
        "publisher": "almalnews",
    }


class RollupPublisherIdentity(unittest.TestCase):
    def test_google_discovered_item_without_matching_feed_is_accepted(self):
        worker.validate_story(story(GOOGLE_ITEM_URL), CONFIG)

    def test_unapproved_host_is_still_rejected(self):
        with self.assertRaises(ValueError):
            worker.validate_story(story(UNAPPROVED_URL), CONFIG)

    def test_incomplete_item_is_still_rejected(self):
        broken = story(GOOGLE_ITEM_URL)
        broken["headline"] = ""
        with self.assertRaises(ValueError):
            worker.validate_story(broken, CONFIG)

    def test_stored_item_keeps_feed_identity(self):
        class Ledger:
            def __init__(self):
                self.state = {"schema_version": 2, "entries": {},
                              "approved_recipient_sha256": "0" * 64}
                self.written = None

            def read(self):
                return self.state, "sha-before"

            def write(self, state, sha):
                self.written = state

        ledger = Ledger()
        worker.reserve_stories(ledger, [story(GOOGLE_ITEM_URL)], "2026-12-14")
        stored = ledger.written["entries"][article_id(GOOGLE_ITEM_URL)]["news"]
        self.assertEqual(stored["feed_id"], "gnews_planning_ministry")
        self.assertEqual(stored["publisher"], "almalnews")


class FailureDiagnostics(unittest.TestCase):
    def test_diagnostics_name_type_message_frames_and_phases(self):
        worker.PHASE_BREADCRUMBS.clear()
        worker.phase_marker("credentials_and_ledger_ready")
        worker.phase_marker("rollup_start")
        try:
            raise RuntimeError("unapproved_news_publisher")
        except RuntimeError as error:
            text = worker.failure_diagnostics(error)
        self.assertIn("RASD_FAILURE_TYPE=RuntimeError", text)
        self.assertIn("RASD_FAILURE_MESSAGE=unapproved_news_publisher", text)
        self.assertIn("rollup_start", text)
        self.assertIn("RASD_FAILURE_FRAME=", text)
        worker.PHASE_BREADCRUMBS.clear()

    def test_secret_values_are_scrubbed_and_summary_is_written(self):
        worker.PHASE_BREADCRUMBS.clear()
        with patch.dict(os.environ, {"RASD_GMAIL_APP_PASSWORD": "abcd efgh ijkl"}):
            try:
                raise RuntimeError("login failed for abcd efgh ijkl")
            except RuntimeError as error:
                text = worker.failure_diagnostics(error)
        self.assertNotIn("abcd efgh ijkl", text)
        self.assertIn("<redacted>", text)

    def test_main_mirrors_diagnostics_into_run_summary(self):
        worker.PHASE_BREADCRUMBS.clear()
        with patch.object(worker, "run_scheduled",
                          side_effect=RuntimeError("daily_rollup_ledger_status_invalid")):
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": "/tmp/rasd-summary-test.md"}):
                with redirect_stdout(io.StringIO()) as out:
                    with self.assertRaises(SystemExit):
                        with patch("sys.argv", ["scheduled_rasd.py", "--mode", "rollup"]):
                            worker.main()
        self.assertIn("RASD_SCHEDULED_HOLD_REASON=other_held_failure", out.getvalue())
        self.assertIn("RASD_FAILURE_TYPE=RuntimeError", out.getvalue())
        with open("/tmp/rasd-summary-test.md", encoding="utf-8") as handle:
            written = handle.read()
        self.assertIn("### RASD scheduled failure", written)
        self.assertIn("RASD_FAILURE_TYPE=RuntimeError", written)
        os.unlink("/tmp/rasd-summary-test.md")


if __name__ == "__main__":
    unittest.main()
