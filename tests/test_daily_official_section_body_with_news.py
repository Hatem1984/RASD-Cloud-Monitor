"""The daily body must mention the ministry section on a day with news too.

On 26 December the daily carried the restored ministry section and six press
items, and the body said nothing about it: the note sat inside a condition that
only held when there was a status notice or a held section. A day with news has
neither, so the reader was never told the section existed.
"""
import unittest

import scheduled_rasd as worker


class OfficialNoteGate(unittest.TestCase):
    def test_a_normal_section_is_announced_when_there_is_no_status_notice(self):
        for status in ("VERIFIED_FIRST_PAGE", "NO_VERIFIED_DATE_MATCH_FIRST_PAGE",
                       "HOLD", "HOLD_BASE_REPORT_PRESERVED"):
            self.assertTrue(worker.official_note_required(None, status),
                            msg=status)

    def test_an_unenabled_section_stays_silent(self):
        self.assertFalse(worker.official_note_required(None, "NOT_ENABLED"))

    def test_a_status_notice_still_produces_its_own_body(self):
        self.assertTrue(worker.official_note_required("notice", "NOT_ENABLED"))

    def test_each_state_keeps_its_own_sentence(self):
        self.assertIn("قسمًا مستقلًا",
                      worker.official_section_note("VERIFIED_FIRST_PAGE"))
        self.assertIn("لم يثبت تطابق تاريخ",
                      worker.official_section_note(
                          "NO_VERIFIED_DATE_MATCH_FIRST_PAGE"))
        self.assertIn("معلق", worker.official_section_note("HOLD"))
        self.assertIn("حُفظ التقرير الصحفي الأساسي",
                      worker.official_section_note(
                          "HOLD_BASE_REPORT_PRESERVED", "سبب"))
        self.assertEqual(worker.official_section_note("NOT_ENABLED"), "")


if __name__ == "__main__":
    unittest.main()
