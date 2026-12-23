"""The outlets approved on 2026-12-22 resolve to their own hosts only.

The owner delegated the outlet decision; these entries widen sources without
widening the topic filter. Aggregators, foreign-ministry outlets and blocked
hosts must stay out.
"""
from __future__ import annotations

import unittest

from capture_public import APPROVED_PUBLISHERS, approved_publisher_for_host

ADDED = {
    "gate.ahram.org.eg": "ahram.org.eg",
    "www.maspero.eg": "maspero.eg",
    "www.rosaelyoussef.com": "rosaelyoussef.com",
    "www.cairo24.com": "cairo24.com",
    "sis.gov.eg": "sis.gov.eg",
    "www.parlmany.com": "parlmany.com",
    "mwq3masr.com": "mwq3masr.com",
    "elghad.news": "elghad.news",
    "www.arabfinance.com": "arabfinance.com",
    "alboslanews.com": "alboslanews.com",
    "egyptbanks.info": "egyptbanks.info",
    "www.fintechgate.net": "fintechgate.net",
}

REFUSED = (
    # Aggregators: they republish other outlets, which would duplicate stories.
    "www.akhbarak.net", "www.soutalomma.com",
    # Foreign ministries' outlets: they match "وزارة التخطيط والتعاون الدولي"
    # but report Yemen's or Jordan's ministry, not Egypt's.
    "www.sabanew.net", "pmo-ye.net", "petra.gov.jo", "almamlakatv.com",
    "www.alayyam.info", "www.adngad.net", "manbaraden.com", "alsaa.net",
    # Blocked or dead hosts.
    "twaslnews1.twaslnews.com", "daralmaref.com",
    # Social platforms stay refused.
    "www.facebook.com",
)


class ApprovedOutletTests(unittest.TestCase):
    def test_each_added_outlet_resolves_to_itself(self):
        for host, publisher in ADDED.items():
            with self.subTest(host=host):
                self.assertEqual(approved_publisher_for_host(host), publisher)

    def test_refused_hosts_stay_unapproved(self):
        for host in REFUSED:
            with self.subTest(host=host):
                self.assertIsNone(approved_publisher_for_host(host))

    def test_an_added_outlet_cannot_claim_another_publisher(self):
        self.assertNotEqual(approved_publisher_for_host("gate.ahram.org.eg"),
                            approved_publisher_for_host("www.cairo24.com"))

    def test_existing_outlets_are_untouched(self):
        for host in ("www.youm7.com", "www.almasryalyoum.com",
                     "www.shorouknews.com", "hapijournal.com"):
            with self.subTest(host=host):
                self.assertIsNotNone(approved_publisher_for_host(host))


if __name__ == "__main__":
    unittest.main()
