"""Offline: the hourly email says which source was unavailable and why.

Hatem should not have to open the Word file to learn what the partial-coverage
label means. One plain sentence, in Arabic, naming the source by its configured
name and the reason in plain words. No email is sent here.
"""
from __future__ import annotations

import unittest

import scheduled_rasd

CONFIG = {"feeds": [
    {"id": "almasryalyoum", "name": "المصري اليوم"},
    {"id": "hapi", "name": "حابي"},
    {"id": "aawsat", "name": "الشرق الأوسط"},
]}


def record(feed_id, status="ok", error_code=None):
    return {"feed_id": feed_id, "status": status, "error_code": error_code}


class EmailCoverageNote(unittest.TestCase):
    def test_a_healthy_hour_adds_nothing(self):
        self.assertEqual(
            scheduled_rasd.unavailable_source_sentence(
                CONFIG, [record("almasryalyoum"), record("hapi")]), "")

    def test_one_failure_names_the_source_and_the_reason(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [record("almasryalyoum", "failed", "rss_xml_malformed")])
        self.assertIn("المصري اليوم", note)
        self.assertIn("أرسل الناشر خللًا في صيغة RSS", note)
        self.assertNotIn("rss_xml_malformed", note)
        self.assertEqual(note.count("."), 1)

    def test_a_known_reason_maps_to_plain_arabic(self):
        for code, phrase in (("http_403", "رفض الناشر الوصول"),
                             ("http_429", "تقييد مؤقت من جوجل"),
                             ("network_timeout", "انتهت مهلة الاتصال")):
            with self.subTest(code=code):
                note = scheduled_rasd.unavailable_source_sentence(
                    CONFIG, [record("hapi", "failed", code)])
                self.assertIn(phrase, note)

    def test_an_unknown_reason_stays_generic(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [record("hapi", "failed", "rss_original_item_future_date")])
        self.assertIn("تعذّر الوصول إليه", note)
        self.assertNotIn("rss_original_item_future_date", note)

    def test_several_failures_stay_one_sentence(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [record("almasryalyoum", "failed", "rss_xml_malformed"),
                     record("hapi", "failed", "network_timeout"),
                     record("aawsat", "failed", "rss_xml_malformed")])
        self.assertIn("3 مصادر", note)
        self.assertIn("أولها المصري اليوم", note)
        self.assertEqual(note.count("."), 1)


if __name__ == "__main__":
    unittest.main()
