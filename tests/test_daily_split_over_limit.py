"""A day bigger than one bulletin arrives in labelled parts, never as nothing."""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import scheduled_rasd as rasd

DAY = "2026-12-24"


def story(index):
    return {"id": "%024x" % (index + 1),
            "headline": "خبر %d" % index,
            "source": "vetogate",
            "url": "https://www.vetogate.com/%d" % index,
            "publisher_excerpt": "",
            "published_at_cairo": "2026-12-24 %02d:%02d EET" % (8 + index // 60, index % 60),
            "published_display_cairo": "٢٤ ديسمبر ٢٠٢٦"}


class SplitParts(unittest.TestCase):
    def test_a_day_within_the_ceiling_is_one_part(self):
        self.assertEqual(len(rasd.split_rollup_parts([story(i) for i in range(60)])), 1)

    def test_a_day_over_the_ceiling_is_split_in_publish_order(self):
        parts = rasd.split_rollup_parts([story(i) for i in range(65)])
        self.assertEqual(len(parts), 2)
        self.assertEqual(sum(len(p) for p in parts), 65)
        self.assertTrue(all(len(p) <= 60 for p in parts))
        flat = [row["id"] for part in parts for row in part]
        self.assertEqual(len(flat), 65)
        self.assertEqual(len(set(flat)), 65)
        self.assertEqual(flat, sorted(flat, key=lambda i: (i,)))
        self.assertLess(parts[0][0]["published_at_cairo"],
                        parts[-1][-1]["published_at_cairo"])

    def test_an_invalid_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            rasd.split_rollup_parts([story(0)], None, limit=0)

    def test_a_sent_word_is_never_split_across_two_parts(self):
        state = {"entries": {}}
        news = [story(i) for i in range(65)]
        # Ten stories travelled together in one sent Word.
        for row in news[20:30]:
            state["entries"][row["id"]] = {"kind": "interval_item",
                                           "status": "smtp_accepted",
                                           "message_id": "<rasd-shared@gmail.com>"}
        parts = rasd.split_rollup_parts(news, state)
        holders = [i for i, part in enumerate(parts)
                   if any(r["id"] == news[20]["id"] for r in part)]
        self.assertEqual(len(holders), 1)
        ids = {r["id"] for r in parts[holders[0]]}
        self.assertTrue(all(row["id"] in ids for row in news[20:30]))


class PartKeysAndLabels(unittest.TestCase):
    def test_a_single_part_keeps_the_existing_ledger_key(self):
        self.assertEqual(rasd.rollup_part_key(DAY, 1, 1), rasd.digest_key("rollup:" + DAY))

    def test_each_part_gets_its_own_key(self):
        keys = {rasd.rollup_part_key(DAY, i, 2) for i in (1, 2)}
        self.assertEqual(len(keys), 2)
        self.assertNotIn(rasd.digest_key("rollup:" + DAY), keys)

    def test_the_title_names_the_part(self):
        title = rasd.rollup_part_title("٢٤ ديسمبر ٢٠٢٦", 1, 2)
        self.assertIn("الجزء الأول من 2", title)
        self.assertEqual(rasd.rollup_part_title("٢٤ ديسمبر ٢٠٢٦", 1, 1),
                         "رصد | التقرير المجمع للأخبار المرسلة | ٢٤ ديسمبر ٢٠٢٦")

    def test_the_first_line_explains_the_split_and_the_counts(self):
        line = rasd.rollup_split_body(2, 2, 5, 65)
        self.assertIn("أجزاء", line)
        self.assertIn("الجزء الثاني", line)
        self.assertIn("65", line)
        self.assertIn("لم يُحذف أي خبر", line)


class SendSplitRollup(unittest.TestCase):
    def _run(self, entries):
        ledger = MagicMock()
        ledger.reserve.return_value = "reserved"
        sent = []
        reserved = []
        def send(doc, **kwargs):
            sent.append(kwargs["subject"])
            return "<rasd-%s@gmail.com>" % kwargs["key"]
        ledger.reserve.side_effect = lambda key, recipient: (reserved.append(key), "reserved")[1]
        with (
            patch.object(rasd, "prepare_word", return_value=(Path("/tmp/x.docx"), [])),
            patch.object(rasd, "prepare_report_pair", return_value=(b"w", b"p")),
            patch.object(rasd, "send_one_word", side_effect=send),
        ):
            result = rasd.send_split_rollup(
                parts=rasd.split_rollup_parts([story(i) for i in range(65)]),
                day=DAY, config={"feeds": []}, output=Path("/tmp"),
                state={"entries": entries}, ledger=ledger, sender="s@example.com",
                recipient="r@example.com", password="x",
                day_label="٢٤ ديسمبر ٢٠٢٦", end_label="٢٤ ديسمبر ٢٠٢٦")
        return result, sent, reserved, ledger

    def test_two_parts_are_two_emails_with_two_reservations(self):
        result, sent, reserved, ledger = self._run({})
        self.assertEqual(len(sent), 2)
        self.assertEqual(len(reserved), 2)
        self.assertEqual(len(set(reserved)), 2)
        self.assertEqual(ledger.mark_smtp_accepted.call_count, 2)
        self.assertEqual(result["parts"], 2)
        self.assertEqual(result["items"], 65)
        self.assertEqual(result["parts_sent_this_run"], 2)
        self.assertIn("الجزء الأول من 2", sent[0])
        self.assertIn("الجزء الثاني من 2", sent[1])

    def test_a_part_already_sent_is_not_sent_again(self):
        first_key = rasd.rollup_part_key(DAY, 1, 2)
        result, sent, reserved, _ = self._run({first_key: {"status": "smtp_accepted"}})
        self.assertEqual(len(sent), 1)
        self.assertEqual(reserved, [rasd.rollup_part_key(DAY, 2, 2)])
        self.assertEqual(result["parts_sent_this_run"], 1)


if __name__ == "__main__":
    unittest.main()
