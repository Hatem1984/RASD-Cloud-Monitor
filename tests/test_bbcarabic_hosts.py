"""BBC Arabic serves the same publisher from www.bbc.co.uk as well as .com.

On 2 January 2027 the feed carried 23 items: 22 on www.bbc.com and one BBC
Arabic live page on www.bbc.co.uk. The strict reader refuses the whole source
when a single item's link is not on the publisher's allowed hosts, so one live
URL took BBC Arabic dark for three hours.

Both hosts are the BBC's own; nothing else is added. A foreign host must still
fail the source, and the screenshot layer must keep treating bbc.co.uk as BBC.
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

import capture_public
import monitor
import io
from contextlib import redirect_stdout

CONFIG = json.loads(Path("sources_newsroom_active.json").read_text(encoding="utf-8"))
FEED = [f for f in CONFIG["feeds"] if f["id"] == "bbcarabic"][0]
NOW = datetime(2027, 1, 2, 6, 0, tzinfo=timezone.utc)
ITEM = ("<item><title>\u0648\u0632\u0627\u0631\u0629 \u0627\u0644\u062a\u062e\u0637\u064a\u0637"
        " \u062a\u0646\u0634\u0631 \u062a\u0642\u0631\u064a\u0631\u064b\u0627</title>"
        "<link>%s</link>"
        "<pubDate>Sat, 02 Jan 2027 05:00:00 +0000</pubDate></item>")


def document(*links):
    return ("<?xml version='1.0' encoding='utf-8'?><rss version='2.0'><channel>"
            "<title>BBC Arabic</title>" + "".join(ITEM % l for l in links)
            + "</channel></rss>").encode("utf-8")


def read(data):
    return monitor.parse_rss(data, FEED, CONFIG["keywords"], NOW,
                             CONFIG["recent_hours"], require_complete_items=True)


def item_xml(link, date="Sat, 02 Jan 2027 05:00:00 +0000"):
    """One feed item; date=None omits the pubDate element entirely."""
    dated = "" if date is None else "<pubDate>%s</pubDate>" % date
    return ITEM_TITLE + "<link>%s</link>" % link + dated + "</item>"


ITEM_TITLE = ("<item><title>\u0648\u0632\u0627\u0631\u0629 \u0627\u0644\u062a\u062e\u0637\u064a\u0637"
              " \u062a\u0646\u0634\u0631 \u062a\u0642\u0631\u064a\u0631\u064b\u0627</title>")


def feed_of(*items):
    return ("<?xml version='1.0' encoding='utf-8'?><rss version='2.0'><channel>"
            "<title>BBC Arabic</title>" + "".join(items) + "</channel></rss>").encode("utf-8")


class DatelessItemTests(unittest.TestCase):
    """An item with no date cannot be placed in an hour, so it is skipped.

    A date that is present but unusable stays a failure: no date is ever
    assigned, inferred or borrowed.
    """

    def _read(self, data):
        out = io.StringIO()
        with redirect_stdout(out):
            result = read(data)
        return result, out.getvalue()

    def test_an_item_with_no_date_is_skipped_and_counted(self):
        (count, _), log = self._read(feed_of(
            item_xml("https://www.bbc.com/arabic/articles/1"),
            item_xml("https://www.bbc.com/arabic/articles/2"),
            item_xml("https://www.bbc.com/arabic/articles/3"),
            item_xml("https://www.bbc.co.uk/arabic/live/1", date=None)))
        self.assertGreaterEqual(count, 3)
        self.assertIn("RASD_ITEM_SKIPPED_NO_DATE feed=bbcarabic skipped=1", log)
        self.assertIn("considered=3", log)
        # One in four is routine; the shape-change line is for a feed that
        # has genuinely changed shape.
        self.assertNotIn("RASD_FEED_SHAPE_CHANGED", log)

    def test_a_malformed_date_still_fails_the_source(self):
        with self.assertRaises(ValueError) as ctx:
            read(feed_of(item_xml("https://www.bbc.com/arabic/articles/1",
                                  date="not a date")))
        self.assertIn("rss_original_item_date_unverifiable", str(ctx.exception))

    def test_a_date_without_a_timezone_still_fails_the_source(self):
        with self.assertRaises(ValueError) as ctx:
            read(feed_of(item_xml("https://www.bbc.com/arabic/articles/1",
                                  date="Sat, 02 Jan 2027 05:00:00")))
        self.assertIn("rss_original_item_date_unverifiable", str(ctx.exception))

    def test_a_foreign_host_is_not_rescued_by_a_missing_date(self):
        # Identity is checked first: a dateless item on an unapproved host
        # must still fail the source.
        with self.assertRaises(ValueError) as ctx:
            read(feed_of(item_xml("https://example.com/live/1", date=None)))
        self.assertIn("rss_original_item_identity_unverifiable",
                      str(ctx.exception))

    def test_a_feed_of_only_dateless_items_fails(self):
        with self.assertRaises(ValueError) as ctx:
            read(feed_of(item_xml("https://www.bbc.com/arabic/articles/1", date=None),
                         item_xml("https://www.bbc.com/arabic/articles/2", date=None)))
        self.assertIn("rss_original_item_date_unverifiable", str(ctx.exception))

    def test_more_than_a_third_dateless_is_reported_as_a_shape_change(self):
        (_, _), log = self._read(feed_of(
            item_xml("https://www.bbc.com/arabic/articles/1"),
            item_xml("https://www.bbc.com/arabic/articles/2"),
            item_xml("https://www.bbc.co.uk/arabic/live/1", date=None),
            item_xml("https://www.bbc.co.uk/arabic/live/2", date=None)))
        self.assertIn("RASD_ITEM_SKIPPED_NO_DATE", log)
        self.assertIn("RASD_FEED_SHAPE_CHANGED feed=bbcarabic", log)


class BbcArabicHosts(unittest.TestCase):
    def test_the_config_allows_both_bbc_hosts_and_nothing_else(self):
        self.assertEqual(["www.bbc.com", "www.bbc.co.uk"],
                         FEED["allowed_article_hosts"])

    def test_a_live_page_on_bbc_co_uk_no_longer_fails_the_whole_source(self):
        count, _ = read(document("https://www.bbc.com/arabic/articles/1",
                                 "https://www.bbc.co.uk/arabic/live/c60rr108y98nt"))
        self.assertGreaterEqual(count, 2)

    def test_a_foreign_host_still_fails_the_source(self):
        with self.assertRaises(ValueError) as ctx:
            read(document("https://www.bbc.com/arabic/articles/1",
                          "https://example.com/arabic/live/1"))
        self.assertIn("rss_original_item_identity_unverifiable",
                      str(ctx.exception))

    def test_the_capture_layer_already_treats_bbc_co_uk_as_bbc(self):
        self.assertEqual("bbc.co.uk",
                         capture_public.approved_publisher_for_host("www.bbc.co.uk"))


if __name__ == "__main__":
    unittest.main()
