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
        self.assertNotIn("Al Masry Al Youm native news RSS", note)
        self.assertIn("خلل في صيغة RSS من جهة الناشر", note)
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
            CONFIG, [record("hapi", "failed", "something_new")])
        self.assertIn("تعذّر الوصول إليه", note)
        self.assertNotIn("something_new", note)

    def test_a_future_dated_item_says_so(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [record("hapi", "failed", "rss_original_item_future_date")])
        self.assertIn("تاريخ النشر لدى الناشر غير متوافق", note)
        self.assertNotIn("rss_original_item_future_date", note)

    def test_several_failures_stay_one_sentence(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [record("almasryalyoum", "failed", "rss_xml_malformed"),
                     record("hapi", "failed", "network_timeout"),
                     record("aawsat", "failed", "rss_xml_malformed")])
        self.assertIn("3 مصادر", note)
        self.assertIn("أولها المصري اليوم", note)
        self.assertEqual(note.count("."), 1)

    def test_the_source_is_named_in_arabic_not_by_its_internal_label(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [record("inp_official", "failed", "other")])
        self.assertIn("معهد التخطيط القومي", note)
        self.assertNotIn("National Planning Institute", note)

    def test_the_failure_code_from_the_interval_records_is_used(self):
        # discover_interval_news records the code as failure_code.
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [{"feed_id": "almasryalyoum", "status": "failed",
                      "failure_code": "rss_xml_malformed"}])
        self.assertIn("خلل في صيغة RSS من جهة الناشر", note)
        self.assertNotIn("تعذّر الوصول إليه", note)

    def test_an_http_5xx_reads_as_a_temporary_server_fault(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [record("hapi", "failed", "http_503")])
        self.assertIn("خلل مؤقت في خادم الناشر", note)


    def test_a_page_instead_of_a_feed_is_said_in_arabic(self):
        note = scheduled_rasd.unavailable_source_sentence(
            CONFIG, [{"feed_id": "almasryalyoum", "status": "failed",
                      "failure_code": "rss_xml_malformed",
                      "html_instead_of_feed": True}])
        self.assertIn("أعاد الموقع صفحة غير صالحة بدلًا من خلاصة الأخبار", note)
        self.assertNotIn("html_instead_of_feed", note)
        self.assertNotIn("html", note.lower())



if __name__ == "__main__":
    unittest.main()


class NoSilentGenericReason(unittest.TestCase):
    """A failure code that the fetcher can return must never read as the same
    empty phrase for unrelated faults. This is the guard for the 16:00 report,
    where fintechgate.net failed and the reader was told only that the source
    "could not be reached".
    """

    CODES = ("upstream_network_error", "feed_http_or_redirect_error",
             "feed_redirect_blocked", "http_301", "http_302", "http_303",
             "http_307", "http_308", "feed_endpoint_not_reviewed",
             "rss_size_limit_exceeded", "rss_gzip_decode_failed", "not_rss",
             "DTD_or_entity_forbidden", "rss_xml_malformed", "http_403",
             "http_429", "network_timeout", "http_500", "http_503", "other")

    def test_every_reachable_code_has_its_own_arabic_reason(self):
        generic = scheduled_rasd._reason_ar("a_code_that_does_not_exist")
        for code in self.CODES:
            with self.subTest(code=code):
                self.assertNotEqual(scheduled_rasd._reason_ar(code), generic)
