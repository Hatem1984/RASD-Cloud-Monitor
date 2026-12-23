"""Google News search-feed intake that resolves every item to its publisher.

A Google News search feed is discovery only. Every delivered story must carry
the ORIGINAL publisher URL, so each matching item is resolved back to the
publisher article before it can enter a report. Resolution uses the same
endpoint the Google News page itself calls when a reader opens a headline:
the article page exposes a signature and timestamp, and the batchexecute call
returns the publisher URL. Nothing is inferred: an item whose redirect cannot
be resolved is held with a reason code and never delivered as a Google link.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

BATCH_URL = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
SEARCH_URL = "https://news.google.com/rss/search"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_ARTICLE_BYTES = 3_000_000
_SIGNATURE = re.compile(r'data-n-a-sg="([^"]+)"')
_TIMESTAMP = re.compile(r'data-n-a-ts="(\d+)"')
_RESULT_URL = re.compile(r'https?://(?!news\.google\.com)[^\\"]+')


def search_feed_url(query: str, *, hl: str = "ar", gl: str = "EG",
                    ceid: str = "EG:ar") -> str:
    """Exact reviewed Google News search endpoint for one ministry query."""
    return SEARCH_URL + "?" + urllib.parse.urlencode(
        {"q": query, "hl": hl, "gl": gl, "ceid": ceid})


def _fetch(url: str, *, data: bytes | None = None, timeout: int = 25) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if data is None:
        headers["Accept-Encoding"] = "gzip"
    else:
        headers["Content-Type"] = "application/x-www-form-urlencoded;charset=UTF-8"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_ARTICLE_BYTES)
        if body[:2] == b"\x1f\x8b":
            import gzip
            body = gzip.decompress(body)
        return body


# Google News throttles its redirect page under burst load. A transient
# failure here used to drop an article from an already-approved publisher, so
# retry a few times with a widening gap before giving up. HTTP 403/404 and
# unsafe targets are still never retried.
# A social platform is not a newsroom. Google News occasionally resolves an
# item to a Facebook page; that is a data-quality defect, not an outlet
# waiting for approval, so it is refused with its own reason code instead of
# being filed in the publisher-approval queue.
SOCIAL_PLATFORM_HOSTS = frozenset({
    "facebook.com", "instagram.com", "x.com", "twitter.com",
    "tiktok.com", "linkedin.com", "pinterest.com", "reddit.com",
})


def is_social_platform_host(host: str) -> bool:
    """True when a resolved publisher host belongs to a social platform."""
    if not isinstance(host, str) or not host:
        return False
    host = host.strip().lower().rstrip(".")
    return any(host == platform or host.endswith("." + platform)
               for platform in SOCIAL_PLATFORM_HOSTS)


GOOGLE_NEWS_REDIRECT_ATTEMPTS = 4
# A 429 or 503 from the redirect page is Google's burst throttle, and each
# attempt inside the window re-arms it. The 21:00Z run on 23 Dec showed a
# redirect answered 429 on all four attempts over 14s, so a throttled item
# gets a longer, still bounded, pause than a plain network error.
GOOGLE_NEWS_REDIRECT_THROTTLE_BACKOFF_SECONDS = (8.0, 16.0, 24.0)
# Google throttles a burst of article-redirect requests from one runner
# address. The search feeds are already spaced, but the redirects that follow
# a feed's matches were fired back to back, which is why one item failed with
# google_news_article_page_unavailable while the same publisher resolved in a
# quieter hour. Space them the same way as the feeds.
GOOGLE_NEWS_RESOLVE_SPACING_SECONDS = 1.5
GOOGLE_NEWS_REDIRECT_BACKOFF_SECONDS = (2.0, 4.0, 8.0)


def article_id(google_url: str) -> str | None:
    """The opaque article id inside a news.google.com/rss/articles/ link."""
    if not isinstance(google_url, str):
        return None
    marker = "/articles/"
    if "news.google.com" not in google_url or marker not in google_url:
        return None
    tail = google_url.split(marker, 1)[1]
    ident = tail.split("?", 1)[0].strip()
    return ident or None


def resolve_publisher_url(google_url: str, *, fetch=None) -> tuple[str | None, str]:
    """Return (publisher_url, reason). Reason is "ok" or a fixed code."""
    fetch = _fetch if fetch is None else fetch
    ident = article_id(google_url)
    if ident is None:
        return None, "google_news_article_id_missing"
    page = None
    last_error = ""
    attempts = 0
    for attempt in range(GOOGLE_NEWS_REDIRECT_ATTEMPTS):
        attempts = attempt + 1
        try:
            page = fetch(google_url).decode("utf-8", "replace")
            break
        except (urllib.error.URLError, OSError, ValueError) as exc:
            page = None
            # The HTTP status is the only way to tell Google's throttle
            # (429/503) from an item whose article page is really gone
            # (404/410) or a refusal (403). Only the number is printed.
            if isinstance(exc, urllib.error.HTTPError):
                last_error = "http_%d" % exc.code
            else:
                last_error = type(exc).__name__
            if attempt < GOOGLE_NEWS_REDIRECT_ATTEMPTS - 1:
                throttled = (isinstance(exc, urllib.error.HTTPError)
                             and exc.code in (429, 503))
                backoff = (GOOGLE_NEWS_REDIRECT_THROTTLE_BACKOFF_SECONDS
                           if throttled
                           else GOOGLE_NEWS_REDIRECT_BACKOFF_SECONDS)
                time.sleep(backoff[attempt])
    if page is None:
        print("::warning::RASD_GOOGLE_NEWS_FETCH_ERROR error=%s attempts=%d"
              % (last_error or "unknown", attempts), flush=True)
        return None, "google_news_article_page_unavailable"
    signature = _SIGNATURE.search(page)
    timestamp = _TIMESTAMP.search(page)
    if signature is None or timestamp is None:
        return None, "google_news_signature_unavailable"
    payload = json.dumps([[["Fbv4je", json.dumps([
        "garturlreq",
        [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1,
          None, None, None, None, None, 0, 1],
         "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
        ident, int(timestamp.group(1)), signature.group(1)])]]])
    try:
        body = fetch(BATCH_URL,
                     data=urllib.parse.urlencode({"f.req": payload}).encode()
                     ).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None, "google_news_batch_unavailable"
    match = _RESULT_URL.search(body)
    if match is None:
        return None, "google_news_target_unresolved"
    target = match.group(0).replace("\\u003d", "=").replace("\\u0026", "&")
    target = target.rstrip('",')
    if not target.startswith("https://"):
        return None, "google_news_target_not_https"
    return target, "ok"


def parse_search_feed(data: bytes, feed: dict, keywords: list[str], now: datetime,
                      recent_hours: int, *, resolve=None) -> tuple[int, list[dict], list[dict]]:
    """Match saved ministry phrases, then resolve each match to its publisher.

    Returns (eligible_count, matched_rows, held_rows). Held rows never enter a
    report; each carries a fixed reason code for the run log.
    """
    from monitor import _ministry_term_present, _native_text
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("naive_google_news_clock_forbidden")
    root = ET.fromstring(data)
    items = root.findall("./channel/item")
    matched, held, eligible = [], [], 0
    resolved = 0
    for item in items:
        title = _native_text(item.findtext("title") or "")[:300]
        link = (item.findtext("link") or "").strip()
        raw_date = (item.findtext("pubDate") or "").strip()
        source = item.find("source")
        source_host = ""
        source_name = ""
        if source is not None:
            source_host = (source.get("url") or "").strip()
            source_name = _native_text(source.text or "").strip()
        if not title or not link:
            continue

        eligible += 1
        if not (_ministry_term_present(title, keywords)):
            continue
        try:
            published = parsedate_to_datetime(raw_date)
        except (TypeError, ValueError, OverflowError):
            published = None
        if published is None or published.tzinfo is None:
            held.append({"headline": title, "reason": "google_news_date_unverifiable",
                         "publisher_host": source_host})
            continue
        if not (now - timedelta(hours=recent_hours) <= published.astimezone(timezone.utc)
                <= now + timedelta(minutes=30)):
            continue
        host = urllib.parse.urlsplit(source_host).hostname or ""
        # Google appends " - <outlet>" to every headline. The publisher page
        # carries the plain headline, so the suffix must not survive into the
        # screenshot identity check.
        for suffix in (source_name, host, host.replace("www.", "")):
            if not suffix:
                continue
            for dash in (" - ", " – ", " — "):
                tail = dash + suffix
                if title.endswith(tail):
                    title = title[: -len(tail)].strip()
                    break
        if not host:
            held.append({"headline": title, "reason": "google_news_source_host_missing",
                         "publisher_host": source_host})
            continue
        # Space the real redirect requests; an injected resolver in a test
        # never sleeps.
        if resolve is None:
            if resolved:
                time.sleep(GOOGLE_NEWS_RESOLVE_SPACING_SECONDS)
            resolved += 1
        url, reason = (resolve or resolve_publisher_url)(link)
        if url is None:
            held.append({"headline": title, "reason": reason,
                         "publisher_host": host})
            continue
        resolved_host = urllib.parse.urlsplit(url).hostname or ""
        if resolved_host != host and not resolved_host.endswith("." + host):
            held.append({"headline": title, "reason": "google_news_publisher_host_mismatch",
                             "publisher_host": resolved_host})
            continue
        if is_social_platform_host(resolved_host):
            held.append({"headline": title,
                         "reason": "google_news_social_platform_refused",
                         "publisher_host": resolved_host})
            continue
        from capture_public import approved_publisher_for_host
        if approved_publisher_for_host(resolved_host) is None:
            held.append({"headline": title, "reason": "google_news_publisher_not_approved",
                             "publisher_host": resolved_host})
            continue
        matched.append({
            "id": None,
            "source": source_name or host,
            "publisher_host": host,
            "feed_id": feed.get("id"),
            "headline": title,
            "url": url,
            "published": published.strftime("%a, %d %b %Y %H:%M:%S %z"),
            "publisher_excerpt": _native_text(item.findtext("description") or "")[:850],
            "match_origin": "title",
        })
    return eligible, matched, held
