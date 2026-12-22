"""Youm7 exact first-party discovery and day-only policy. No network."""
import unittest
from datetime import date,datetime,timezone
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import quote
from youm7_original_listing import PAGES,original_url,parse_listing,discover
from daily_date_only_press import verified_day,collect
from capture_public import capture_publisher
D=date(2026,12,4)
NOW=datetime(2026,12,4,20,tzinfo=timezone.utc)
RAW="https://www.youm7.com/story/2026/12/4/وزير-التخطيط/7642114"
URL=original_url(RAW)
TITLE="وزير التخطيط يستعرض برنامج التحول الاقتصادي"
def listing(*links):
    return ("<html>"+"".join(f'<a href="{url}">{title}</a>' for url,title in links)+"</html>").encode()
class Youm7Policy(unittest.TestCase):
    def test_canonical_raw_and_encoded_same_article_and_day(self):
        self.assertEqual(original_url(RAW),URL)
        self.assertEqual(original_url(URL),URL)
        e={"canonical":[RAW],"og_urls":[URL],"meta":["2026-12-04T17:33:41Z"],"ld":["2026-12-04T17:33:41+02:00"]}
        self.assertEqual(verified_day(e,URL),D)
        with self.assertRaises(ValueError):
            verified_day({**e,"ld":["2026-12-03T17:33:41+02:00"]},URL)
    def test_listing_scope_and_recent_url_hint(self):
        old=RAW.replace("/12/4/","/12/1/")
        out=parse_listing(listing((RAW,TITLE),(old,TITLE),("https://foreign.invalid/story/2026/12/4/slug/7642114",TITLE)),PAGES[0],["وزير التخطيط"],D)
        self.assertEqual(out,{URL:TITLE})
        for u in (RAW+"?x=1",RAW.replace("www.youm7.com","www.youm7.com.evil.invalid"),RAW.replace("https:","http:"),RAW.replace("وزير-التخطيط","%252f")):
            with self.assertRaises(ValueError):original_url(u)
    def test_refused_listing_never_calls_second_page_or_returns_prior(self):
        calls=[]
        def read(url):
            calls.append(url)
            if url==PAGES[0]:return listing((RAW,TITLE))
            raise HTTPError(url,403,"blocked",{},None)
        self.assertEqual(discover(["وزير التخطيط"],D,reader=read),({},1))
        self.assertEqual(calls,list(PAGES))
    def test_daily_only_capture_guard(self):
        self.assertEqual(capture_publisher(URL,"youm7.com",Path("unused.jpg"))["reason"],"publisher_not_approved")
        self.assertEqual(capture_publisher("https://www.youm7.com/","youm7.com",Path("unused.jpg"),date_only=True)["reason"],"publisher_not_approved")
    def test_veto_unavailable_does_not_erase_youm7_leads(self):
        capture=Mock(return_value={"ok":False,"reason":"publisher_rate_limited"})
        def fail(*_):raise TimeoutError()
        r,status=collect({"daily_date_only_youm7_enabled":True,"max_feed_bytes":1500000,"keywords":["وزير التخطيط"]},{"entries":{}},Path("."),D,NOW,fetch=fail,capture=capture,youm7_discover=lambda *_:({URL:TITLE},0))
        self.assertEqual(status,"PARTIAL")
        self.assertEqual(r,[])
        capture.assert_called_once()
        self.assertEqual(capture.call_args.args[:2],(URL,"youm7.com"))
