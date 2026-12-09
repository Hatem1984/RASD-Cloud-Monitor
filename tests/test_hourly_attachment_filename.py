"""Hourly delivery names must differ per run and stay readable by the archive."""
import unittest
from datetime import datetime
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from daily_sent_consolidator import is_hourly_report_attachment
from report_pdf import attach_report_pair, delivered_filename

CAIRO = ZoneInfo("Africa/Cairo")
STEM = "RASD-News-With-Original-Screenshots"


class DeliveredFilenameTests(unittest.TestCase):
    def test_hourly_name_carries_the_cairo_date_and_hour(self):
        self.assertEqual(
            delivered_filename(STEM + ".docx",
                               now=datetime(2026, 12, 9, 12, 1, tzinfo=CAIRO)),
            STEM + "-2026-12-09-1201.docx")

    def test_other_reports_keep_their_own_name(self):
        self.assertEqual(delivered_filename("RASD-Daily-2026-12-08.docx"),
                         "RASD-Daily-2026-12-08.docx")

    def test_a_stamped_name_is_never_stamped_twice(self):
        once = delivered_filename(STEM + ".docx",
                                  now=datetime(2026, 12, 9, 12, 1, tzinfo=CAIRO))
        self.assertEqual(delivered_filename(
            once, now=datetime(2026, 12, 9, 13, 1, tzinfo=CAIRO)), once)

    def test_word_and_pdf_share_one_stamp(self):
        msg = EmailMessage()
        msg.set_content("offline")
        attach_report_pair(msg, b"word", STEM + ".docx",
                           prepared_pair=(b"word", b"%PDF-fixture"))
        names = [part.get_filename() for part in msg.iter_attachments()]
        self.assertEqual(len(names), 2)
        self.assertTrue(names[0].startswith(STEM + "-"))
        self.assertEqual(names[0][:-5], names[1][:-4])
        self.assertTrue(names[1].endswith(".pdf"))


class HourlyAttachmentMatchTests(unittest.TestCase):
    def part(self, name, subtype="vnd.openxmlformats-officedocument.wordprocessingml.document"):
        msg = EmailMessage()
        msg.set_content("offline")
        msg.add_attachment(b"word", maintype="application", subtype=subtype,
                           filename=name)
        return next(msg.iter_attachments())

    def test_stamped_and_archived_hourly_names_are_both_accepted(self):
        self.assertTrue(is_hourly_report_attachment(self.part(STEM + ".docx")))
        self.assertTrue(is_hourly_report_attachment(
            self.part(STEM + "-2026-12-09-1200.docx")))

    def test_other_attachments_are_not_mistaken_for_the_hourly_report(self):
        self.assertFalse(is_hourly_report_attachment(
            self.part("RASD-Daily-2026-12-08.docx")))
        self.assertFalse(is_hourly_report_attachment(
            self.part(STEM + "-2026-12-09-1200.pdf", subtype="pdf")))
        self.assertFalse(is_hourly_report_attachment(
            self.part(STEM + "-2026-12-09.docx")))


if __name__ == "__main__":
    unittest.main()
