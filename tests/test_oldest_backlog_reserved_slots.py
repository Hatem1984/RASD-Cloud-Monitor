"""Backlog slots for the oldest waiting items, without touching freshness order."""
from __future__ import annotations

import unittest

from scheduled_rasd import RESERVED_OLDEST_SLOTS, select_delivery_batch


def story(index, source="src"):
    return {"id": "%024x" % index, "source": source,
            "published_at_cairo": "2026-12-24 %02d:00 EET" % (index % 24)}


class OldestBacklogReservedSlots(unittest.TestCase):
    def test_no_reservation_when_everything_fits(self):
        stories = [story(i) for i in range(5)]
        batch, rest, reserved = select_delivery_batch(stories, 15)
        self.assertEqual(len(batch), 5)
        self.assertEqual(rest, [])
        self.assertEqual(reserved, [])

    def test_backlog_gives_the_oldest_its_turn(self):
        stories = [story(i, "src%d" % i) for i in range(30)]
        batch, rest, reserved = select_delivery_batch(
            stories, 15, per_source_cap=5, reserved_oldest=RESERVED_OLDEST_SLOTS)
        self.assertEqual(len(batch), 15)
        self.assertEqual(len(rest), 15)
        self.assertEqual(len(reserved), RESERVED_OLDEST_SLOTS)
        # The reserved ids are the OLDEST waiting items: the tail of the queue.
        self.assertEqual(reserved, [stories[-1]["id"], stories[-2]["id"],
                                    stories[-3]["id"]])
        # Freshness still leads the remaining slots.
        self.assertEqual(batch[0]["id"], stories[0]["id"])
        self.assertEqual(len({row["id"] for row in batch}), 15)

    def test_reservation_never_exceeds_the_backlog(self):
        stories = [story(i, "src%d" % i) for i in range(16)]
        batch, rest, reserved = select_delivery_batch(
            stories, 15, per_source_cap=5, reserved_oldest=RESERVED_OLDEST_SLOTS)
        self.assertEqual(len(batch), 15)
        self.assertEqual(len(rest), 1)
        self.assertEqual(reserved, [stories[-1]["id"]])

    def test_publisher_cap_shapes_the_batch_but_still_fills_it(self):
        # The publisher cap is a preference, not a hard limit: a thin day still
        # fills the batch (existing behaviour, kept). Reserved slots must not
        # change that, and every reserved id must be in the delivered batch.
        stories = ([story(i, "one") for i in range(20)] +
                   [story(100 + i, "two") for i in range(20)])
        batch, rest, reserved = select_delivery_batch(
            stories, 15, per_source_cap=5, reserved_oldest=RESERVED_OLDEST_SLOTS)
        self.assertEqual(len(batch), 15)
        self.assertEqual(len(reserved), RESERVED_OLDEST_SLOTS)
        delivered = [row["id"] for row in batch]
        for article_id in reserved:
            self.assertIn(article_id, delivered)
        self.assertLessEqual(sum(1 for row in batch if row["source"] == "one"), 10)

    def test_rejects_invalid_reserved_slots(self):
        with self.assertRaises(ValueError):
            select_delivery_batch([story(1)], 15, reserved_oldest=-1)


if __name__ == "__main__":
    unittest.main()
