"""A confirmed-dead origin must not stamp the whole report as partial coverage."""
import unittest
from datetime import date, timedelta

from known_dead_sources import KNOWN_DEAD_SOURCES, REVIEW_WINDOW, confirmed_dead
from scheduled_rasd import coverage_degraded, dead_source_note


class ConfirmedDeadTests(unittest.TestCase):
    def test_reviewed_source_is_dead_inside_its_window(self):
        stamp = KNOWN_DEAD_SOURCES["almessa"]
        self.assertTrue(confirmed_dead("almessa", today=stamp))
        self.assertTrue(confirmed_dead("almessa", today=stamp + REVIEW_WINDOW))

    def test_review_expires_so_a_stale_list_cannot_hide_an_outage(self):
        stamp = KNOWN_DEAD_SOURCES["almessa"]
        self.assertFalse(confirmed_dead("almessa",
                                        today=stamp + REVIEW_WINDOW + timedelta(days=1)))

    def test_unreviewed_or_unknown_ids_are_never_dead(self):
        self.assertFalse(confirmed_dead("shorouk", today=date(2026, 12, 9)))
        self.assertFalse(confirmed_dead("", today=date(2026, 12, 9)))
        self.assertFalse(confirmed_dead(None, today=date(2026, 12, 9)))


class CoverageDegradedTests(unittest.TestCase):
    def test_one_confirmed_dead_source_alone_does_not_degrade(self):
        records = [{"feed_id": "almessa", "status": "error"},
                   {"feed_id": "hapi", "status": "ok"}]
        self.assertFalse(coverage_degraded(0, 0, records))

    def test_a_new_failure_still_degrades(self):
        self.assertTrue(coverage_degraded(
            0, 0, [{"feed_id": "almessa", "status": "error"},
                   {"feed_id": "shorouk", "status": "error"}]))

    def test_a_rejected_capture_still_degrades(self):
        self.assertTrue(coverage_degraded(
            1, 0, [{"feed_id": "almessa", "status": "error"}]))

    def test_pending_approved_news_still_degrades(self):
        self.assertTrue(coverage_degraded(0, 2, [{"feed_id": "hapi", "status": "ok"}]))

    def test_the_dead_source_is_still_named_in_the_body(self):
        note = dead_source_note([{"feed_id": "almessa", "status": "error"},
                                 {"feed_id": "hapi", "status": "ok"}])
        self.assertIn("almessa", note)
        self.assertEqual(dead_source_note([{"feed_id": "hapi", "status": "ok"}]), "")


if __name__ == "__main__":
    unittest.main()
