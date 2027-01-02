"""The private ledger records which source failed in which window.

Two things need that record and nothing else has it:
- the daily report, so its coverage note can name the missing source and say
  how often it was missing today, instead of the general hold line;
- the consecutive-failure guard, so a reviewed publisher-side fault is only
  excused while it is intermittent. A source that fails hour after hour is a
  real loss of coverage and keeps the partial label.

The record lives in the private delivery ledger because that is the only
durable store the hourly run already writes to. It is written per window, so a
re-run of the same hour cannot double count, and it is bounded to a week.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import delivery_bridge as db
import io
import scheduled_rasd
from contextlib import redirect_stdout

FIXTURE = Path("tests/fixtures/ledger_schema3_pre_item.json")


def schema3():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class UpgradeTests(unittest.TestCase):
    def test_a_real_schema3_ledger_still_validates(self):
        db.validate_ledger(schema3())

    def test_upgrading_keeps_every_entry_and_adds_an_empty_record(self):
        before = schema3()
        after = db.upgraded_ledger(before)
        self.assertEqual(db.HEALTH_SCHEMA_VERSION, after["schema_version"])
        self.assertEqual(before["entries"], after["entries"])
        self.assertEqual(before["approved_recipient_sha256"],
                         after["approved_recipient_sha256"])
        self.assertEqual({"days": {}}, after["source_health"])
        db.validate_ledger(after)

    def test_upgrading_twice_is_a_no_op(self):
        once = db.upgraded_ledger(schema3())
        self.assertEqual(once, db.upgraded_ledger(once))


class RecordTests(unittest.TestCase):
    def test_a_window_records_the_failing_feeds(self):
        state = db.upgraded_ledger(schema3())
        state = db.record_source_health(
            state, "2027-01-01", "07:00Z", {"almasryalyoum": "rss_xml_malformed"})
        self.assertEqual({"almasryalyoum": 1},
                         db.source_health_failures(state, "2027-01-01"))
        db.validate_ledger(state)

    def test_the_same_window_written_twice_does_not_double_count(self):
        state = db.upgraded_ledger(schema3())
        for _ in range(3):
            state = db.record_source_health(
                state, "2027-01-01", "07:00Z",
                {"almasryalyoum": "rss_xml_malformed"})
        self.assertEqual({"almasryalyoum": 1},
                         db.source_health_failures(state, "2027-01-01"))

    def test_a_clean_window_records_nothing_but_still_counts_as_a_run(self):
        state = db.upgraded_ledger(schema3())
        state = db.record_source_health(state, "2027-01-01", "08:00Z", {})
        self.assertEqual({}, db.source_health_failures(state, "2027-01-01"))
        self.assertEqual(1, db.source_health_runs(state, "2027-01-01"))

    def test_counts_are_per_feed_across_the_day(self):
        state = db.upgraded_ledger(schema3())
        state = db.record_source_health(
            state, "2027-01-01", "07:00Z", {"almasryalyoum": "rss_xml_malformed"})
        state = db.record_source_health(
            state, "2027-01-01", "09:00Z",
            {"almasryalyoum": "rss_xml_malformed",
             "inp_official": "http_unexpected_status"})
        self.assertEqual({"almasryalyoum": 2, "inp_official": 1},
                         db.source_health_failures(state, "2027-01-01"))
        # Two windows were recorded, whatever the number of failures.
        self.assertEqual(2, db.source_health_runs(state, "2027-01-01"))


class ConsecutiveFailureGuardTests(unittest.TestCase):
    def test_the_previous_window_is_visible(self):
        state = db.upgraded_ledger(schema3())
        state = db.record_source_health(
            state, "2027-01-01", "07:00Z", {"almasryalyoum": "rss_xml_malformed"})
        self.assertTrue(db.failed_in_previous_window(
            state, "2027-01-01", "08:00Z", "almasryalyoum"))
        self.assertFalse(db.failed_in_previous_window(
            state, "2027-01-01", "07:00Z", "almasryalyoum"))
        self.assertFalse(db.failed_in_previous_window(
            state, "2027-01-01", "08:00Z", "inp_official"))

    def test_the_guard_crosses_midnight(self):
        state = db.upgraded_ledger(schema3())
        state = db.record_source_health(
            state, "2027-01-01", "23:00Z", {"almasryalyoum": "rss_xml_malformed"})
        self.assertTrue(db.failed_in_previous_window(
            state, "2027-01-02", "00:00Z", "almasryalyoum"))


class VerdictTests(unittest.TestCase):
    """Only a first-or-second intermittent is excused, and it fails closed."""

    FEED = "bbcarabic"

    def state(self, windows: dict, days: dict | None = None) -> dict:
        state = db.upgraded_ledger(schema3())
        state["source_health"]["days"] = dict(windows)
        for day, feed_ids in (days or {}).items():
            for hour in range(0, 24):
                state["source_health"]["days"].setdefault(
                    day, {})["%02d:00Z" % hour] = {
                        feed: "network_timeout" for feed in feed_ids}
        return state

    def test_one_failed_window_before_this_one_is_excused(self):
        state = self.state({"2027-01-02": {"07:00Z": {self.FEED: "network_timeout"},
                                           "08:00Z": {}}})
        self.assertEqual("excused", db.source_failure_verdict(
            state, "2027-01-02", "08:00Z", self.FEED))

    def test_a_clean_previous_window_is_never_an_excuse(self):
        state = self.state({"2027-01-02": {"07:00Z": {}, "08:00Z": {}}})
        self.assertEqual("failed", db.source_failure_verdict(
            state, "2027-01-02", "08:00Z", self.FEED))

    def test_a_source_failing_now_is_never_excused(self):
        state = self.state({"2027-01-02": {"07:00Z": {self.FEED: "network_timeout"}}})
        self.assertEqual("failed", db.source_failure_verdict(
            state, "2027-01-02", "08:00Z", self.FEED, failed_now=True))

    def test_two_windows_in_a_row_is_still_intermittent(self):
        state = self.state({"2027-01-02": {"06:00Z": {self.FEED: "network_timeout"},
                                           "07:00Z": {self.FEED: "network_timeout"}}})
        self.assertEqual("excused", db.source_failure_verdict(
            state, "2027-01-02", "08:00Z", self.FEED))

    def test_three_windows_in_a_row_stops_being_excused(self):
        state = self.state({"2027-01-02": {"05:00Z": {self.FEED: "network_timeout"},
                                           "06:00Z": {self.FEED: "network_timeout"},
                                           "07:00Z": {self.FEED: "network_timeout"}}})
        self.assertEqual("failed", db.source_failure_verdict(
            state, "2027-01-02", "08:00Z", self.FEED))

    def test_the_streak_crosses_midnight(self):
        state = self.state({"2027-01-01": {"22:00Z": {self.FEED: "network_timeout"},
                                           "23:00Z": {self.FEED: "network_timeout"}},
                            "2027-01-02": {"00:00Z": {}}})
        self.assertEqual("excused", db.source_failure_verdict(
            state, "2027-01-02", "00:00Z", self.FEED))

    def test_the_third_day_in_a_row_is_a_coverage_hole(self):
        state = self.state(
            {"2027-01-02": {"07:00Z": {self.FEED: "network_timeout"}}},
            days={"2026-12-30": [self.FEED], "2026-12-31": [self.FEED],
                  "2027-01-01": [self.FEED]})
        self.assertEqual("failed", db.source_failure_verdict(
            state, "2027-01-02", "08:00Z", self.FEED))

    def test_one_earlier_day_still_excuses(self):
        state = self.state(
            {"2027-01-02": {"07:00Z": {self.FEED: "network_timeout"}}},
            days={"2027-01-01": [self.FEED]})
        self.assertEqual("excused", db.source_failure_verdict(
            state, "2027-01-02", "08:00Z", self.FEED))

    def test_a_malformed_window_fails_closed(self):
        state = self.state({"2027-01-02": {"07:00Z": {self.FEED: "network_timeout"}}})
        self.assertEqual("failed", db.source_failure_verdict(
            state, "2027-01-02", "8pm", self.FEED))

    def test_a_ledger_without_the_record_fails_closed(self):
        self.assertEqual("failed", db.source_failure_verdict(
            schema3(), "2027-01-02", "08:00Z", self.FEED))

    def test_an_unreadable_ledger_fails_closed(self):
        for broken in (None, "nonsense", {"source_health": "bad"},
                       {"source_health": {"days": "bad"}}):
            self.assertEqual("failed", db.source_failure_verdict(
                broken, "2027-01-02", "08:00Z", self.FEED))


class DayClauseTests(unittest.TestCase):
    """The daily names a source and its missed runs, and calls a hole a hole."""

    FEED = "aawsat"

    def state(self, windows: dict, days: dict | None = None) -> dict:
        state = db.upgraded_ledger(schema3())
        state["source_health"]["days"] = dict(windows)
        for day, feed_ids in (days or {}).items():
            state["source_health"]["days"].setdefault(day, {})["12:00Z"] = {
                feed: "rss_xml_malformed" for feed in feed_ids}
        return state

    def test_a_single_blip_is_not_a_hole(self):
        state = self.state({"2027-01-02": {
            "07:00Z": {}, "08:00Z": {self.FEED: "rss_xml_malformed"},
            "09:00Z": {}}})
        health = db.day_source_health(state, "2027-01-02")
        self.assertEqual(1, health[self.FEED]["missed"])
        self.assertEqual(3, health[self.FEED]["runs"])
        self.assertFalse(health[self.FEED]["hole"])
        self.assertEqual(["rss_xml_malformed"], health[self.FEED]["codes"])

    def test_two_adjacent_failed_windows_are_a_hole(self):
        state = self.state({"2027-01-02": {
            "08:00Z": {self.FEED: "rss_xml_malformed"},
            "09:00Z": {self.FEED: "rss_xml_malformed"}}})
        self.assertTrue(db.day_source_health(state, "2027-01-02")[self.FEED]["hole"])

    def test_a_third_day_in_a_row_is_a_hole_even_for_one_blip(self):
        state = self.state({"2027-01-02": {
            "07:00Z": {}, "08:00Z": {self.FEED: "rss_xml_malformed"}}},
            days={"2026-12-31": [self.FEED], "2027-01-01": [self.FEED]})
        self.assertTrue(db.day_source_health(state, "2027-01-02")[self.FEED]["hole"])

    def test_a_missing_record_says_nothing(self):
        self.assertEqual({}, db.day_source_health(schema3(), "2027-01-02"))
        self.assertEqual({}, db.day_source_health({"source_health": "bad"},
                                                  "2027-01-02"))
        self.assertEqual({}, db.day_source_health(self.state({}), "2 Jan"))

    def test_the_sentence_names_the_source_and_the_counts(self):
        import daily_report
        line = daily_report.source_health_line(
            self.FEED, {"missed": 2, "runs": 9, "codes": ["http_429"], "hole": True})
        self.assertIn("2", line)
        self.assertIn("9", line)
        self.assertIn("حد الطلبات", line)
        # aawsat has a certain short Arabic name, so the daily shows that.
        self.assertIn("الشرق الأوسط", line)
        self.assertNotIn(self.FEED, line)
        # A feed with no certain Arabic name is named by its id, never guessed.
        self.assertIn("techcrunch", daily_report.source_health_line(
            "techcrunch", {"missed": 1, "runs": 9, "codes": [], "hole": False}))
        known = daily_report.source_health_line(
            "hapi", {"missed": 1, "runs": 9, "codes": [], "hole": False})
        self.assertIn("حابي", known)
        self.assertNotIn("hapi", known)


class HoldVersusFaultTests(unittest.TestCase):
    """A hold we chose is never reported as a source that broke."""

    def test_a_supplement_hold_is_ours_not_the_publisher_s(self):
        import daily_report
        self.assertTrue(daily_report.is_hold(
            {"codes": ["rss_supplement_coverage_hold"]}))
        self.assertTrue(daily_report.is_hold(
            {"codes": ["rss_supplement_identity_conflict"]}))
        self.assertFalse(daily_report.is_hold({"codes": ["rss_xml_malformed"]}))
        self.assertFalse(daily_report.is_hold(
            {"codes": ["rss_supplement_coverage_hold", "http_429"]}))
        self.assertFalse(daily_report.is_hold({"codes": []}))

    def test_the_hold_line_does_not_say_the_source_was_unreachable(self):
        import daily_report
        line = daily_report.source_health_line(
            "almasryalyoum",
            {"missed": 2, "runs": 2, "codes": ["rss_supplement_coverage_hold"],
             "hole": True})
        self.assertIn("لم نُثبت تغطية الملحق", line)
        self.assertNotIn("تعذّر الوصول", line)
        self.assertIn("المصري اليوم", line)
        # The fact that the primary feed was fine travels in the line itself.
        self.assertIn("المصدر الأساسي كان متاحًا", line)
        self.assertTrue(daily_report.HOLD_LEAD.endswith(":"))

    def test_a_fault_line_still_says_unreachable(self):
        import daily_report
        line = daily_report.source_health_line(
            "aawsat", {"missed": 1, "runs": 9, "codes": ["rss_xml_malformed"],
                       "hole": True})
        self.assertIn("تعذّر الوصول", line)


class WriterTests(unittest.TestCase):
    """The hourly run records the window, and a write can never fail an hour."""

    class Ledger:
        def __init__(self, state=None, fail=False):
            self.state = state if state is not None else schema3()
            self.fail = fail
            self.written = None

        def read(self):
            if self.fail:
                raise RuntimeError("private_ledger_request_failed")
            return json.loads(json.dumps(self.state)), "sha"

        def write(self, state, sha):
            if self.fail:
                raise RuntimeError("private_ledger_request_failed")
            self.written = state

    def test_a_slot_is_recorded_at_hour_granularity(self):
        ledger = self.Ledger()
        ok = scheduled_rasd.persist_source_health(
            ledger, "2027-01-02T07:30Z",
            [{"feed_id": "bbcarabic", "status": "failed",
              "failure_code": "rss_original_item_identity_unverifiable"},
             {"feed_id": "hapi", "status": "ok"}])
        self.assertTrue(ok)
        self.assertEqual({"bbcarabic": 1},
                         db.source_health_failures(ledger.written, "2027-01-02"))
        self.assertEqual(
            {"bbcarabic": "rss_original_item_identity_unverifiable"},
            ledger.written["source_health"]["days"]["2027-01-02"]["07:00Z"])
        self.assertEqual(1, db.source_health_runs(ledger.written, "2027-01-02"))

    def test_a_clean_hour_is_still_recorded(self):
        ledger = self.Ledger()
        self.assertTrue(scheduled_rasd.persist_source_health(
            ledger, "2027-01-02T08:00Z", [{"feed_id": "hapi", "status": "ok"}]))
        self.assertEqual(1, db.source_health_runs(ledger.written, "2027-01-02"))
        self.assertEqual({}, db.source_health_failures(ledger.written, "2027-01-02"))

    def test_a_ledger_failure_never_fails_the_hour(self):
        ledger = self.Ledger(fail=True)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertFalse(scheduled_rasd.persist_source_health(
                ledger, "2027-01-02T09:00Z",
                [{"feed_id": "hapi", "status": "failed",
                  "failure_code": "network_timeout"}]))
        self.assertIn("RASD_SOURCE_HEALTH_WRITE_FAILED", out.getvalue())
        self.assertIsNone(ledger.written)

    def test_a_malformed_window_is_refused_without_raising(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertFalse(scheduled_rasd.persist_source_health(
                self.Ledger(), "7pm", []))
        self.assertIn("RASD_SOURCE_HEALTH_WRITE_FAILED", out.getvalue())


class BoundsTests(unittest.TestCase):
    def test_only_the_last_week_is_kept(self):
        state = db.upgraded_ledger(schema3())
        for day in range(1, 11):
            state = db.record_source_health(
                state, "2027-01-%02d" % day, "07:00Z",
                {"almasryalyoum": "rss_xml_malformed"})
        kept = sorted(state["source_health"]["days"])
        self.assertEqual(7, len(kept))
        self.assertEqual("2027-01-04", kept[0])
        self.assertEqual("2027-01-10", kept[-1])
        db.validate_ledger(state)

    def test_an_unreviewed_shape_is_refused(self):
        state = db.upgraded_ledger(schema3())
        with self.assertRaises(ValueError):
            db.record_source_health(state, "2027-01-01", "07:00Z",
                                    {"Not A Feed": "rss_xml_malformed"})
        with self.assertRaises(ValueError):
            db.record_source_health(state, "2027-01-01", "07:00Z",
                                    {"almasryalyoum": "made up code"})
        with self.assertRaises(ValueError):
            db.record_source_health(state, "2027-01-01", "7pm", {})


if __name__ == "__main__":
    unittest.main()
