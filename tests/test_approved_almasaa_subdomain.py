"""Al-Masaa's own subdomain resolves to the publisher the owner approved.

Al-Masaa (المساء) is Akhbar El Yom's evening paper. Its articles appear both on
akhbarelyom.com and on almsaey.akhbarelyom.com; before this change the second
host was held as publisher_not_approved while the first was delivered. The
owner approved it on 2026-12-23 as the same publisher. Lookalike hosts stay
refused. No network traffic here.
"""
from __future__ import annotations

import unittest

from capture_public import APPROVED_PUBLISHERS, allowed_url, approved_publisher_for_host

PUBLISHER = "akhbarelyom.com"


class AlMasaaSubdomain(unittest.TestCase):
    def test_the_subdomain_resolves_to_akhbarelyom(self):
        self.assertEqual(approved_publisher_for_host("almsaey.akhbarelyom.com"),
                         PUBLISHER)

    def test_the_existing_hosts_still_resolve(self):
        for host in ("akhbarelyom.com", "www.akhbarelyom.com", "m.akhbarelyom.com"):
            with self.subTest(host=host):
                self.assertEqual(approved_publisher_for_host(host), PUBLISHER)

    def test_an_article_url_on_the_subdomain_is_allowed(self):
        self.assertTrue(allowed_url(
            "https://almsaey.akhbarelyom.com/news/item-1", PUBLISHER))

    def test_a_plain_http_url_is_still_refused(self):
        self.assertFalse(allowed_url(
            "http://almsaey.akhbarelyom.com/news/item-1", PUBLISHER))

    def test_lookalike_hosts_stay_refused(self):
        for host in ("evil-akhbarelyom.com", "almsaey.akhbarelyom.com.evil.example",
                     "akhbarelyom.com.evil.example"):
            with self.subTest(host=host):
                self.assertIsNone(approved_publisher_for_host(host))
                self.assertFalse(allowed_url("https://" + host + "/x", PUBLISHER))

    def test_the_publisher_host_set_is_exact(self):
        self.assertEqual(APPROVED_PUBLISHERS[PUBLISHER],
                         frozenset({"akhbarelyom.com", "www.akhbarelyom.com",
                                    "m.akhbarelyom.com",
                                    "almsaey.akhbarelyom.com"}))


if __name__ == "__main__":
    unittest.main()
