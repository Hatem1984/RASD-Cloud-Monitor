"""Publisher wall clock for named feeds that label local time GMT.

Veto (vetogate.com) writes Cairo wall clock into its RSS ``pubDate``, its
channel ``lastBuildDate`` and its article ``article:published_time`` meta, but
labels every one of them GMT. The feed is therefore neither correct UTC nor
unreadable: the wall clock is trustworthy, the zone label is not.

Measured 2026-12-08 15:13 UTC (HTTP ``Date`` header of the same response):
four items created while the feed was being fetched carried 17:11-17:13, i.e.
exactly the Cairo wall clock at that moment, and eight of eight sampled
articles repeated the same wall clock in the feed and on the article page.
The article's NewsArticle JSON-LD was a further hour behind that (it converts
the wall clock as if Cairo were UTC+03:00), so JSON-LD cannot be the offset
authority for this publisher.

Only a feed that declares ``rss_wallclock_timezone`` in
sources_newsroom_active.json is converted here, and the conversion is
zone-aware, so summer and winter follow the publisher's own DST rules rather
than a fixed offset. A converted timestamp is still subject to every normal
fail-closed rule downstream: future-dated items are refused, and items outside
the recency window are simply not admitted.
"""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def wallclock_pubdate(raw, zone_name):
    """Read an RSS pubDate wall clock in the publisher's declared IANA zone.

    Returns ``(utc_datetime, canonical_utc_string)`` or ``None`` when the value
    or the zone cannot be used. Any offset already present in ``raw`` is
    deliberately ignored: for a declared wall-clock feed the label is the
    defect being corrected.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    if not isinstance(zone_name, str) or not zone_name.strip():
        return None
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    try:
        labelled = parsedate_to_datetime(raw.strip())
    except (ValueError, TypeError, OverflowError, IndexError):
        return None
    if labelled is None or labelled.tzinfo is None or labelled.utcoffset() is None:
        return None
    converted = labelled.replace(tzinfo=zone).astimezone(timezone.utc)
    return converted, format_datetime(converted)
