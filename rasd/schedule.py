"""Pure scheduling decision for a future cloud worker; does not run jobs or email."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

CAIRO = ZoneInfo('Africa/Cairo')


def daily_report_due(state: dict, now: datetime, report_hour: int = 22, catchup_until_hour: int = 6):
    """Return Cairo day awaiting a report, or None (DST-safe, retry tolerant).

    Expected use: 30-minute external cloud poll. UTC cron has no dependency on
    Cairo DST; due-day decision uses the zoneinfo database and durable receipts.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('aware clock required')
    if not 0 <= catchup_until_hour < report_hour <= 23:
        raise ValueError('invalid report or catchup hour')
    local = now.astimezone(CAIRO)
    if local.hour >= report_hour:
        day = local.date()
    elif local.hour < catchup_until_hour:
        day = (local - timedelta(days=1)).date()
    else:
        return None
    label = day.isoformat()
    return None if label in state.get('reports_sent', {}) else label
