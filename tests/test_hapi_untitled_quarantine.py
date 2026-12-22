"""Hapi untitled original quarantine; all fixtures, no network or mail."""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from monitor import inspect, parse_rss

NOW=datetime(2026,12,4,13,tzinfo=timezone.utc)
CFG=json.loads(Path("sources_newsroom_active.json").read_text(encoding="utf-8"))
HAPI=next(f for f in CFG["feeds"] if f["id"]=="hapi")
OTHER=next(f for f in CFG["feeds"] if f["id"]=="almasryalyoum")
CONF={**CFG,"feeds":[HAPI,OTHER]}
DATE="Fri, 04 Dec 2026 12:15:59 +0000"
GOOD="https://hapijournal.com/2026/12/04/431515/"
BAD="https://hapijournal.com/2026/12/04/431514/"
def item(url,title="",date=DATE):
    return f"<item><title>{title}</title><link>{url}</link><pubDate>{date}</pubDate></item>"
def rss(*items):
    return ("<rss><channel>"+"".join(items)+"</channel></rss>").encode()
def scan(data):
    return inspect(CONF,fetch=lambda url,limit:data if url==HAPI["url"] else rss(),
                   now=NOW,require_complete_items=True)

class HapiQuarantine(unittest.TestCase):
    def test_partial_keeps_valid_ministry_article_and_never_untitled(self):
        data=rss(item(BAD),item(GOOD,"وزارة التخطيط تعلن خطة التنمية"))
        with self.assertRaisesRegex(ValueError,"rss_original_item_identity_unverifiable"):
            parse_rss(data,HAPI,CFG["keywords"],NOW,require_complete_items=True)
        r=scan(data)
        h=r["sources"][0]
        self.assertEqual(h["status"],"failed")
        self.assertEqual(h["quarantined_untitled_items"],1)
        self.assertEqual(h["verified_links"],1)
        self.assertEqual([x["url"] for x in r["matched_public_articles"]],[GOOD])
        self.assertFalse(r["email_sent"])
    def test_unsafe_invalid_future_duplicate_or_all_untitled_fail_closed(self):
        for data in (rss(item("https://unrelated.example/x"),item(GOOD,"وزارة التخطيط")),
                     rss(item(BAD,date="unknown"),item(GOOD,"وزارة التخطيط")),
                     rss(item(BAD,date="Fri, 04 Dec 2026 16:15:59 +0000"),item(GOOD,"وزارة التخطيط")),
                     rss(item(GOOD),item(GOOD,"وزارة التخطيط")),
                     rss(item(BAD)),b"<rss><channel><broken>"):
            with self.subTest(data=data):
                r=scan(data)
                self.assertEqual(r["sources"][0]["status"],"failed")
                self.assertNotIn("quarantined_untitled_items",r["sources"][0])
                self.assertEqual(r["matched_public_articles"],[])
    def test_healthy_source_unchanged(self):
        r=scan(rss(item(GOOD,"وزارة التخطيط")))
        self.assertEqual(r["sources"][0]["status"],"ok")
        self.assertEqual(len(r["matched_public_articles"]),1)
    def test_other_publishers_never_use_hapi_recovery(self):
        data=rss(item("https://www.almasryalyoum.com/news/details/1"),
                 item("https://www.almasryalyoum.com/news/details/2","وزارة التخطيط"))
        r=inspect(CONF,fetch=lambda url,limit:rss() if url==HAPI["url"] else data,
                  now=NOW,require_complete_items=True)
        self.assertEqual(r["sources"][1]["status"],"failed")
        self.assertEqual(r["matched_public_articles"],[])
