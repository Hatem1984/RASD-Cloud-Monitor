"""The daily must never be handed half of a sent Word.

The consolidator verifies each sent Word's images against the stories it is
given, so a subset of a Word fails the image count and holds the whole
bulletin. This is the extraction boundary, not the split boundary: these tests
drive `news_for_rollup`, the function that decides which accepted stories a
day is made of, rather than `split_rollup_parts`, which only divides what
extraction already returned.
"""
from __future__ import annotations

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import scheduled_rasd as rasd

ROOT = Path(__file__).resolve().parent.parent
DAY = "2026-12-24"


def config():
    return json.loads((ROOT / "sources_newsroom_active.json").read_text(encoding="utf-8"))


def feed_for(cfg):
    return next(f for f in cfg["feeds"]
                if f.get("allowed_article_hosts") and not f.get("google_news"))


def story(cfg, index, published):
    host = feed_for(cfg)["allowed_article_hosts"][0]
    url = "https://%s/extraction-%d" % (host, index)
    return {"id": rasd.article_id(url), "headline": "خبر %d" % index,
            "source": feed_for(cfg)["name"], "feed_id": feed_for(cfg).get("id"),
            "url": url, "publisher_excerpt": "",
            "published_at_cairo": published,
            "published_display_cairo": "٢٤ ديسمبر ٢٠٢٦"}


def add(state, cfg, index, accepted_at, message_id, published):
    item = story(cfg, index, published)
    state["entries"][item["id"]] = {
        "kind": "interval_item", "status": "smtp_accepted",
        "accepted_at": accepted_at, "message_id": message_id, "news": item}
    return item


class WordNeverCutAtExtraction(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.state = {"entries": {}}

    def extract(self):
        out = StringIO()
        with redirect_stdout(out):
            news = rasd.news_for_rollup(self.state, DAY, self.cfg, allow_overflow=True)
        return news, out.getvalue()

    def test_a_word_straddling_the_2200_boundary_is_taken_whole(self):
        # Four stories travelled in ONE sent Word. Two were stamped inside the
        # day's window and two just after it: the shape that would hand the
        # consolidator a subset of that Word's images.
        word = [add(self.state, self.cfg, n, ts, "<word-straddle@gmail.com>",
                    "2026-12-24 21:%02d EET" % n)
                for n, ts in ((10, "2026-12-24T21:59:00+02:00"),
                              (11, "2026-12-24T21:59:00+02:00"),
                              (12, "2026-12-24T22:00:30+02:00"),
                              (13, "2026-12-24T22:00:30+02:00"))]
        news, printed = self.extract()
        got = {row["id"] for row in news}
        self.assertEqual({row["id"] for row in word}, got)
        self.assertIn("RASD_WORD_STRADDLES_WINDOW", printed)
        self.assertIn("<word-straddle@gmail.com>", printed)

    def test_a_word_wholly_outside_the_window_is_not_dragged_in(self):
        add(self.state, self.cfg, 20, "2026-12-24T21:00:00+02:00",
            "<word-inside@gmail.com>", "2026-12-24 20:00 EET")
        outside = [add(self.state, self.cfg, n, "2026-12-24T22:30:00+02:00",
                       "<word-later@gmail.com>", "2026-12-24 22:%02d EET" % n)
                   for n in (21, 22)]
        news, printed = self.extract()
        got = {row["id"] for row in news}
        self.assertNotIn("RASD_WORD_STRADDLES_WINDOW", printed)
        self.assertFalse(got & {row["id"] for row in outside})

    def test_a_normal_hour_is_extracted_unchanged_and_quiet(self):
        first = [add(self.state, self.cfg, n, "2026-12-24T18:00:00+02:00",
                     "<word-a@gmail.com>", "2026-12-24 17:%02d EET" % n)
                 for n in (30, 31, 32)]
        second = [add(self.state, self.cfg, n, "2026-12-24T20:00:00+02:00",
                      "<word-b@gmail.com>", "2026-12-24 19:%02d EET" % n)
                  for n in (33, 34)]
        news, printed = self.extract()
        self.assertEqual({row["id"] for row in first + second},
                         {row["id"] for row in news})
        self.assertNotIn("RASD_WORD_STRADDLES_WINDOW", printed)

    def test_every_extracted_word_arrives_whole(self):
        # The invariant the consolidator depends on, checked over the whole
        # extraction rather than one Word at a time.
        add(self.state, self.cfg, 40, "2026-12-24T19:00:00+02:00",
            "<whole-a@gmail.com>", "2026-12-24 18:00 EET")
        for n in (41, 42, 43):
            add(self.state, self.cfg, n, "2026-12-24T21:58:00+02:00",
                "<whole-b@gmail.com>", "2026-12-24 21:%02d EET" % n)
        for n in (44, 45):
            add(self.state, self.cfg, n, "2026-12-24T22:02:00+02:00",
                "<whole-b@gmail.com>", "2026-12-24 21:%02d EET" % n)
        news, _ = self.extract()
        sent = {}
        for key, entry in self.state["entries"].items():
            sent.setdefault(entry["message_id"], set()).add(key)
        got = {row["id"] for row in news}
        for word, ids in sent.items():
            with self.subTest(word=word):
                self.assertIn(len(ids & got), (0, len(ids)),
                              "half of a sent Word reached the daily")


if __name__ == "__main__":
    unittest.main()
