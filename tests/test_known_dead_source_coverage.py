"""A confirmed-dead origin must not stamp the whole report as partial coverage."""
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import scheduled_rasd
from known_dead_sources import KNOWN_DEAD_SOURCES, REVIEW_WINDOW, confirmed_dead
from scheduled_rasd import coverage_degraded, dead_source_note

# The confirmed-dead list is a dated review that expires by design, so these
# coverage assertions must not read the wall clock: they pin the predicate
# instead of depending on today's date falling inside a real entry's window.
DEAD_FEEDS = frozenset({"almessa"})


def pinned_dead(feed_id, **_ignored):
    return feed_id in DEAD_FEEDS


REVIEWED = date(2026, 12, 9)


class ConfirmedDeadTests(unittest.TestCase):
    """The mechanism is tested against a pinned entry, never live data."""

    def setUp(self):
        patcher = patch.dict(KNOWN_DEAD_SOURCES, {"almessa": REVIEWED})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reviewed_source_is_dead_inside_its_window(self):
        self.assertTrue(confirmed_dead("almessa", today=REVIEWED))
        self.assertTrue(confirmed_dead("almessa", today=REVIEWED + REVIEW_WINDOW))

    def test_review_expires_so_a_stale_list_cannot_hide_an_outage(self):
        self.assertFalse(confirmed_dead(
            "almessa", today=REVIEWED + REVIEW_WINDOW + timedelta(days=1)))

    def test_an_unreviewed_live_source_is_never_dead(self):
        with patch.dict(KNOWN_DEAD_SOURCES, {}, clear=True):
            self.assertFalse(confirmed_dead("almessa", today=REVIEWED))

    def test_unreviewed_or_unknown_ids_are_never_dead(self):
        self.assertFalse(confirmed_dead("shorouk", today=date(2026, 12, 9)))
        self.assertFalse(confirmed_dead("", today=date(2026, 12, 9)))
        self.assertFalse(confirmed_dead(None, today=date(2026, 12, 9)))


class CoverageDegradedTests(unittest.TestCase):
    def test_one_confirmed_dead_source_alone_does_not_degrade(self):
        records = [{"feed_id": "almessa", "status": "error"},
                   {"feed_id": "hapi", "status": "ok"}]
        with patch.object(scheduled_rasd, "confirmed_dead", pinned_dead):
            self.assertFalse(coverage_degraded(0, 0, records))

    def test_a_new_failure_still_degrades(self):
        with patch.object(scheduled_rasd, "confirmed_dead", pinned_dead):
            self.assertTrue(coverage_degraded(
                0, 0, [{"feed_id": "almessa", "status": "error"},
                       {"feed_id": "shorouk", "status": "error"}]))

    def test_a_rejected_capture_still_degrades(self):
        with patch.object(scheduled_rasd, "confirmed_dead", pinned_dead):
            self.assertTrue(coverage_degraded(
                1, 0, [{"feed_id": "almessa", "status": "error"}]))

    def test_pending_approved_news_still_degrades(self):
        self.assertTrue(coverage_degraded(0, 2, [{"feed_id": "hapi", "status": "ok"}]))

    def test_the_dead_source_is_still_named_in_the_body(self):
        with patch.object(scheduled_rasd, "confirmed_dead", pinned_dead):
            note = dead_source_note([{"feed_id": "almessa", "status": "error"},
                                     {"feed_id": "hapi", "status": "ok"}])
        self.assertIn("almessa", note)
        self.assertEqual(dead_source_note([{"feed_id": "hapi", "status": "ok"}]), "")


if __name__ == "__main__":
    unittest.main()
