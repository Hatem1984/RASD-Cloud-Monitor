"""Public press discovery tests: fixtures only, no network."""
import unittest
from datetime import datetime,timezone
from urllib.error import HTTPError
from press_search_hints import parse_hints,audit,endpoint
NOW=datetime(2026,12,4,16,tzinfo=timezone.utc)
HOSTS={"youm7.com":("youm7",True),"bbc.com":("bbcarabic",False)}
TERMS=["Ministry of Planning","Planning Minister","Economic Transformation"]
def xml(*items):
    return ("<rss><channel>"+"".join(f'<item><title>{title}</title><source url="{host}">source</source><pubDate>Fri, 04 Dec 2026 15:00:00 +0000</pubDate></item>' for host,title in items)+"</channel></rss>").encode()
def loader():
    return {"keywords":[TERMS[0],TERMS[1]]+["unused"]*17+[TERMS[2]],"feeds":[]},HOSTS
class PressAudit(unittest.TestCase):
    def test_scope_and_provider_only(self):
        count,rows=parse_hints(xml(("https://www.youm7.com","Ministry of Planning news"),("https://bbc.com","Ministry of Planning in Iraq"),("https://bbc.com","Egypt Ministry of Planning"),("https://unreviewed.example","Ministry of Planning")),NOW,TERMS,HOSTS)
        self.assertEqual(count,4)
        self.assertEqual({v["publisher_id"] for v in rows.values()},{"youm7","bbcarabic"})
        self.assertEqual(len(rows),2)
        with self.assertRaises(ValueError):endpoint("other",TERMS)
    def test_only_aggregate_counts_and_dedupe(self):
        r=audit(NOW,loader=loader,reader=lambda _:xml(("https://youm7.com","Ministry of Planning news")))
        self.assertEqual(r["registered_press_hints"],1)
        self.assertEqual(r["unmonitored_publisher_ids"],["youm7"])
        self.assertFalse(r["email_sent"])
        self.assertNotIn("Ministry of Planning news",str(r))
    def test_daily_only_is_not_unmonitored_but_not_interval_rss(self):
        def configured():
            cfg, hosts = loader()
            cfg.update(daily_date_only_press_enabled=True,
                       daily_date_only_youm7_enabled=True)
            return cfg, hosts
        r=audit(NOW,loader=configured,reader=lambda _:xml(("https://youm7.com","Ministry of Planning news")))
        self.assertEqual(r["unmonitored_publisher_ids"],[])
        self.assertEqual(r["not_in_interval_rss_publisher_ids"],["youm7"])
        self.assertEqual(r["date_only_daily_publisher_ids_observed"],["youm7"])
    def test_disabled_daily_path_does_not_hide_gap(self):
        def configured():
            cfg, hosts = loader()
            cfg.update(daily_date_only_press_enabled=False,
                       daily_date_only_youm7_enabled=True)
            return cfg, hosts
        r=audit(NOW,loader=configured,reader=lambda _:xml(("https://youm7.com","Ministry of Planning news")))
        self.assertEqual(r["unmonitored_publisher_ids"],["youm7"])
        self.assertEqual(r["date_only_daily_publisher_ids_observed"],[])
    def test_refusal_stops_all_further_queries(self):
        calls=[]
        def read(url):
            calls.append(url)
            raise HTTPError(url,429,"limited",{},None)
        r=audit(NOW,loader=loader,reader=read)
        self.assertEqual(len(calls),1)
        self.assertEqual(r["queries"][0]["reason"],"http_429")
    def test_unsafe_xml(self):
        with self.assertRaises(ValueError):
            parse_hints(b"<!DOCTYPE rss><rss/>",NOW,TERMS,HOSTS)
