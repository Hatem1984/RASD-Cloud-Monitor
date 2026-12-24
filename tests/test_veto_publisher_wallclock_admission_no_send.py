"""Veto publisher wall clock: Cairo local time labelled GMT, resolved by zone.

Live evidence (2026-12-08, 15:13 UTC): items created while the feed was being
fetched carried ``17:11-17:13 GMT`` in the same response whose HTTP ``Date``
header read ``15:13:05 GMT``, i.e. the wall clock is the Cairo local time at
publication. Eight of eight sampled articles repeated that same wall clock in
the page's own ``article:published_time`` meta, while the page JSON-LD was a
further hour behind true UTC. The feed is therefore read as publisher wall
clock in Africa/Cairo, never as GMT, and every fail-closed date rule still
applies to the converted value.
"""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from monitor import inspect, parse_rss
from publisher_wallclock import wallclock_pubdate

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "sources_newsroom_active.json").read_text(encoding="utf-8"))
FEED = next(x for x in CFG["feeds"] if x["id"] == "vetogate")
OTHER = next(x for x in CFG["feeds"] if x["id"] == "elbalad")
TERM = ["Ministry of Planning"]
NOW = datetime(2026, 12, 8, 15, 13, tzinfo=timezone.utc)
WALL = "Tue, 08 Dec 2026 17:13:05 GMT"


def rss(feed, title="Ministry of Planning", stamp=WALL):
    return (
        f'<rss><channel><item><title>{title}</title>'
        f'<link>https://{feed["allowed_article_hosts"][0]}/5787084</link>'
        f"<pubDate>{stamp}</pubDate></item></channel></rss>"
    ).encode()


class PublisherWallclockConfig(unittest.TestCase):
    def test_production_scope_declares_the_zone_instead_of_holding_the_feed(self):
        self.assertEqual(len(CFG["feeds"]), 32)
        self.assertEqual(FEED["rss_wallclock_timezone"], "Africa/Cairo")
        self.assertNotIn("publication_date_conflict_hold", FEED)
        self.assertEqual([x["id"] for x in CFG["feeds"]
                          if x.get("publication_date_conflict_hold")], [])
        self.assertEqual([x["id"] for x in CFG["feeds"]
                          if x.get("rss_wallclock_timezone")],
                         ["vetogate", "fintechgate"])


class WallclockConversion(unittest.TestCase):
    def test_winter_wall_clock_is_cairo_standard_time(self):
        stamp, canonical = wallclock_pubdate(WALL, "Africa/Cairo")
        self.assertEqual(stamp, datetime(2026, 12, 8, 15, 13, 5, tzinfo=timezone.utc))
        self.assertEqual(canonical, "Tue, 08 Dec 2026 15:13:05 +0000")

    def test_summer_wall_clock_follows_publisher_dst_not_a_fixed_offset(self):
        # Cairo is UTC+03:00 in July: the same wall clock is one hour earlier in UTC.
        stamp, _ = wallclock_pubdate("Wed, 01 Jul 2026 12:00:00 GMT", "Africa/Cairo")
        self.assertEqual(stamp, datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc))

    def test_unusable_values_are_refused_not_guessed(self):
        for raw, zone in ((WALL, ""), (WALL, "Not/AZone"), ("unknown", "Africa/Cairo"),
                          ("Tue, 08 Dec 2026 17:13:05", "Africa/Cairo"), ("", "Africa/Cairo"),
                          (None, "Africa/Cairo")):
            with self.subTest(raw=raw, zone=zone):
                self.assertIsNone(wallclock_pubdate(raw, zone))


class WallclockAdmission(unittest.TestCase):
    def test_relevant_wallclock_item_is_admitted_at_the_converted_utc_time(self):
        count, rows = parse_rss(rss(FEED), FEED, TERM, NOW, require_complete_items=True)
        self.assertEqual(count, 1)
        self.assertEqual(rows[0]["published"], "Tue, 08 Dec 2026 15:13:05 +0000")

    def test_genuinely_future_item_still_fails_closed(self):
        # 20:00 Cairo wall clock is 18:00 UTC, still two hours after the run.
        with self.assertRaisesRegex(ValueError, "rss_original_item_future_date"):
            parse_rss(rss(FEED, stamp="Tue, 08 Dec 2026 20:00:00 GMT"), FEED, TERM, NOW,
                      require_complete_items=True)

    def test_unparseable_date_still_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "rss_original_item_date_unverifiable"):
            parse_rss(rss(FEED, stamp="unknown"), FEED, TERM, NOW,
                      require_complete_items=True)

    def test_item_outside_the_recency_window_is_not_admitted(self):
        # Eligible in the feed, but older than the 72 hour window: no row.
        count, rows = parse_rss(rss(FEED, stamp="Tue, 01 Dec 2026 17:13:05 GMT"), FEED,
                                TERM, NOW, require_complete_items=True)
        self.assertEqual((count, rows), (1, []))

    def test_undeclared_feed_keeps_the_strict_gmt_reading(self):
        with self.assertRaisesRegex(ValueError, "rss_original_item_future_date"):
            parse_rss(rss(OTHER), OTHER, TERM, NOW, require_complete_items=True)

    def test_whole_run_keeps_other_sources_and_sends_nothing(self):
        cfg = {**CFG, "feeds": [FEED, OTHER], "keywords": TERM}
        calls = []

        def fetch(url, limit):
            calls.append(url)
            return rss(FEED if url == FEED["url"] else OTHER)

        out = inspect(cfg, fetch=fetch, now=NOW, require_complete_items=True)
        self.assertEqual(calls, [FEED["url"], OTHER["url"]])
        self.assertEqual([s["status"] for s in out["sources"]], ["ok", "failed"])
        self.assertEqual([x["source"] for x in out["matched_public_articles"]], [FEED["name"]])
        self.assertFalse(out["email_sent"])


if __name__ == "__main__":
    unittest.main()
