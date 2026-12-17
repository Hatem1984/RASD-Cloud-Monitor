"""Offline: a transient private-ledger failure must not cost an hourly report.

On 17 Dec the 18:00 Cairo hour failed at the pre-SMTP reservation with
private_ledger_request_failed. Nothing had been sent, so the reservation is
now retried a bounded number of times, and a retry that finds the reservation
already durable does not write again. No network, no mail, no private state.
"""
import unittest
from unittest.mock import patch

import scheduled_rasd as worker
from monitor import article_id

URL = "https://www.shourouknews.example/news/view.aspx?cdate=17122026&id=abc"
URL2 = "https://alborsaanews.com/2026/12/17/2013999"
DAY = "2026-12-17"


def story(url, source="Al Shorouk native Economy RSS"):
    return {
        "id": article_id(url),
        "headline": "وزير التخطيط: خبر تجريبي للاختبار فقط",
        "publisher_excerpt": "نص تجريبي",
        "source": source,
        "url": url,
        "published_at_cairo": "2026-12-17 18:00 EET",
        "published_display_cairo": "١٧ ديسمبر ٢٠٢٦، الساعة ١٨:٠٠",
    }


class StubLedger:
    """Fails the first N writes, then records the state like GitHub would."""

    def __init__(self, fail_writes=1, land_anyway=False):
        self.state = {"schema_version": 2, "entries": {},
                      "approved_recipient_sha256": "0" * 64}
        self.fail_writes = fail_writes
        self.land_anyway = land_anyway
        self.writes = 0
        self.written = None

    def read(self):
        return self.state, "sha-%d" % self.writes

    def write(self, state, sha):
        self.writes += 1
        if self.land_anyway:
            self.state = state
        if self.writes <= self.fail_writes:
            raise RuntimeError("private_ledger_request_failed")
        self.state = state
        self.written = state


class ReserveRetry(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(worker, "LEDGER_RESERVE_BACKOFF_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_transient_failure_is_retried_and_reservation_lands(self):
        ledger = StubLedger(fail_writes=1)
        worker.reserve_stories(ledger, [story(URL)], DAY)
        self.assertEqual(ledger.writes, 2)
        entry = ledger.written["entries"][article_id(URL)]
        self.assertEqual(entry["status"], "reserved")
        self.assertEqual(entry["kind"], "interval_item")
        self.assertEqual(entry["news"]["id"], article_id(URL))

    def test_write_that_landed_despite_the_error_is_not_repeated(self):
        ledger = StubLedger(fail_writes=1, land_anyway=True)
        worker.reserve_stories(ledger, [story(URL)], DAY)
        self.assertEqual(ledger.writes, 1)
        self.assertEqual(ledger.state["entries"][article_id(URL)]["status"],
                         "reserved")

    def test_persistent_failure_still_raises_the_ledger_error(self):
        ledger = StubLedger(fail_writes=99)
        with self.assertRaises(RuntimeError) as raised:
            worker.reserve_stories(ledger, [story(URL)], DAY)
        self.assertEqual(str(raised.exception), "private_ledger_request_failed")
        self.assertEqual(ledger.writes, worker.LEDGER_RESERVE_ATTEMPTS)

    def test_already_recorded_story_is_still_refused(self):
        ledger = StubLedger(fail_writes=0)
        ledger.state["entries"][article_id(URL)] = {
            "status": "smtp_accepted", "kind": "interval_item",
            "reserved_at": "2026-12-17T16:00:00+00:00",
            "accepted_at": "2026-12-17T16:00:05+00:00",
            "message_id": "<rasd-" + "b" * 24 + "@gmail.com>"}
        with self.assertRaises(RuntimeError) as raised:
            worker.reserve_stories(ledger, [story(URL)], DAY)
        self.assertEqual(str(raised.exception), "news_already_reserved_or_sent")

    def test_two_stories_reserve_together(self):
        ledger = StubLedger(fail_writes=1)
        worker.reserve_stories(ledger, [story(URL), story(URL2)], DAY)
        self.assertEqual(len(ledger.written["entries"]), 2)
        for url in (URL, URL2):
            self.assertEqual(
                ledger.written["entries"][article_id(url)]["status"], "reserved")


if __name__ == "__main__":
    unittest.main()
