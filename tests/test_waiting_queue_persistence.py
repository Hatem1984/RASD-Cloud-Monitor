"""The waiting set survives the hour and every lost story is counted."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from daily_report import CAIRO
from delivery_bridge import empty_queue, upgraded_ledger, validate_ledger
from scheduled_rasd import (carried_waiting_items, plan_queue_persistence,
                            persist_waiting_queue)

NOW = datetime(2026, 12, 24, 14, 30, tzinfo=timezone.utc)
DIGEST = "a" * 64


def entry(status="reserved"):
    return {"status": status, "reserved_at": "2026-12-24T11:00:00+00:00"}


def ledger_state(version=2, queue=None):
    state = {"schema_version": version, "approved_recipient_sha256": DIGEST,
             "entries": {}}
    if version == 3:
        state["queue"] = queue or empty_queue()
    return state


def item(article_id, published, source="vetogate"):
    return {"id": article_id, "published_at_cairo": published, "source": source}


class QueuePlan(unittest.TestCase):
    def test_waiting_items_are_kept_with_their_first_seen_time(self):
        backlog = [item("0" * 23 + "1", "2026-12-24 13:10 EET")]
        previous = {"0" * 23 + "1": {"published_at": "2026-12-24 13:10 EET",
                                     "source": "vetogate",
                                     "first_seen": "2026-12-24T10:00:00+00:00"}}
        waiting, lost = plan_queue_persistence(backlog, previous, set(), NOW, 6)
        self.assertEqual(list(waiting), ["0" * 23 + "1"])
        self.assertEqual(waiting["0" * 23 + "1"]["first_seen"],
                         "2026-12-24T10:00:00+00:00")
        self.assertEqual(lost, [])

    def test_an_item_that_vanishes_from_the_feeds_is_counted(self):
        previous = {"0" * 23 + "2": {"published_at": "2026-12-24 14:05 EET",
                                     "source": "alborsa",
                                     "first_seen": "2026-12-24T12:05:00+00:00"}}
        waiting, lost = plan_queue_persistence([], previous, set(), NOW, 6)
        self.assertEqual(waiting, {})
        self.assertEqual(len(lost), 1)
        self.assertEqual(lost[0]["reason"], "vanished_from_feed")
        self.assertEqual(lost[0]["day"], "2026-12-24")
        self.assertEqual(lost[0]["source"], "alborsa")

    def test_an_item_that_ages_past_the_window_is_expired_not_vanished(self):
        previous = {"0" * 23 + "3": {"published_at": "2026-12-24 06:00 EET",
                                     "source": "vetogate",
                                     "first_seen": "2026-12-24T04:00:00+00:00"}}
        _, lost = plan_queue_persistence([], previous, set(), NOW, 6)
        self.assertEqual(lost[0]["reason"], "expired_before_delivery")

    def test_a_delivered_item_is_never_counted_as_lost(self):
        key = "0" * 23 + "4"
        previous = {key: {"published_at": "2026-12-24 14:00 EET",
                          "source": "vetogate",
                          "first_seen": "2026-12-24T12:00:00+00:00"}}
        _, lost = plan_queue_persistence([], previous, {key}, NOW, 6)
        self.assertEqual(lost, [])


class LedgerSchema(unittest.TestCase):
    def test_a_schema_two_ledger_is_still_valid_and_upgrades_cleanly(self):
        state = ledger_state(version=2)
        self.assertIs(validate_ledger(state), state)
        upgraded = upgraded_ledger(state)
        # Schema 4 adds the per-window source-health record on top of the queue.
        self.assertEqual(upgraded["schema_version"], 4)
        self.assertEqual(upgraded["queue"], empty_queue())
        self.assertEqual(upgraded["source_health"], {"days": {}})
        validate_ledger(upgraded)

    def test_a_schema_three_ledger_keeps_its_queue_and_gains_the_record(self):
        state = ledger_state(version=3)
        upgraded = upgraded_ledger(state)
        self.assertEqual(upgraded["schema_version"], 4)
        self.assertEqual(upgraded["queue"], state["queue"])
        self.assertEqual(upgraded["source_health"], {"days": {}})
        validate_ledger(upgraded)

    def test_a_schema_three_ledger_needs_its_queue(self):
        validate_ledger(ledger_state(version=3))
        broken = ledger_state(version=3)
        broken["queue"] = {"waiting": {}}
        with self.assertRaises(ValueError):
            validate_ledger(broken)

    def test_a_malformed_loss_row_is_rejected(self):
        state = ledger_state(version=3)
        state["queue"]["lost"]["recent"] = [{"id": "0" * 24, "day": "2026-12-24",
                                             "reason": "because", "published_at": "x",
                                             "source": "y"}]
        with self.assertRaises(ValueError):
            validate_ledger(state)


class FakeLedger:
    def __init__(self, state=None, fail=False):
        self.state = state or ledger_state(version=2)
        self.fail = fail
        self.recorded = None

    def read(self):
        return self.state, "sha-old"

    def record_queue(self, waiting, lost_events, day):
        if self.fail:
            raise RuntimeError("private_ledger_commit_not_visible")
        self.recorded = (waiting, lost_events, day)
        queue = empty_queue()
        queue["waiting"] = waiting
        for row in lost_events:
            queue["lost"]["count"] += 1
            queue["lost"]["by_day"][day] = queue["lost"]["by_day"].get(day, 0) + 1
            queue["lost"]["recent"].append(row)
        return queue


class PersistQueue(unittest.TestCase):
    def test_the_queue_is_written_with_the_loss_count(self):
        previous = {"0" * 23 + "5": {"published_at": "2026-12-24 13:00 EET",
                                     "source": "vetogate",
                                     "first_seen": "2026-12-24T11:00:00+00:00",
                                     "item": {"id": "0" * 23 + "5",
                                              "url": "https://www.vetogate.com/x",
                                              "headline": "h", "source": "vetogate",
                                              "published_at_cairo": "2026-12-24 13:00 EET",
                                              "published_display_cairo": "d"}}}
        state = ledger_state(version=3)
        state["queue"]["waiting"] = previous
        ledger = FakeLedger(state)
        backlog = [item("0" * 23 + "6", "2026-12-24 14:20 EET")]
        queue = persist_waiting_queue(ledger, backlog, set(), NOW,
                                      {"delivery_max_age_hours": 6})
        self.assertIsNotNone(queue)
        self.assertEqual(len(queue["waiting"]), 1)
        self.assertEqual(queue["lost"]["count"], 1)
        self.assertEqual(ledger.recorded[2], "2026-12-24")

    def test_a_ledger_failure_never_blocks_delivery(self):
        ledger = FakeLedger(fail=True)
        queue = persist_waiting_queue(ledger, [], set(), NOW,
                                      {"delivery_max_age_hours": 6})
        self.assertIsNone(queue)


def queue_row(article_id, published):
    return {"published_at": published, "source": "vetogate",
            "first_seen": "2026-12-24T11:00:00+00:00",
            "item": {"id": article_id, "url": "https://www.vetogate.com/" + article_id,
                     "headline": "h", "source": "vetogate",
                     "published_at_cairo": published,
                     "published_display_cairo": "24 December 2026"}}


class CarriedWaitingItems(unittest.TestCase):
    """A story that scrolls off its feed is still deliverable, not lost."""

    def test_a_still_fresh_undelivered_item_is_carried_back(self):
        key = "0" * 23 + "7"
        carried = carried_waiting_items({key: queue_row(key, "2026-12-24 14:00 EET")},
                                        {}, NOW, 6)
        self.assertEqual([row["id"] for row in carried], [key])

    def test_a_delivered_item_is_not_carried(self):
        key = "0" * 23 + "8"
        carried = carried_waiting_items(
            {key: queue_row(key, "2026-12-24 14:00 EET")},
            {key: entry("smtp_accepted")}, NOW, 6)
        self.assertEqual(carried, [])

    def test_an_item_past_the_window_is_not_carried(self):
        key = "0" * 23 + "9"
        carried = carried_waiting_items({key: queue_row(key, "2026-12-24 06:00 EET")},
                                        {}, NOW, 6)
        self.assertEqual(carried, [])

    def test_a_row_without_the_stored_item_is_skipped(self):
        carried = carried_waiting_items({"0" * 23 + "a": {"published_at": "x"}},
                                        {}, NOW, 6)
        self.assertEqual(carried, [])


if __name__ == "__main__":
    unittest.main()
