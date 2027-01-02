"""RASD Cloud Monitor — public RSS intake only.

No Gmail credentials, no automation schedule, no private RASD code or data.
The first deployment is an explicit manual dry-run: discoveries are public
publisher headlines and links, not full scraped articles.
"""
from __future__ import annotations

import gzip
import hashlib
import http.client
import io
import ssl
import socket
import html
import re
import json
import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from time import sleep
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree as ET

from publisher_wallclock import wallclock_pubdate


# Reviewed, exact native publisher RSS endpoints; never accept arbitrary URLs
# from modified public configuration or follow redirects to other destinations.
APPROVED_FEED_URLS = frozenset({
    "https://almessa.gomhuriaonline.com/feed/",
    "https://www.alnaharegypt.com/feed/",
    "https://www.elbalad.news/rss.aspx",
    "https://www.vetogate.com/rss.aspx",
    "https://dailynewsegypt.com/feed/",
    "https://www.egyptindependent.com/feed/",
    "https://egyptianstreets.com/feed/",
    "https://www.skynewsarabia.com/rss.xml",
    "https://inp.edu.eg/feed/",
    "https://hapijournal.com/feed/",
    "https://www.almasryalyoum.com/rss/rssfeeds",
    "https://www.masrawy.com/rss/feed/35/%D8%A3%D8%AE%D8%A8%D8%A7%D8%B1%20%D9%85%D8%B5%D8%B1-%D8%B3%D9%8A%D8%A7%D8%B3%D8%A9",
    "https://www.shorouknews.com/Economy/rss",
    "https://alborsaanews.com/category/%D8%A7%D9%84%D8%A7%D9%82%D8%AA%D8%B5%D8%A7%D8%AF-%D8%A7%D9%84%D9%85%D8%B5%D8%B1%D9%89/feed",
    "https://aawsat.com/feed",
    "https://arabic.cnn.com/api/v1/rss/rss.xml",
    "https://feeds.bbci.co.uk/arabic/rss.xml",
    "https://www.aljazeera.net/aljazeerarss/a7c186be-1baa-4bd4-9d80-a84db769f779/73d0e1b4-532f-45ef-b135-bfdff8b8cab9",
    "https://www.khaleejtimes.com/api/v1/collections/business.rss",
    "https://www.khaleejtimes.com/api/v1/collections/top-section.rss",
    "https://feeds.bbci.co.uk/news/world/rss.xml",
    "https://www.aljazeera.com/xml/rss/all.xml",
    "https://www.theguardian.com/world/rss",
    "https://feeds.npr.org/1004/rss.xml",
    "https://news.un.org/feed/subscribe/en/news/all/rss.xml",
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "https://techcrunch.com/feed/",
    "https://feeds.arstechnica.com/arstechnica/index",
    "https://huggingface.co/blog/feed.xml",
    "https://export.arxiv.org/rss/cs.AI",
    "https://feeds.bbci.co.uk/news/business/rss.xml",
    "https://techcrunch.com/category/artificial-intelligence/feed/",
    "https://www.masrawy.com/rss/feed/206/%D8%A5%D9%82%D8%AA%D8%B5%D8%A7%D8%AF",
    "https://amwalalghad.com/feed/atom/",
    "https://www.technologyreview.com/feed/",
    "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    "https://news.google.com/rss/search?q=%22%D9%88%D8%B2%D9%8A%D8%B1+%D8%A7%D9%84%D8%AA%D8%AE%D8%B7%D9%8A%D8%B7%22&hl=ar&gl=EG&ceid=EG%3Aar",
    "https://news.google.com/rss/search?q=%22%D9%88%D8%B2%D8%A7%D8%B1%D8%A9+%D8%A7%D9%84%D8%AA%D8%AE%D8%B7%D9%8A%D8%B7+%D9%88%D8%A7%D9%84%D8%AA%D8%B9%D8%A7%D9%88%D9%86+%D8%A7%D9%84%D8%AF%D9%88%D9%84%D9%8A%22&hl=ar&gl=EG&ceid=EG%3Aar",
    "https://news.google.com/rss/search?q=%22%D9%85%D8%B9%D9%87%D8%AF+%D8%A7%D9%84%D8%AA%D8%AE%D8%B7%D9%8A%D8%B7+%D8%A7%D9%84%D9%82%D9%88%D9%85%D9%8A%22&hl=ar&gl=EG&ceid=EG%3Aar",
    "https://news.google.com/rss/search?q=%22%D9%88%D8%B2%D9%8A%D8%B1%D8%A9+%D8%A7%D9%84%D8%AA%D8%AE%D8%B7%D9%8A%D8%B7%22&hl=ar&gl=EG&ceid=EG%3Aar",
})



# Only these reviewed codes can enter public run logs. Never publish an
# upstream exception string, raw URL, response HTML, request headers, or token.
SOURCE_FAILURE_CODES = frozenset({
    "feed_redirect_blocked", "feed_endpoint_not_reviewed",
    "feed_http_or_redirect_error", "rss_size_limit_exceeded",
    "rss_gzip_decode_failed",
    "DTD_or_entity_forbidden", "not_rss",
    "rss_channel_unverifiable", "rss_original_item_identity_unverifiable",
    "rss_original_item_date_unverifiable", "rss_original_item_future_date",
    "rss_original_publisher_date_conflict_hold",
    "alborsa_listing_coverage_hold",
    "rss_original_duplicate_conflict",
    "rss_supplement_coverage_hold", "rss_supplement_identity_conflict",
    "rss_xml_malformed", "network_timeout", "upstream_network_error",
    "http_301", "http_302", "http_303", "http_307", "http_308",
    "http_400", "http_401", "http_403", "http_404", "http_408",
    "http_429", "http_500", "http_502", "http_503", "http_504",
    # A status outside the reviewed set is still a cause: name it rather than
    # folding it into "other", which told the reader nothing.
    "http_unexpected_status",
    "tls_handshake_failed", "connection_reset", "incomplete_read",
    "unexpected_client_error",
    "other",
})


def safe_source_failure_code(exc: Exception) -> str:
    """A bounded diagnostic, never the network/publisher's arbitrary text.

    Every branch names a cause. "other" stays in the code set only so an older
    ledger row still validates; a live failure never lands there, because the
    reader was being told "unclassified fault" for faults we can separate: an
    unreviewed HTTP status, a TLS handshake, a connection cut mid-read.
    """
    if isinstance(exc, HTTPError):
        code = f"http_{exc.code}"
        return code if code in SOURCE_FAILURE_CODES else "http_unexpected_status"
    if isinstance(exc, ET.ParseError):
        return "rss_xml_malformed"
    if isinstance(exc, TimeoutError):
        return "network_timeout"
    if isinstance(exc, (ssl.SSLError, ssl.CertificateError)):
        return "tls_handshake_failed"
    if isinstance(exc, http.client.IncompleteRead):
        return "incomplete_read"
    if isinstance(exc, URLError):
        if isinstance(exc.reason, (ssl.SSLError, ssl.CertificateError)):
            return "tls_handshake_failed"
        return "upstream_network_error"
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError,
                        http.client.RemoteDisconnected)):
        return "connection_reset"
    if isinstance(exc, ConnectionError):
        return "upstream_network_error"
    if type(exc) in (ValueError, RuntimeError):
        code = str(exc)
        return code if code in SOURCE_FAILURE_CODES else "unexpected_client_error"
    return "unexpected_client_error"


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise RuntimeError("feed_redirect_blocked")


def is_publisher_link(url: str, approved_hosts: list[str]) -> bool:
    try:
        value = urlsplit(url)
        return (value.scheme == "https"
                and value.hostname in approved_hosts
                and (value.port is None or value.port == 443)
                and not value.username and not value.password)
    except (ValueError, TypeError, AttributeError):
        return False


def canonical_url(url: str) -> str:
    value = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(value.query)
             if not k.lower().startswith("utm_")
             and k.lower() not in {"fbclid", "gclid"}]
    return urlunsplit(("https", value.netloc.lower(), value.path.rstrip("/") or "/",
                       urlencode(query), ""))


def article_id(url: str) -> str:
    return hashlib.sha256(canonical_url(url).encode("utf-8")).hexdigest()[:24]


# Keep saved Ministry phrases unchanged. Normalize native RSS TYPOGRAPHY only
# for matching: Arabic diacritics/tatweel and common Alef variants. Do not
# introduce broad 'اقتصاد' or 'تنمية' keywords on the owner's behalf.
_ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_ARABIC_ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})
_DC_DATE = "{http://purl.org/dc/elements/1.1/}date"


def _native_text(raw: str) -> str:
    """Strip publisher RSS HTML tags and entities; no HTML becomes evidence."""
    value = html.unescape(raw)
    value = re.sub(r"<[^>]*>", " ", value)
    return " ".join(value.split())


def _matchable_arabic(value: str) -> str:
    value = unicodedata.normalize("NFKC", _native_text(value))
    value = _ARABIC_DIACRITICS.sub("", value).translate(_ARABIC_ALEF)
    return " ".join(value.casefold().split())


def _ministry_term_present(value: str, saved_keywords: list[str]) -> bool:
    text = _matchable_arabic(value)
    return any(
        bool(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text))
        for keyword in saved_keywords if (phrase := _matchable_arabic(keyword))
    )


def _item_declares_no_date(node, kind: str = "rss") -> bool:
    """True only when the item carries no date element at all.

    An item with no publication date cannot belong in an hourly report, so it
    is skipped and counted rather than failing the whole source. An element
    that is present but empty, malformed, or without a timezone is a defect
    and still fails the source: no date is ever assigned, inferred or borrowed.
    """
    fields = ["pubDate", _DC_DATE]
    if kind == "feed":
        fields += [_ATOM + "published", _ATOM + "updated"]
    return not any(node.find(field) is not None for field in fields)


def _publisher_timestamp(node) -> tuple[datetime, str] | None:
    """Never invent timezone or treat RSS fetch time as publication time.

    Prefer publisher-owned RSS pubDate; support a standards-based Dublin
    Core dc:date only when pubDate is completely absent. If a supplied
    pubDate is malformed, refuse instead of silently switching identities.
    """
    original = (node.findtext("pubDate") or "").strip()
    if original:
        try:
            timestamp = parsedate_to_datetime(original)
        except (ValueError, TypeError, OverflowError, IndexError):
            return None
        if timestamp is None or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            return None
        return timestamp, original
    dc = (node.findtext(_DC_DATE) or "").strip()
    if not dc:
        return None
    try:
        timestamp = datetime.fromisoformat(dc.replace("Z", "+00:00"))
    except (ValueError, TypeError, OverflowError):
        return None
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return None
    return timestamp, format_datetime(timestamp)


_ATOM = "{http://www.w3.org/2005/Atom}"
# A few publishers emit HTML named entities that XML does not define, which
# makes an otherwise readable feed unparseable. Only this fixed set is
# normalised, to the equivalent numeric reference, so the character itself is
# preserved and nothing is repaired beyond it. Every substitution is counted,
# named and logged, and the report says so.
#
# &nbsp; was the first: almasryalyoum sent it four times. &zwnj; (zero-width
# non-joiner) was added on 31 December 2026, named by the RASD_SOURCE_FAILED
# diagnostic from run 52960713536: line=39 col=36 bytes=13164 entity=zwnj
# same_on_retry=1. It is deterministic publisher output, not a transient
# network fault, and the full parse must still succeed before the feed is ok.
NAMED_ENTITY_NORMALISATIONS = (("&nbsp;", "&#160;"), ("&zwnj;", "&#8204;"))


def normalise_named_entities(data: bytes) -> tuple[bytes, int]:
    """Rewrite only the named entities XML cannot parse. Returns (data, count)."""
    if not isinstance(data, bytes):
        return data, 0
    total = 0
    for name, replacement in NAMED_ENTITY_NORMALISATIONS:
        count = data.count(name.encode("ascii"))
        if count:
            data = data.replace(name.encode("ascii"), replacement.encode("ascii"))
            total += count
    return data, total


# The two remaining ways a publisher's document stops being XML, both of which
# have a repair that changes nothing a reader sees:
#   1. a bare & that is not an entity or character reference ("AT&T" in a
#      title). Escaping it to &amp; renders the same character.
#   2. an XML-illegal control character (C0 other than tab, newline, carriage
#      return), which has no meaning in text and is dropped.
# Nothing else is rewritten. A document that still fails after both repairs
# reports its own kind and is left alone.
# An entity-SHAPED reference is never escaped, even when XML does not define
# it: "&laquo;" is the publisher meaning a guillemet, and escaping it would put
# the literal text "&laquo;" in front of the reader. Those keep failing as
# undefined_entity, which is the reviewed table's business, not this one's.
_BARE_AMPERSAND = re.compile(
    rb"&(?!(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{0,31});)")
# A CDATA section or a comment is literal text: an "&" inside it is already
# what the reader sees, and escaping it would put "&amp;" in front of them.
# TechCrunch and Egyptian Streets both publish "&" inside CDATA and parse
# fine untouched, so the escape applies only outside these blocks.
_PROTECTED_BLOCKS = re.compile(rb"<!\[CDATA\[.*?\]\]>|<!--.*?-->", re.S)
_ILLEGAL_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


# Content appended after the feed's own closing tag. Only a document that
# parses completely is truncated, and only when the discarded bytes hold no
# item at all: a trailing <item> or <entry> could be a real story, so that case
# fails the source exactly as it did before.
_ROOT_CLOSE = re.compile(rb"</(?:rss|feed|rdf:RDF)\s*>", re.I)


def drop_trailing_junk(data: bytes) -> tuple[bytes, int]:
    """Drop content a publisher appended after the feed's closing tag.

    Returns (data, dropped_bytes). The data is returned untouched unless the
    document up to the last root close parses on its own and the discarded tail
    carries neither <item nor <entry.
    """
    if not isinstance(data, bytes):
        return data, 0
    closes = list(_ROOT_CLOSE.finditer(data))
    if not closes:
        return data, 0
    head = data[:closes[-1].end()]
    tail = data[closes[-1].end():]
    if not tail.strip():
        return data, 0
    lowered = tail.lower()
    if b"<item" in lowered or b"<entry" in lowered:
        return data, 0
    try:
        ET.fromstring(head)
    except ET.ParseError:
        return data, 0
    return head, len(tail)


def repair_xml_tokens(data: bytes) -> tuple[bytes, dict]:
    """Apply only the two text-preserving repairs. Returns (data, counts)."""
    counts = {"bare_ampersand": 0, "control_character": 0}
    if not isinstance(data, bytes):
        return data, counts
    # Escape the ampersand first: doing it after removing control characters
    # could turn "&<ctrl>amp;" into a valid reference and invent a meaning.
    # Only outside CDATA and comments, where "&" is already literal text.
    pieces = []
    position = 0
    bare = 0
    for block in _PROTECTED_BLOCKS.finditer(data):
        segment, found = _BARE_AMPERSAND.subn(b"&amp;", data[position:block.start()])
        pieces.append(segment)
        pieces.append(block.group(0))
        bare += found
        position = block.end()
    segment, found = _BARE_AMPERSAND.subn(b"&amp;", data[position:])
    pieces.append(segment)
    bare += found
    data = b"".join(pieces)
    counts["bare_ampersand"] = bare
    data, control = _ILLEGAL_CONTROL.subn(b"", data)
    counts["control_character"] = control
    return data, counts


# A fixed name for the kind of XML failure, from Expat's own numeric code.
# The parser's message is never printed: only this reviewed table, and a
# number for a code outside it, so an unknown failure still names itself
# without any publisher text reaching the log.
_XML_PARSE_ERROR_KINDS = {
    1: "out_of_memory", 3: "no_element", 4: "invalid_token",
    6: "partial_character", 7: "mismatched_tag", 8: "duplicate_attribute",
    9: "junk_after_document", 11: "undefined_entity", 19: "bad_encoding",
    20: "unclosed_cdata", 30: "bad_xml_declaration",
}


def xml_parse_error_kind(code) -> str:
    """The reviewed name of an Expat error code, or other:<code> if unseen."""
    if type(code) is not int:
        return ""
    name = _XML_PARSE_ERROR_KINDS.get(code)
    return name if name else "other:%d" % code


_ENTITY_TOKEN = re.compile(rb"&([A-Za-z][A-Za-z0-9]{0,24});")
_XML_BUILTIN_ENTITIES = frozenset({b"amp", b"lt", b"gt", b"quot", b"apos"})


def first_undefined_entity(data: bytes) -> str:
    """Name the first named entity XML cannot resolve, or "" when there is none.

    A bounded diagnostic: the token is matched against a fixed alphabet and
    length, so no publisher text can reach the log through it.
    """
    if not isinstance(data, bytes):
        return ""
    for match in _ENTITY_TOKEN.finditer(data):
        name = match.group(1)
        if name not in _XML_BUILTIN_ENTITIES:
            return name.decode("ascii")
    return ""


_FEED_KINDS = frozenset({"rss", "feed"})


def _feed_kind(root) -> str:
    """Accept a reviewed RSS 2.0 document or a reviewed Atom document only."""
    kind = root.tag.rsplit("}", 1)[-1]
    if kind not in _FEED_KINDS:
        raise ValueError("not_rss")
    return kind


def _feed_items(root, kind):
    if kind == "feed":
        return root.findall(_ATOM + "entry")
    return root.findall("./channel/item")


def _item_title(node, kind) -> str:
    if kind == "feed":
        return (node.findtext(_ATOM + "title") or "").strip()
    return (node.findtext("title") or "").strip()


def _item_link(node, kind) -> str:
    if kind != "feed":
        return (node.findtext("link") or "").strip()
    for link in node.findall(_ATOM + "link"):
        if (link.get("rel") or "alternate") == "alternate" and (link.get("href") or "").strip():
            return link.get("href").strip()
    return ""


def _item_description(node, kind) -> str:
    if kind != "feed":
        return node.findtext("description") or ""
    parts = []
    for tag in (_ATOM + "summary", _ATOM + "content"):
        element = node.find(tag)
        if element is not None and element.text:
            parts.append(element.text)
    return " ".join(parts)


def _atom_timestamp(node):
    """Atom published/updated, only when it carries an explicit offset."""
    for tag in (_ATOM + "published", _ATOM + "updated"):
        raw = (node.findtext(tag) or "").strip()
        if not raw:
            continue
        try:
            timestamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            return None
        return timestamp, raw
    return None


def parse_rss(data: bytes, feed: dict, keywords: list[str], now=None, recent_hours=72, *, require_complete_items=False) -> tuple[int, list[dict]]:
    """Match saved Ministry phrases in native publisher title OR excerpt.

    RSS is a bounded CURRENT feed, not a full publisher archive. Only
    explicitly timezone-aware publication dates may become report stories.
    """
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("DTD_or_entity_forbidden")
    root = ET.fromstring(data)
    kind = _feed_kind(root)
    verified_dates = {}
    def publisher_timestamp(node):
        # Every SELECTED news article must have a timezone-aware publisher
        # timestamp. Masrawy's RSS omits its zone, so corroborate each
        # RELEVANT article with the publisher's own NewsArticle JSON-LD
        # (exact title and same wall clock). Never infer Cairo/UTC.
        # Unrelated items receive strict RSS format validation below, with
        # no article-page fetch or inclusion in a report.
        if node in verified_dates:
            return verified_dates[node]
        dated = _atom_timestamp(node) if kind == "feed" else _publisher_timestamp(node)
        # A feed that declares its publisher wall clock zone (publisher_wallclock)
        # labels local time as GMT. Correct it here, before any fail-closed date
        # check, and never for a feed that does not declare the zone.
        if dated is not None and feed.get("rss_wallclock_timezone"):
            dated = wallclock_pubdate(dated[1], feed["rss_wallclock_timezone"])
        if dated is None and feed.get("id") == "masrawy":
            from masrawy_original_date import original_pubdate
            try:
                dated = original_pubdate(
                    (node.findtext("link") or "").strip(),
                    (node.findtext("title") or "").strip(),
                    (node.findtext("pubDate") or "").strip())
            except (ValueError, RuntimeError):
                dated = None
        verified_dates[node] = dated
        return dated

    # The Stage2 ORIGINAL Word must not silently lose publisher entries
    # merely because a syntactically valid RSS feed contains an incomplete
    # item. The older public headline preview retains its filter semantics.
    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("naive_monitor_clock_forbidden")
    now = now.astimezone(timezone.utc)
    if require_complete_items:
        if kind == "rss" and root.find("channel") is None:
            raise ValueError("rss_channel_unverifiable")
        identities = {}
        items = _feed_items(root, kind)
        future_count = 0
        dateless = 0
        for item in items:
            title = _item_title(item, kind)
            link = _item_link(item, kind)
            if not title or not is_publisher_link(link, feed["allowed_article_hosts"]):
                raise ValueError("rss_original_item_identity_unverifiable")
            # Scoping, not salvage: an item with no date at all cannot be
            # placed in an hour, so it is skipped and counted. Identity was
            # checked first, so a foreign link still fails the source.
            if _item_declares_no_date(item, kind):
                dateless += 1
                continue
            # The original Masrawy RSS has unzoned pubDate. Fetching EVERY
            # unrelated article's HTML made one unrelated NewsArticle
            # discrepancy block all ministry coverage (confirmed Nov 17
            # original RSS: one hold out of 10 items, zero ministry matches).
            # Do not relax the requirement for any relevant/published item.
            description = _native_text(
                _item_description(item, kind)[:3500])[:850]
            relevant = (_ministry_term_present(title[:300], keywords)
                        or _ministry_term_present(description, keywords))
            timestamp_for_check = None
            if feed.get("id") == "masrawy" and not relevant:
                verified = _publisher_timestamp(item)
                if verified is not None:
                    # A future valid timezone-aware RSS date is itself proof.
                    date_identity = verified[1]
                    timestamp_for_check = verified[0]
                else:
                    # Syntax check only. No timezone is inferred, no original
                    # page is fetched, and this item CANNOT enter a report.
                    raw_date = (item.findtext("pubDate") or "").strip()
                    try:
                        datetime.strptime(raw_date, "%m/%d/%Y %I:%M:%S %p")
                    except ValueError:
                        raise ValueError(
                            "rss_original_item_date_unverifiable") from None
                    date_identity = raw_date
            else:
                dated = publisher_timestamp(item)
                if dated is None:
                    raise ValueError("rss_original_item_date_unverifiable")
                date_identity = dated[1]
                timestamp_for_check = dated[0]
            if (timestamp_for_check is not None
                    and timestamp_for_check.astimezone(timezone.utc)
                    > now + timedelta(minutes=30)):
                future_count += 1
                if relevant:
                    raise ValueError("rss_original_item_future_date")
            # Conflicting duplicate URLs cannot be silently resolved by
            # relevance filtering or first-wins deduplication.
            key = canonical_url(link)
            signature = (title, date_identity)
            if key in identities and identities[key] != signature:
                raise ValueError("rss_original_duplicate_conflict")
            identities[key] = signature
        # A nonempty feed consisting entirely of future-dated entries
        # cannot establish healthy current coverage. Do not guess offsets.
        if items and future_count == len(items):
            raise ValueError("rss_original_item_future_date")
        if dateless:
            if dateless == len(items):
                # Nothing in the feed can be placed in an hour.
                raise ValueError("rss_original_item_date_unverifiable")
            share = dateless / len(items)
            print("::warning::RASD_ITEM_SKIPPED_NO_DATE feed=%s skipped=%d"
                  " considered=%d share=%.2f"
                  % (feed["id"], dateless, len(items) - dateless, share),
                  flush=True)
            if share > 1 / 3:
                # The feed has changed shape: that is a config question, not
                # a routine skip.
                print("::warning::RASD_FEED_SHAPE_CHANGED feed=%s skipped=%d"
                      " share=%.2f" % (feed["id"], dateless, share), flush=True)
    # Owner-approved documented external date conflict: keep fetching and
    # validating the feed, but no admission or healthy claim until original
    # publisher evidence resolves the conflict and the explicit hold is lifted.
    if feed.get("publication_date_conflict_hold") is True:
        raise ValueError("rss_original_publisher_date_conflict_hold")
    eligible, matched, ids = 0, [], set()
    for node in _feed_items(root, kind):
        title = _item_title(node, kind)[:300]
        url = _item_link(node, kind)
        if not title or not is_publisher_link(url, feed["allowed_article_hosts"]):
            continue
        eligible += 1
        # Publisher-owned description may contain a saved phrase absent in
        # the headline. It is never substituted for a source-page screenshot.
        description = _native_text(_item_description(node, kind)[:3500])[:850]
        title_match = _ministry_term_present(title, keywords)
        description_match = _ministry_term_present(description, keywords)
        if not title_match and not description_match:
            continue
        dated = publisher_timestamp(node)
        if dated is None:
            continue
        timestamp, published = dated
        if not (now - timedelta(hours=recent_hours) <= timestamp.astimezone(timezone.utc)
                <= now + timedelta(minutes=30)):
            continue
        item_id = article_id(url)
        if item_id in ids:
            continue
        ids.add(item_id)
        matched.append({
            "id": item_id, "source": feed["name"],
            "headline": title, "url": url, "published": published,
            "publisher_excerpt": description,
            "match_origin": "title" if title_match else "publisher_description",
        })
    return eligible, matched


def recover_hapi_titled_items(data, feed, keywords, now, recent_hours):
    """Recover only independently valid items from a structurally valid Hapi RSS.

    An untitled original entry is quarantined, never repaired or reported.
    The source MUST remain failed/PARTIAL; strict parse_rss remains unchanged.
    Reject malformed XML, unsafe URLs, ambiguous dates or duplicate identities.
    """
    if (feed.get("id") != "hapi"
            or feed.get("url") != "https://hapijournal.com/feed/"
            or set(feed.get("allowed_article_hosts", [])) !=
                {"hapijournal.com", "www.hapijournal.com"}
            or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper()):
        raise ValueError("rss_original_item_identity_unverifiable")
    root = ET.fromstring(data)
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("rss_channel_unverifiable")
    seen = set()
    quarantined = []
    for node in channel.findall("item"):
        url = (node.findtext("link") or "").strip()
        if not is_publisher_link(url, feed["allowed_article_hosts"]):
            raise ValueError("rss_original_item_identity_unverifiable")
        key = canonical_url(url)
        if key in seen:
            raise ValueError("rss_original_duplicate_conflict")
        seen.add(key)
        dated = _publisher_timestamp(node)
        if dated is None:
            raise ValueError("rss_original_item_date_unverifiable")
        if dated[0].astimezone(timezone.utc) > now + timedelta(minutes=30):
            raise ValueError("rss_original_item_future_date")
        if not (node.findtext("title") or "").strip():
            quarantined.append(node)
    if not quarantined or len(quarantined) == len(seen):
        raise ValueError("rss_original_item_identity_unverifiable")
    # Temporary in-memory subset only. No repair of publisher XML or title.
    for node in quarantined:
        channel.remove(node)
    count, rows = parse_rss(ET.tostring(root, encoding="utf-8"), feed,
                           keywords, now, recent_hours,
                           require_complete_items=True)
    return count, rows, len(quarantined)


def read_feed(url: str, size_limit: int) -> bytes:
    """Hardcoded, reviewed domain: never follow redirects or read unlimited content."""
    if url not in APPROVED_FEED_URLS and url != MASRY_SUPPLEMENT:
        raise ValueError("feed_endpoint_not_reviewed")
    request = Request(url, headers={"User-Agent": "RASD-Cloud-Public-Monitor/0.1"})
    with build_opener(RejectRedirect()).open(request, timeout=20) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("feed_http_or_redirect_error")
        data = response.read(size_limit + 1)
        # Some publishers send a gzip body without urllib decoding it (UN News
        # does). Decode the container here so the XML parser sees the document.
        # The limit applies to the decompressed bytes and caps the expansion,
        # so a compressed bomb cannot grow past it.
        if data[:2] == b"\x1f\x8b":
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
                    data = archive.read(size_limit + 1)
            except (OSError, EOFError) as exc:
                raise ValueError("rss_gzip_decode_failed") from exc
        if len(data) > size_limit:
            raise ValueError("rss_size_limit_exceeded")
        return data


MASRY_PRIMARY = "https://www.almasryalyoum.com/rss/rssfeeds"
MASRY_SUPPLEMENT = "https://www.almasryalyoum.com/rss/rssfeed"


def apply_masry_supplement(config, sources, discovered, checked, fetch):
    """Additional first-party feed, same approved publisher, forward-only.

    Never replace primary inventory or claim a failed feed is healthy. A
    supplement failure leaves primary candidates available but marks PARTIAL.
    Both feeds keep the unchanged complete-item and downstream capture gates.
    """
    raw = config.get("almasry_supplement_activation_utc")
    if raw is None:
        return
    if not isinstance(raw, str) or not raw.endswith("Z"):
        raise ValueError("invalid_masry_supplement_activation")
    activation = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if checked < activation:
        return
    feeds = [f for f in config["feeds"] if f["id"] == "almasryalyoum"]
    records = [r for r in sources if r["feed_id"] == "almasryalyoum"]
    if not feeds and not records:
        return
    if (len(feeds) != 1 or len(records) != 1
            or feeds[0]["url"] != MASRY_PRIMARY
            or set(feeds[0]["allowed_article_hosts"]) !=
                {"almasryalyoum.com", "www.almasryalyoum.com"}):
        raise ValueError("masry_supplement_scope_hold")
    f, r = feeds[0], records[0]
    r["supplement_status"] = "failed"
    r["supplement_verified_links"] = 0
    r["supplement_new_candidates"] = 0
    # Do not use a second route to evade a publisher refusal or rate limit.
    if r.get("error_code") in {"http_401", "http_403", "http_429",
                               "feed_redirect_blocked"}:
        return
    def hold(code):
        # Keep the more specific primary failure if already degraded.
        if r["status"] == "ok":
            r.update(status="failed", error="ValueError", error_code=code)
    try:
        data = fetch(MASRY_SUPPLEMENT, config["max_feed_bytes"])
        n, rows = parse_rss(data, {**f, "url": MASRY_SUPPLEMENT},
                            config["keywords"], checked,
                            config["recent_hours"], require_complete_items=True)
        if n == 0:
            raise ValueError("rss_supplement_coverage_hold")
        existing = {x["id"]: x for x in discovered}
        conflict = set()
        added = []
        for row in rows:
            previous = existing.get(row["id"])
            if previous is not None:
                if (previous["headline"] != row["headline"] or
                        parsedate_to_datetime(previous["published"]) !=
                        parsedate_to_datetime(row["published"])):
                    conflict.add(row["id"])
                continue
            if activation <= parsedate_to_datetime(row["published"]) <= checked:
                added.append(row)
        if conflict:
            # Conflicting dates/titles are never admitted from either path.
            discovered[:] = [x for x in discovered if x["id"] not in conflict]
            hold("rss_supplement_identity_conflict")
            return
        discovered.extend(added)
        r.update(supplement_status="ok", supplement_verified_links=n,
                 supplement_new_candidates=len(added))
    except Exception:
        hold("rss_supplement_coverage_hold")


# Google's news search endpoint throttles a burst of queries with HTTP 429,
# and answers HTTP 503 for the same burst throttle once it has already started
# refusing. It is the only source family that recovers from a short pause, so
# one spaced retry is allowed for it and for nothing else; every other 429
# stays a hold, and every other publisher keeps the short transient retry.
# The 23:00Z run on 23 Dec answered 429 on a ministry search feed and did not
# recover after an 8s pause, while the 21:00Z run did recover after 8s. The
# throttle lasts longer than 8s sometimes, so the single retry waits longer,
# still bounded, and only for Google's own search feeds.
GOOGLE_NEWS_RATE_LIMIT_RETRY_SECONDS = 20.0
GOOGLE_NEWS_FEED_SPACING_SECONDS = 1.5


def inspect(config: dict, fetch=read_feed, now=None, *, article_limit: int = 15, require_complete_items: bool = False) -> dict:
    # The default preserves the original compact public monitoring response.
    # Reporting can explicitly request a larger validated pool before it sorts
    # by publisher publication time and selects the 15 newest headlines.
    if not isinstance(article_limit, int) or not 1 <= article_limit <= 200:
        raise ValueError("invalid_rss_article_limit")
    checked = datetime.now(timezone.utc) if now is None else now
    if checked.tzinfo is None or checked.utcoffset() is None:
        raise ValueError("naive_monitor_clock_forbidden")
    checked = checked.astimezone(timezone.utc)
    sources = []
    discovered = []
    ids = set()
    google_news_polled = False
    for feed in config["feeds"]:
        if feed.get("google_news") is True:
            # Space the search-feed queries out instead of firing four of them
            # back to back from one runner address.
            if google_news_polled:
                sleep(GOOGLE_NEWS_FEED_SPACING_SECONDS)
            google_news_polled = True
        record = {"feed_id": feed["id"], "status": "failed",
                  "verified_links": 0, "headline_matches": 0,
                  "description_matches": 0}
        prior_malformed_sha = None
        for attempt in range(2):
            data = None
            try:
                data = fetch(feed["url"], config["max_feed_bytes"])
                raw_data = data
                data, entity_count = normalise_named_entities(data)
                data, repaired = repair_xml_tokens(data)
                if repaired["bare_ampersand"] or repaired["control_character"]:
                    record["xml_tokens_repaired"] = repaired
                    print("::warning::RASD_XML_TOKEN_REPAIRED feed=%s"
                          " bare_ampersand=%d control_character=%d"
                          % (feed["id"], repaired["bare_ampersand"],
                             repaired["control_character"]),
                          flush=True)
                data, trailing = drop_trailing_junk(data)
                if trailing:
                    record["xml_trailing_dropped"] = trailing
                    print("::warning::RASD_XML_TRAILING_DROPPED feed=%s"
                          " bytes=%d" % (feed["id"], trailing), flush=True)
                if entity_count:
                    record["xml_entities_normalised"] = entity_count
                    # Name the entity that was rewritten instead of assuming
                    # it was nbsp: the log has to say what actually happened.
                    rewritten = [
                        name.strip("&;") for name, _ in NAMED_ENTITY_NORMALISATIONS
                        if isinstance(raw_data, bytes)
                        and raw_data.count(name.encode("ascii"))]
                    print("::warning::RASD_XML_ENTITY_NORMALISED feed=%s"
                          " count=%d entity=%s"
                          % (feed["id"], entity_count,
                             "+".join(rewritten) or "-"),
                          flush=True)
                if feed.get("google_news") is True:
                    from google_news import parse_search_feed
                    count, matches, google_held = parse_search_feed(
                        data, feed, config["keywords"], checked,
                        config["recent_hours"])
                    for row in matches:
                        row["id"] = article_id(row["url"])
                    matches = [row for row in matches if row["id"]]
                    for row in google_held:
                        print("::warning::RASD_GOOGLE_NEWS_HOLD"
                              " publisher=%r reason=%s"
                              % (row.get("publisher_host") or "unknown",
                                 row.get("reason", "other")), flush=True)
                else:
                    count, matches = parse_rss(
                        data, feed, config["keywords"], checked,
                        config["recent_hours"],
                        require_complete_items=require_complete_items)
                record.update(
                    status="ok", verified_links=count,
                    headline_matches=len(matches),
                    description_matches=sum(
                        row.get("match_origin") == "publisher_description"
                        for row in matches),
                )
                if require_complete_items and feed.get("id") == "masrawy":
                    # This is exact about the proof boundary: RSS formatting
                    # for unrelated items, original page timestamps for
                    # every article matching the saved ministry phrases.
                    record["date_verification_scope"] = (
                        "original_page_for_relevant_items_only")
                record.pop("error", None)
                record.pop("error_code", None)
                for entry in matches:
                    if entry["id"] not in ids:
                        discovered.append(entry)
                        ids.add(entry["id"])
                break
            except Exception as exc:
                # Report only bounded machine-readable diagnostics; never
                # propagate server body, URL parameters or exception text.
                record["error"] = type(exc).__name__
                record["error_code"] = safe_source_failure_code(exc)
                if (require_complete_items and isinstance(data, bytes)
                        and record["error_code"] == "rss_original_item_identity_unverifiable"
                        and feed.get("id") == "hapi"):
                    try:
                        count, matches, quarantined = recover_hapi_titled_items(
                            data, feed, config["keywords"], checked,
                            config["recent_hours"])
                    except (ValueError, ET.ParseError):
                        pass  # Keep original failure; no partial salvage.
                    else:
                        # Source remains failed. Downstream PARTIAL reporting
                        # can use individually validated stories, never the
                        # untitled entry, and still requires original screenshots.
                        record.update(verified_links=count,
                                      headline_matches=len(matches),
                                      description_matches=sum(
                                          x.get("match_origin") == "publisher_description"
                                          for x in matches),
                                      quarantined_untitled_items=quarantined)
                        for entry in matches:
                            if entry["id"] not in ids:
                                discovered.append(entry)
                                ids.add(entry["id"])
                        break
                if isinstance(exc, ET.ParseError) and isinstance(data, bytes):
                    # Numeric Expat error code/position and two-read digest
                    # equality are safe diagnostics. NEVER include raw XML,
                    # item text, article URLs, publisher response snippets,
                    # arbitrary exception string or full payload SHA.
                    code = getattr(exc, "code", None)
                    line, column = getattr(exc, "position", (0, 0))
                    record["xml_error_code"] = (
                        code if type(code) is int and 1 <= code <= 99 else None)
                    record["xml_error_kind"] = xml_parse_error_kind(
                        record["xml_error_code"])
                    record["xml_error_line"] = (
                        line if type(line) is int and 0 <= line <= 100_000
                        else None)
                    record["xml_error_column"] = (
                        column if type(column) is int and 0 <= column <= 100_000
                        else None)
                    record["malformed_rss_length"] = len(data)
                    prefix = data.lstrip()[:128].lower()
                    record["xml_input_looked_like_html"] = prefix.startswith(
                        (b"<html", b"<!doctype html"))
                    record["xml_input_looked_like_rss"] = prefix.startswith(
                        (b"<?xml", b"<rss"))
                    digest = hashlib.sha256(data).digest()
                    if attempt == 1 and prior_malformed_sha is not None:
                        record["identical_bad_xml_on_retry"] = (
                            digest == prior_malformed_sha)
                    elif attempt == 0:
                        prior_malformed_sha = digest
                record["http_status"] = (
                    exc.code if isinstance(exc, HTTPError)
                    and exc.code in {301, 302, 303, 307, 308, 400, 401, 403, 404, 408, 429,
                                     500, 502, 503, 504}
                    else None
                )
                # One bounded retry only for transient upstream/network
                # errors. HTTP 429 is an explicit publisher rate-limit and is
                # respected everywhere except Google's own news search feed,
                # which throttles a burst and clears after a pause. Respect
                # 403, redirects, unsafe endpoint and invalid publisher data by
                # holding the source.
                transient = isinstance(exc, (ET.ParseError, TimeoutError, URLError, ConnectionError))
                if isinstance(exc, URLError) and isinstance(exc.reason, ssl.SSLError):
                    transient = False
                if isinstance(exc, HTTPError):
                    # Edge/gateway faults deserve the same single retry as a
                    # 500: Cloudflare answers 520-526 when its edge cannot
                    # complete the origin request, and a second attempt
                    # usually clears it.
                    transient = exc.code in {500, 502, 503, 504,
                                             520, 521, 522, 523, 524, 525,
                                             526, 530}
                    if exc.code == 429 and feed.get("google_news") is True:
                        transient = True
                if not transient or attempt == 1:
                    break
                if isinstance(exc, ET.ParseError):
                    # The publisher sometimes serves malformed transient XML
                    # and immediately recovers. A rapid identical re-request
                    # can hit the same bad upstream response. Wait once;
                    # never repair publisher text, skip bad XML items, or
                    # claim the source healthy until a second FULL parse.
                    record["rss_parse_retry_delayed"] = True
                    sleep(1.25)
                elif isinstance(exc, HTTPError) and (
                        exc.code == 429
                        or (exc.code == 503 and feed.get("google_news") is True)):
                    # Only Google's search feed reaches here: wait long enough
                    # for the burst throttle to clear, then re-request once.
                    # Its 503 is the same burst throttle as its 429, so it gets
                    # the same pause instead of the short transient retry.
                    record["google_news_rate_limit_retry_delayed"] = True
                    # The status code separates Google's 429 from its 503
                    # without ever printing a URL, header or response body.
                    print("::warning::RASD_GOOGLE_NEWS_RATE_LIMIT_RETRY"
                          " feed=%s status=%d attempt=%d"
                          % (feed["id"], exc.code, attempt + 2), flush=True)
                    sleep(GOOGLE_NEWS_RATE_LIMIT_RETRY_SECONDS)
                else:
                    # Avoid an immediate repeat of the same transient connection.
                    # Same endpoint, bounded once; no fallback transport or bypass.
                    record["network_retry_delayed"] = True
                    sleep(1.25)
        if record["status"] != "ok":
            # A body that starts as an HTML page is not a broken feed. Set the
            # flag from the bytes themselves so it is true on every failure
            # path, including the DTD guard that refuses an HTML page early.
            body = data if isinstance(data, bytes) else b""
            if (record.get("xml_input_looked_like_html") is not True
                    and body.lstrip()[:64].lower().startswith(
                        (b"<html", b"<!doctype html"))):
                record["xml_input_looked_like_html"] = True
            # Bounded diagnostic only: feed id and reviewed code, never the
            # publisher's response text, URL parameters or exception string.
            # html=1 means the response was an HTML page, not a feed: the
            # difference between "the publisher was down" and "the feed is
            # broken". Only a flag, never the body.
            # The next malformed payload must name its own defect: which
            # entity XML could not resolve, where the parser stopped, how many
            # bytes arrived, and whether the retry got the identical bytes.
            # Every value is a reviewed code or a bounded token, never text.
            line = record.get("xml_error_line")
            column = record.get("xml_error_column")
            # A 429 or a timeout carries no document at all. Printing 0 would
            # read as "an empty document", which is a different fault.
            length = record.get("malformed_rss_length")
            if type(length) is not int:
                length = len(body) if body else None
            print("::warning::RASD_SOURCE_FAILED feed=%s reason=%s html=%d"
                  " line=%s col=%s bytes=%s entity=%s xml=%s"
                  " same_on_retry=%d error=%s"
                  % (record["feed_id"], record.get("error_code") or "other",
                     1 if record.get("xml_input_looked_like_html") else 0,
                     line if type(line) is int else "-",
                     column if type(column) is int else "-",
                     length if type(length) is int else "-",
                     first_undefined_entity(body) or "-",
                     record.get("xml_error_kind") or "-",
                     1 if record.get("identical_bad_xml_on_retry") else 0,
                     record.get("error") or "-"),
                  flush=True)
        sources.append(record)
    if require_complete_items:
        apply_masry_supplement(config, sources, discovered, checked, fetch)
    if not sources or all(item["status"] == "failed" for item in sources):
        raise RuntimeError("all_public_RSS_sources_failed")
    return {
        "kind": "manual_public_RSS_dry_run",
        "checked_at_utc": checked.isoformat(),
        "public_verified_publisher_links": sum(s["verified_links"] for s in sources),
        "planning_headline_matches": len(discovered),
        # The preview is intentionally bounded; the full Word must inspect
        # this flag and HOLD rather than silently omit match #201 onward.
        "matched_article_pool_truncated": len(discovered) > article_limit,
        "native_description_matches": sum(
            row.get("match_origin") == "publisher_description"
            for row in discovered),
        "rss_feed_is_exhaustive_archive": False,
        "sources": sources,
        "matched_public_articles": discovered[:article_limit],
        "email_sent": False,
        "scheduler_enabled": False,
        "state_persistence_enabled": False,
        "limitations": ("Publisher-owned RSS title and short-description matching "
                        "against the exact saved Ministry of Planning terms. "
                        "RSS feeds expose a rolling/current inventory, NOT a complete "
                        "historical or whole-web archive. Date is the original "
                        "timezone-aware publisher timestamp, never fetch time. "
                        "Read-only scan does not persist cross-run deduplication."),
    }


def main():
    settings = json.loads(Path("sources.json").read_text(encoding="utf-8"))
    result = inspect(settings)
    out = Path("evidence") / "latest-probe.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
