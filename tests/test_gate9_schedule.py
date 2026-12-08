"""Future cloud scheduling logic: pure offline tests, no cron or email."""
import pytest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from rasd.schedule import daily_report_due

CAIRO = ZoneInfo('Africa/Cairo')


def cairo(y, m, d, h):
    return datetime(y, m, d, h, tzinfo=CAIRO)


def test_before_report_window_no_dispatch():
    assert daily_report_due({}, cairo(2026, 10, 13, 17)) is None


def test_evening_report_due_once():
    now = cairo(2026, 10, 13, 22)
    assert daily_report_due({}, now) == '2026-10-13'
    assert daily_report_due({'reports_sent': {'2026-10-13': 'confirmed'}}, now) is None


def test_early_next_day_catches_unreported_previous_day():
    assert daily_report_due({}, cairo(2026, 10, 14, 2)) == '2026-10-13'
    assert daily_report_due({'reports_sent': {'2026-10-13': 'sent'}}, cairo(2026, 10, 14, 2)) is None


def test_during_business_hours_does_not_send_yesterdays_report():
    assert daily_report_due({}, cairo(2026, 10, 14, 9)) is None


def test_dst_uses_cairo_calendar_not_utc_date():
    now = cairo(2026, 11, 4, 22).astimezone(timezone.utc)
    assert daily_report_due({}, now) == '2026-11-04'


def test_rejects_naive_clock():
    with pytest.raises(ValueError):
        daily_report_due({}, datetime(2026, 10, 13, 22))
