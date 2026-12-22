"""Sources whose origin is confirmed dead: reported, but not treated as missing coverage.

A dead origin is not the same as a degraded run. When a publisher's own RSS
endpoint stops answering, no story from that source can be discovered either
way, so its failure must not stamp every hourly report as partial coverage.
The source stays in the active list and keeps its row in the report's source
health section; only the coverage tag stops reacting to it.

Any failure that is not reviewed here still degrades the report. Every entry
carries the date its death was confirmed, and an entry older than the review
window is ignored, so an unreviewed list can never silently hide a real outage.
"""
from __future__ import annotations

from datetime import date, timedelta

# The list must be re-confirmed by hand; never add a source without evidence.
# almessa was listed on 9 December 2026 (Cloudflare 522 and a "Just a moment"
# challenge, no answer between 8 and 9 December). Withdrawn 17 December 2026:
# its feed answers 200 with items published minutes earlier, so it is a live
# source again and its failures must count as real coverage loss.
KNOWN_DEAD_SOURCES: dict[str, date] = {}

REVIEW_WINDOW = timedelta(days=7)


def confirmed_dead(feed_id: str, *, today: date | None = None) -> bool:
    """True only for a reviewed entry inside its confirmation window."""
    if not isinstance(feed_id, str) or not feed_id:
        return False
    stamp = KNOWN_DEAD_SOURCES.get(feed_id)
    if stamp is None:
        return False
    return (today or date.today()) - stamp <= REVIEW_WINDOW
