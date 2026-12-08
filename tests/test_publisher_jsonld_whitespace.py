"""Regression: a publisher's own JSON-LD stays verifiable when it contains
JSON-invalid Unicode spaces.

Masrawy emits a non-breaking space after a comma inside its NewsArticle
JSON-LD "image" object. Python's json rejects that character, so every
Masrawy article failed date verification and the whole approved publisher
was dropped from every report while its explicit +02:00 date and headline
were present on the page.

No network (the original-page reader is injected) and no invented timezone:
every rejection path below still fails closed.
"""
from __future__ import annotations

import unittest
from pathlib import Path

from masrawy_original_date import original_pubdate

ROOT = Path(__file__).resolve().parents[1]
URL = "https://www.masrawy.com/news/news_egypt/details/2026/12/8/3091001/story"
HEADLINE = "وزير التخطيط يعلن تفاصيل الخطة الاستثمارية للدولة"
RSS_DATE = "12/8/2026 4:44:26 PM"
PUBLISHED = "2026-12-08T16:44:26+02:00"


def page(headline=HEADLINE, iso=PUBLISHED, gap=",\u00a0"):
    block = (
        '{"@context":"https://schema.org","@type":"NewsArticle",'
        '"headline":"' + headline + '",'
        '"image":{"@type":"ImageObject","url":"https://media.masrawy.com/a.webp"'
        + gap + '"width":1200,"height":675},'
        '"datePublished":"' + iso + '"}'
    )
    return ('<html><head><script type="application/ld+json">' + block +
            "</script></head></html>").encode("utf-8")


class PublisherJsonLdWhitespaceTests(unittest.TestCase):
    def test_nonbreaking_space_no_longer_hides_the_verified_date(self):
        stamp, display = original_pubdate(
            URL, HEADLINE, RSS_DATE, fetch=lambda _url: page())
        self.assertEqual(stamp.isoformat(), PUBLISHED)
        self.assertIn("+0200", display)

    def test_other_json_invalid_spaces_are_tolerated_too(self):
        for gap in (",\u200b", ",\u3000", ",\ufeff", ",\u202f"):
            with self.subTest(gap=repr(gap)):
                stamp, _ = original_pubdate(
                    URL, HEADLINE, RSS_DATE,
                    fetch=lambda _url, g=gap: page(gap=g))
                self.assertEqual(stamp.isoformat(), PUBLISHED)

    def test_valid_json_still_verifies(self):
        stamp, _ = original_pubdate(URL, HEADLINE, RSS_DATE,
                                    fetch=lambda _url: page(gap=", "))
        self.assertEqual(stamp.isoformat(), PUBLISHED)

    def test_different_headline_is_still_rejected(self):
        with self.assertRaisesRegex(
                ValueError, "masrawy_publisher_publication_date_unverified"):
            original_pubdate(URL, HEADLINE, RSS_DATE,
                             fetch=lambda _url: page(headline="عنوان آخر مختلف تماما"))

    def test_unzoned_publisher_date_is_still_rejected(self):
        with self.assertRaisesRegex(
                ValueError, "masrawy_publisher_publication_date_unverified"):
            original_pubdate(URL, HEADLINE, RSS_DATE,
                             fetch=lambda _url: page(iso="2026-12-08T16:44:26"))

    def test_wall_clock_mismatch_is_still_rejected(self):
        with self.assertRaisesRegex(
                ValueError, "masrawy_publisher_publication_date_unverified"):
            original_pubdate(URL, HEADLINE, RSS_DATE,
                             fetch=lambda _url: page(iso="2026-12-08T18:44:26+02:00"))

    def test_browser_side_json_ld_parse_normalizes_the_same_characters(self):
        source = (ROOT / "capture_public.py").read_text(encoding="utf-8")
        self.assertNotIn("JSON.parse(e.textContent)", source)
        self.assertNotIn("JSON.parse(el.textContent)", source)
        self.assertIn('\\u00a0', source)


if __name__ == "__main__":
    unittest.main()
