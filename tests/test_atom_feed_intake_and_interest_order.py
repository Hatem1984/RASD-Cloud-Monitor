"""Owner-approved 2026-12-14 expansion: reviewed Atom intake and interest order.

Offline only: no network, no Gmail, no secrets.
"""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from monitor import parse_rss
from scheduled_rasd import order_stories_for_delivery, select_delivery_batch

ROOT = Path(__file__).resolve().parents[1]
ACTIVE = json.loads((ROOT / "sources_newsroom_active.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
ATOM_FEED = {"id": "amwalalghad", "name": "Amwal Al Ghad native Atom",
             "url": "https://amwalalghad.com/feed/atom/",
             "allowed_article_hosts": ["amwalalghad.com", "www.amwalalghad.com"]}
TITLE = "وزير التخطيط: البرنامج الوطني للتحول الاقتصادي يدخل مرحلته الثانية"
LINK = "https://amwalalghad.com/2026/12/14/story/"


def atom(title=TITLE, link=LINK, published="2026-12-14T09:30:00Z",
         rel="alternate", summary="ملخص"):
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom"><title>feed</title>'
        '<entry><title>' + title + '</title>'
        '<link rel="' + rel + '" href="' + link + '"/>'
        '<published>' + published + '</published>'
        '<summary>' + summary + '</summary></entry></feed>'
    ).encode("utf-8")


class ReviewedAtomIntake(unittest.TestCase):
    def test_atom_entry_is_admitted_with_publisher_offset(self):
        count, found = parse_rss(atom(), ATOM_FEED, ACTIVE["keywords"], NOW,
                                 require_complete_items=True)
        self.assertEqual((count, len(found)), (1, 1))
        self.assertEqual(found[0]["url"], LINK)

    def test_atom_date_without_offset_is_refused(self):
        with self.assertRaisesRegex(ValueError, "rss_original_item_date_unverifiable"):
            parse_rss(atom(published="2026-12-14T09:30:00"), ATOM_FEED,
                      ACTIVE["keywords"], NOW, require_complete_items=True)

    def test_atom_entry_without_alternate_link_is_refused(self):
        with self.assertRaisesRegex(ValueError, "rss_original_item_identity_unverifiable"):
            parse_rss(atom(rel="self"), ATOM_FEED, ACTIVE["keywords"], NOW,
                      require_complete_items=True)

    def test_atom_entry_on_foreign_host_is_refused(self):
        with self.assertRaisesRegex(ValueError, "rss_original_item_identity_unverifiable"):
            parse_rss(atom(link="https://example.invalid/story"), ATOM_FEED,
                      ACTIVE["keywords"], NOW, require_complete_items=True)

    def test_rss_intake_still_refuses_a_non_feed_document(self):
        with self.assertRaisesRegex(ValueError, "not_rss"):
            parse_rss(b"<html><body>no feed</body></html>", ATOM_FEED,
                      ACTIVE["keywords"], NOW, require_complete_items=True)


class InterestOrder(unittest.TestCase):
    def story(self, source, published, ident):
        return {"source": source, "published_at_cairo": published, "id": ident}

    def test_egyptian_business_tier_precedes_region_and_world(self):
        stories = [
            self.story("BBC Business native RSS", "2026-12-14 11:55 EET", "d"),
            self.story("Asharq Al-Awsat Arabic native RSS", "2026-12-14 11:50 EET", "c"),
            self.story("MIT Technology Review native RSS", "2026-12-14 11:40 EET", "b"),
            self.story("Amwal Al Ghad native Atom", "2026-12-14 08:00 EET", "a"),
        ]
        order = [s["id"] for s in order_stories_for_delivery(stories, ACTIVE)]
        self.assertEqual(order, ["a", "b", "c", "d"])

    def test_newest_first_inside_one_tier_and_unknown_source_last(self):
        stories = [
            self.story("Hapi native news RSS", "2026-12-14 09:00 EET", "old"),
            self.story("Hapi native news RSS", "2026-12-14 11:00 EET", "new"),
            self.story("Unreviewed native RSS", "2026-12-14 08:00 EET", "unknown"),
        ]
        order = [s["id"] for s in order_stories_for_delivery(stories, ACTIVE)]
        self.assertEqual(order, ["new", "old", "unknown"])

    def test_config_declares_every_active_feed_an_interest_tier(self):
        tiers = ACTIVE["interest_priority"]
        for feed in ACTIVE["feeds"]:
            with self.subTest(feed=feed["id"]):
                self.assertIsInstance(tiers.get(feed["id"]), int)


class OnePublisherCannotFillTheDigest(unittest.TestCase):
    def story(self, source, minute, ident):
        return {"source": source, "published_at_cairo": "2026-12-14 10:%02d EET" % minute,
                "id": ident}

    def test_single_source_backlog_cannot_fill_the_digest(self):
        stories = [self.story("Alborsa native Egyptian Economy RSS", i, "a%d" % i)
                   for i in range(20)]
        stories += [self.story("Amwal Al Ghad native Atom", i, "b%d" % i) for i in range(5)]
        stories += [self.story("Al Shorouk native Economy RSS", i, "c%d" % i) for i in range(5)]
        ordered = order_stories_for_delivery(stories, ACTIVE)
        batch, rest, _reserved = select_delivery_batch(ordered, 15)
        sources = [s["source"] for s in batch]
        self.assertEqual(len(batch), 15)
        self.assertEqual(sources.count("Alborsa native Egyptian Economy RSS"), 5)
        self.assertEqual(sources.count("Amwal Al Ghad native Atom"), 5)
        self.assertEqual(sources.count("Al Shorouk native Economy RSS"), 5)
        self.assertEqual(len(rest), 15)

    def test_thin_day_still_fills_the_batch(self):
        stories = [self.story("Hapi native news RSS", i, "h%d" % i) for i in range(8)]
        batch, rest, _reserved = select_delivery_batch(stories, 15)
        self.assertEqual(len(batch), 8)
        self.assertEqual(rest, [])


if __name__ == "__main__":
    unittest.main()


class EvidenceGateMatchesTheApprovedTopics(unittest.TestCase):
    def test_capture_topic_terms_are_the_owner_approved_keywords(self):
        from capture_public import PLANNING_TOPIC_NAMES
        for keyword in ACTIVE["keywords"]:
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, PLANNING_TOPIC_NAMES)
        self.assertIn("National Planning Institute", PLANNING_TOPIC_NAMES)

    def test_general_business_page_stays_out_of_the_ministry_gate(self):
        from capture_public import is_planning_publisher_page
        self.assertFalse(is_planning_publisher_page(
            "جايكا تدعم مشاركة 5 شركات ناشئة مصرية في قمة للتكنولوجيا",
            "نص الصفحة عن الشركات الناشئة وريادة الأعمال في مصر"))
        self.assertTrue(is_planning_publisher_page(
            "وزير التخطيط: البرنامج الوطني للتحول الاقتصادي", "نص الصفحة"))
        self.assertFalse(is_planning_publisher_page(
            "مباراة الأهلي والزمالك تنتهي بالتعادل", "نص الصفحة عن كرة القدم"))
