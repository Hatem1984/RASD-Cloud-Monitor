"""Supplemental same-publisher RSS: all tests are offline fixtures."""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from monitor import inspect, MASRY_PRIMARY, MASRY_SUPPLEMENT
NOW=datetime(2026,12,4,17,tzinfo=timezone.utc)
CFG=json.loads(Path("sources_newsroom_active.json").read_text(encoding="utf-8"))
M=next(f for f in CFG["feeds"] if f["id"]=="almasryalyoum")
H=next(f for f in CFG["feeds"] if f["id"]=="hapi")
CONF={**CFG,"feeds":[M,H]}
TITLE="وزارة التخطيط تعلن خطة التنمية"
URL="https://www.almasryalyoum.com/news/details/"
DATE="Fri, 04 Dec 2026 16:45:00 +0000"
def rss(*rows):
    return ("<rss><channel>"+"".join(
        f"<item><title>{title}</title><link>{url}</link><pubDate>{stamp}</pubDate></item>"
        for url,title,stamp in rows)+"</channel></rss>").encode()
def row(n,title=TITLE,stamp=DATE):
    return URL+str(n),title,stamp
def scan(primary,supp,now=NOW):
    calls=[]
    def fetch(url,size):
        calls.append(url)
        if url==H["url"]:return rss()
        value=primary if url==MASRY_PRIMARY else supp
        if isinstance(value,Exception):raise value
        return value
    r=inspect(CONF,fetch=fetch,now=now,require_complete_items=True)
    return r,calls
class MasrySupplement(unittest.TestCase):
    def test_union_and_dedupe_same_publisher_no_replay(self):
        r,calls=scan(rss(row(1)),rss(row(1),row(2),row(3,stamp="Fri, 04 Dec 2026 15:00:00 +0000")))
        self.assertEqual(calls.count(MASRY_SUPPLEMENT),1)
        self.assertEqual({x["url"] for x in r["matched_public_articles"]},{URL+"1",URL+"2"})
        self.assertTrue(all(x["source"]==M["name"] for x in r["matched_public_articles"]))
        self.assertEqual(r["sources"][0]["supplement_new_candidates"],1)
        self.assertEqual(r["sources"][0]["status"],"ok")
        self.assertFalse(r["email_sent"])
    def test_unavailable_supplement_preserves_primary_but_partial(self):
        r,_=scan(rss(row(1)),TimeoutError())
        self.assertEqual(r["sources"][0]["status"],"failed")
        self.assertEqual(r["sources"][0]["error_code"],"rss_supplement_coverage_hold")
        self.assertEqual([x["url"] for x in r["matched_public_articles"]],[URL+"1"])
    def test_primary_failure_never_turned_healthy(self):
        r,_=scan(b"bad xml",rss(row(2)))
        self.assertEqual(r["sources"][0]["status"],"failed")
        self.assertEqual(r["sources"][0]["supplement_status"],"ok")
        self.assertEqual([x["url"] for x in r["matched_public_articles"]],[URL+"2"])
    def test_conflicting_original_date_never_delivered(self):
        r,_=scan(rss(row(1)),rss(row(1,stamp="Fri, 04 Dec 2026 16:50:00 +0000"),row(2)))
        self.assertEqual(r["sources"][0]["error_code"],"rss_supplement_identity_conflict")
        self.assertEqual(r["matched_public_articles"],[])
    def test_unsafe_or_future_items_hold_supplement(self):
        for data in (rss(("https://foreign.example/a",TITLE,DATE)),
                     rss(row(1,stamp="Fri, 04 Dec 2026 19:00:00 +0000")),rss()):
            with self.subTest(data=data):
                r,_=scan(rss(row(2)),data)
                self.assertEqual(r["sources"][0]["status"],"failed")
                self.assertEqual([x["url"] for x in r["matched_public_articles"]],[URL+"2"])
    def test_before_activation_no_additional_requests(self):
        r,calls=scan(rss(),rss(row(2)),datetime(2026,12,4,16,tzinfo=timezone.utc))
        self.assertNotIn(MASRY_SUPPLEMENT,calls)

    def test_publisher_refusal_never_attempts_supplement(self):
        from urllib.error import HTTPError
        for code in (401,403,429):
            r,calls=scan(HTTPError(MASRY_PRIMARY,code,"blocked",{},None),rss(row(2)))
            self.assertNotIn(MASRY_SUPPLEMENT,calls)
            self.assertEqual(r["sources"][0]["error_code"],f"http_{code}")
            self.assertEqual(r["matched_public_articles"],[])
