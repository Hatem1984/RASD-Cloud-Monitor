"""RASD scheduled cloud-only news digest; fail closed before email if incomplete.

This module is dormant until the repository owner provisions separate SMTP
credentials and explicitly enables the scheduled Actions environment.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import smtplib
import ssl
import tempfile
import time as _time
import traceback
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

from cloud_proof_report import proof_capture, word_images_match_capture_digests
from daily_report import CAIRO, cairo_display_time, render_docx
from delivery_bridge import (PrivateGitHubLedger, day_source_health, now_iso,
                             record_source_health, reserve_entry,
                             upgraded_ledger)
from monitor import SOURCE_FAILURE_CODES, article_id, inspect
from gate11_runner import candidate_from_feed
from known_dead_sources import confirmed_dead
from report_pdf import attach_report_pair, prepare_report_pair

EXPECTED_WORKFLOW = (
    "Hatem1984/RASD-Cloud-Monitor/.github/workflows/"
    "rasd-scheduled.yml@refs/heads/main"
)
HALF_HOUR_CRON = "7,18,37,48 * * * *"
BACKUP_HALF_HOUR_CRON = "13,43 * * * *"
BACKUP_WORKFLOW = (
    "Hatem1984/RASD-Cloud-Monitor/.github/workflows/"
    "rasd-schedule-backup.yml@refs/heads/main"
)
CLOUDFLARE_CRON = "0 * * * *"
CLOUDFLARE_WORKFLOW = (
    "Hatem1984/RASD-Cloud-Monitor/.github/workflows/"
    "rasd-cloudflare-dispatch.yml@refs/heads/main"
)
DAILY_CRON = "0 19,20 * * *"
# A Cloudflare-dispatched slot must still be fresh when the job starts. A
# queued GitHub runner can delay the step well past the slot; the owner
# chose a report up to this late over a lost hour. Beyond it the run still
# fails closed: never send a stale slot.
CLOUDFLARE_SLOT_TOLERANCE = timedelta(minutes=35)
OWNER_CONTROL_WORKFLOW = (
    "Hatem1984/RASD-Cloud-Monitor/.github/workflows/"
    "rasd-owner-control.yml@refs/heads/main"
)
OWNER_CONTROL_MARKER = "rasd-owner-control-v1"
OWNER_CONTROL_ACTIONS = {"interval", "rollup_recovery"}


def require_owner_control(now=None) -> str:
    """Fresh explicit owner request, never a forged cron or historical replay."""
    env = os.environ
    expected = {
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REPOSITORY": "Hatem1984/RASD-Cloud-Monitor",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_WORKFLOW_REF": OWNER_CONTROL_WORKFLOW,
        "GITHUB_ACTOR": "Hatem1984",
        "RASD_AUTOMATION_ENABLED": "true",
        "RASD_OWNER_CONTROL_ENABLED": "true",
        "RASD_OWNER_CONTROL_CONFIRM": "CONFIRM_CURRENT_RASD_DELIVERY",
        "RASD_JOB_CRON": OWNER_CONTROL_MARKER,
    }
    if any(env.get(k) != v for k, v in expected.items()):
        raise RuntimeError("owner_control_not_authorized")
    if env.get("RASD_AUTOMATION_PAUSED") == "true" or not env.get("GITHUB_RUN_ID", "").isdigit():
        raise RuntimeError("owner_control_paused_or_invalid_run")
    action = env.get("RASD_OWNER_CONTROL_ACTION")
    if action not in OWNER_CONTROL_ACTIONS:
        raise RuntimeError("owner_control_action_invalid")
    try:
        stamp = datetime.fromisoformat(env.get("RASD_OWNER_CONTROL_REQUESTED_AT", ""))
    except (TypeError, ValueError):
        raise RuntimeError("owner_control_timestamp_invalid") from None
    if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0):
        raise RuntimeError("owner_control_timestamp_invalid")
    checked = now or datetime.now(timezone.utc)
    if not timedelta(seconds=-30) <= checked - stamp <= timedelta(minutes=15):
        raise RuntimeError("owner_control_request_expired")
    return action

MAX_WORD_BYTES = 8_000_000
QUEUE_ARTICLE_ID = re.compile(r"^[0-9a-f]{24}$")
MAX_BATCH = 15  # Existing production limit, unchanged.
RESERVED_OLDEST_SLOTS = 3  # Backlog slots that go to the oldest waiting items.
INTEREST_TIER_DEFAULT = 99
MAX_BATCH_PER_SOURCE = 5  # One digest must not be a single publisher's feed.
MAX_ROLLUP = 60
# A private-ledger write failure before SMTP must not cost an hourly report.
LEDGER_RESERVE_ATTEMPTS = 3
LEDGER_RESERVE_BACKOFF_SECONDS = 2.0
# Prevent automatic mail of a previous day's report after the nightly
# recovery horizon. Expired day remains unreserved for explicit reconciliation.
DAILY_RECOVERY_MAX_AGE = timedelta(hours=4)


def interest_tier_by_source(config: dict) -> dict:
    """Feed display name -> owner-approved interest tier; lower is delivered first."""
    tiers = config.get("interest_priority")
    if not isinstance(tiers, dict):
        return {}
    ranks = {}
    for feed in config.get("feeds", []):
        rank = tiers.get(feed.get("id"))
        if type(rank) is int and rank >= 0:
            ranks[feed["name"]] = rank
    return ranks


def order_stories_for_delivery(stories: list, config: dict) -> list:
    """Interest tier first, then NEWEST publication, then id.

    Owner decision 2026-12-14: freshness first. A publisher backlog must not
    reach the digest ahead of today's news, so inside a tier the newest
    accepted publication is delivered first.
    """
    ranks = interest_tier_by_source(config)
    by_tier = {}
    for story in stories:
        tier = ranks.get(story.get("source"), INTEREST_TIER_DEFAULT)
        by_tier.setdefault(tier, []).append(story)
    ordered = []
    for tier in sorted(by_tier):
        ordered.extend(sorted(by_tier[tier],
                              key=lambda a: (a["published_at_cairo"], a["id"]),
                              reverse=True))
    return ordered


def select_delivery_batch(stories: list, limit: int,
                          per_source_cap: int = MAX_BATCH_PER_SOURCE,
                          reserved_oldest: int = 0):
    """Take up to `limit` stories, newest first, plus reserved slots for the oldest.

    `stories` arrives newest-first (order_stories_for_delivery). Freshness leads
    the digest, but a run whose arrivals exceed `limit` would otherwise never
    serve the tail of the queue: the oldest waiting item loses every hour and
    ages out undelivered. `reserved_oldest` slots are taken from the OLDEST end
    of the queue first, so the backlog drains while fresh news still leads.
    Reservation never displaces a story that would have fitted: the number
    actually reserved is capped at len(stories) - limit.

    A publisher may take at most `per_source_cap` of the batch, reserved slots
    included. Returns (batch, remaining, reserved_ids).
    """
    if type(limit) is not int or limit <= 0:
        raise ValueError("invalid_delivery_batch_limit")
    if type(per_source_cap) is not int or per_source_cap <= 0:
        raise ValueError("invalid_per_source_cap")
    if type(reserved_oldest) is not int or reserved_oldest < 0:
        raise ValueError("invalid_reserved_oldest_slots")
    reserve = min(reserved_oldest, max(0, len(stories) - limit))
    picked, seen, taken, reserved_ids = [], {}, set(), []
    def take(story) -> bool:
        if len(picked) >= limit or id(story) in taken:
            return False
        source = story.get("source")
        if seen.get(source, 0) >= per_source_cap:
            return False
        picked.append(story)
        taken.add(id(story))
        seen[source] = seen.get(source, 0) + 1
        return True
    for story in reversed(stories):
        if len(reserved_ids) >= reserve:
            break
        if take(story):
            reserved_ids.append(story["id"])
    for story in stories:
        if len(picked) >= limit:
            break
        take(story)
    rest = [story for story in stories if id(story) not in taken]
    if len(picked) < limit:
        # A thin day still delivers a full batch: the publisher cap shapes the
        # batch but must not leave empty slots when nothing else is waiting.
        need = limit - len(picked)
        for story in rest[:need]:
            picked.append(story)
            taken.add(id(story))
        rest = rest[need:]
    # The batch keeps the caller's newest-first order even when a reserved
    # slot came from the oldest end, so the report still leads with today's news.
    batch = [story for story in stories if id(story) in taken]
    return batch, rest, reserved_ids


def _queue_published_at(item: dict) -> str:
    stamp = item.get("published_at_cairo")
    return str(stamp)[:40] if isinstance(stamp, str) and stamp else "unknown"


def _queue_age_hours(published_at: str, now: datetime) -> float | None:
    try:
        published = datetime.strptime(published_at[:16], "%Y-%m-%d %H:%M").replace(
            tzinfo=CAIRO)
    except (TypeError, ValueError):
        return None
    return (now - published).total_seconds() / 3600.0


def plan_queue_persistence(backlog: list, previous_waiting: dict, delivered_ids: set,
                           now: datetime, max_age_hours=None) -> tuple[dict, list]:
    """Waiting set for this hour, plus every waiting item that did not survive.

    A waiting item leaves the queue in one of three ways: it is delivered, it
    ages past the freshness window before delivery, or it disappears from the
    publisher feeds. Only the last two are losses, and each is counted with its
    reason, so the reports can say how many stories the pipeline actually lost
    instead of hoping the number is zero.
    """
    waiting = {}
    for item in backlog or []:
        key = item.get("id")
        if not isinstance(key, str) or not QUEUE_ARTICLE_ID.fullmatch(key):
            continue
        prior = (previous_waiting or {}).get(key) or {}
        waiting[key] = {
            "published_at": _queue_published_at(item),
            "source": str(item.get("source") or "unknown")[:80],
            "first_seen": str(prior.get("first_seen") or now_iso()),
            "item": {field: str(item.get(field) or "") for field in (
                "id", "url", "headline", "source", "published_at_cairo",
                "published_display_cairo")},
        }
    lost = []
    for key, prior in (previous_waiting or {}).items():
        if key in waiting or key in (delivered_ids or set()):
            continue
        published = str((prior or {}).get("published_at") or "unknown")
        reason = "vanished_from_feed"
        if isinstance(max_age_hours, int) and max_age_hours > 0:
            age = _queue_age_hours(published, now)
            if age is not None and age > max_age_hours:
                reason = "expired_before_delivery"
        lost.append({"id": key, "day": now.astimezone(CAIRO).strftime("%Y-%m-%d"),
                     "reason": reason, "published_at": published[:40] or "unknown",
                     "source": str((prior or {}).get("source") or "unknown")[:80]})
    return waiting, lost


def carried_waiting_items(previous_waiting: dict, entries: dict, now: datetime,
                          max_age_hours=None) -> list:
    """Approved stories from the stored queue that are still fresh and undelivered.

    A publisher feed only carries its newest items, so an approved story that
    scrolls off it would never be seen again. The stored queue keeps the whole
    candidate, so it can still be delivered inside the freshness window. This is
    the difference between "lost because the page is gone" and "lost because a
    feed rotated", and only the first is a real loss.
    """
    carried = []
    for key, row in (previous_waiting or {}).items():
        if not isinstance(row, dict) or key in entries:
            continue
        item = row.get("item")
        if not isinstance(item, dict):
            continue
        published = str(item.get("published_at_cairo") or "")
        if isinstance(max_age_hours, int) and max_age_hours > 0:
            age = _queue_age_hours(published, now)
            if age is None or age > max_age_hours:
                continue
        if not item.get("id") or not str(item.get("url", "")).startswith("https://"):
            continue
        carried.append(dict(item))
    return carried


def persist_waiting_queue(ledger, backlog: list, delivered_ids: set, now: datetime,
                          config: dict) -> dict | None:
    """Store the waiting set and the loss counter. Never blocks delivery."""
    day = now.astimezone(CAIRO).strftime("%Y-%m-%d")
    try:
        state, _sha = ledger.read()
        previous = dict((upgraded_ledger(state).get("queue") or {}).get("waiting") or {})
        waiting, lost = plan_queue_persistence(
            backlog, previous, delivered_ids, now,
            config.get("delivery_max_age_hours"))
        queue = ledger.record_queue(waiting, lost, day)
    except (RuntimeError, ValueError) as exc:
        print("::warning::RASD_QUEUE_PERSIST_FAILED reason=%s"
              % type(exc).__name__, flush=True)
        return None
    lost_stats = queue["lost"]
    print("RASD_QUEUE_PERSISTED waiting=%d lost_today=%d lost_total=%d"
          % (len(waiting), lost_stats["by_day"].get(day, 0), lost_stats["count"]),
          flush=True)
    return queue


def automatic_daily_recovery_window(now: datetime) -> tuple[str, bool]:
    """Cairo 22:00 daily key and whether a scheduled catch-up is still timely.

    The normal 22:00 daily action is untouched. This guards ONLY automatic
    `rollup_recovery`, across all three authenticated interval relays.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("timezone_required")
    local = now.astimezone(CAIRO)
    target = local.date() if local.hour >= 22 else local.date() - timedelta(days=1)
    due = datetime.combine(target, time(22, 0), tzinfo=CAIRO)
    elapsed = now.astimezone(timezone.utc) - due.astimezone(timezone.utc)
    return target.isoformat(), timedelta(0) <= elapsed <= DAILY_RECOVERY_MAX_AGE




def cairo_window(now: datetime) -> tuple[str, str, datetime]:
    """Stable UTC slot ID; Cairo day correctly switches summer/winter DST."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("timezone_required")
    utc = now.astimezone(timezone.utc)
    minute = (utc.minute // 30) * 30
    start = utc.replace(minute=minute, second=0, microsecond=0)
    return start.strftime("%Y-%m-%dT%H:%MZ"), start.astimezone(CAIRO).date().isoformat(), start


def cairo_rollup_label(day: str) -> tuple[str, str]:
    """Return Arabic day and Cairo-22:00 labels without RTL-broken ISO text.

    Display-only: the immutable private-ledger day key stays ISO YYYY-MM-DD.
    """
    checked = date.fromisoformat(day)
    due = datetime.combine(checked, time(22, 0), tzinfo=CAIRO)
    whole = cairo_display_time(due)
    label, sep, _clock = whole.partition("، الساعة ")
    if not sep:
        raise ValueError("cairo_day_display_invalid")
    return label, whole


def digest_key(value: str) -> str:
    return hashlib.sha256(("rasd-scheduled-v1:" + value).encode()).hexdigest()[:24]


def scheduled_phase(cron: str, now: datetime) -> str:
    """Accept 22:00 Cairo in both seasons; avoid competing 22:00 interval send.

    The noon-ish second UTC candidate is rejected by its Cairo wall clock.
    The 22:00 half-hour tick is deliberately skipped: 22:30 is the next
    interval, whose accepted items belong to the following 22:00 rollup.
    """
    _, _, _ = cairo_window(now)
    local = now.astimezone(CAIRO)
    if cron in (HALF_HOUR_CRON, BACKUP_HALF_HOUR_CRON, CLOUDFLARE_CRON):
        return "skip" if local.hour == 22 and local.minute < 30 else "interval"
    if cron == DAILY_CRON:
        # GitHub schedule may start late. Continue accepting this day's
        # 22:00 report within the SAME Cairo hour; private rollup CAS still
        # prevents a second delivery. Never cross into the next hour/day.
        return "rollup" if local.hour == 22 else "skip"
    raise ValueError("unknown_schedule_event")


def require_github_scheduler() -> None:
    env = os.environ
    expected = {
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REPOSITORY": "Hatem1984/RASD-Cloud-Monitor",
        "GITHUB_RUN_ATTEMPT": "1",
        "RASD_AUTOMATION_ENABLED": "true",
    }
    if any(env.get(k) != v for k, v in expected.items()):
        raise RuntimeError("scheduled_execution_not_authorized")
    if not env.get("GITHUB_RUN_ID", "").isdigit():
        raise RuntimeError("invalid_run_identity")
    event = env.get("GITHUB_EVENT_NAME")
    workflow_ref = env.get("GITHUB_WORKFLOW_REF")
    schedule_kind = env.get("RASD_JOB_CRON")
    if event == "schedule":
        if ((workflow_ref == EXPECTED_WORKFLOW and
             schedule_kind in (HALF_HOUR_CRON, DAILY_CRON)) or
            (workflow_ref == BACKUP_WORKFLOW and
             schedule_kind == BACKUP_HALF_HOUR_CRON)):
            return
        raise RuntimeError("unapproved_scheduled_workflow_or_cron")
    if event == "workflow_dispatch" and workflow_ref == OWNER_CONTROL_WORKFLOW:
        require_owner_control()
        return
    if event == "workflow_dispatch":
        # The single allowlisted Cloudflare workflow can dispatch TWO kinds:
        # half-hour newsroom scan or exactly Cairo-22:00 daily rollup.
        # Authenticated actor, exact origin/cron pairing and fresh UTC slot
        # are checked again INSIDE protected GitHub before SMTP/ledger use.
        origin = env.get("RASD_CLOUDFLARE_ORIGIN")
        if (workflow_ref != CLOUDFLARE_WORKFLOW or
                env.get("GITHUB_ACTOR") != "Hatem1984" or
                (origin, schedule_kind) not in {
                    ("cloudflare-rasd-cron-v1", CLOUDFLARE_CRON),
                    ("cloudflare-rasd-daily-v1", DAILY_CRON),
                }):
            raise RuntimeError("cloudflare_dispatch_not_authorized")
        try:
            slot = datetime.fromisoformat(env.get("RASD_CLOUDFLARE_SLOT", ""))
        except (TypeError, ValueError):
            raise RuntimeError("cloudflare_dispatch_slot_invalid") from None
        if (slot.tzinfo is None or slot.utcoffset() != timedelta(0) or
                slot.second != 0 or slot.microsecond != 0):
            raise RuntimeError("cloudflare_dispatch_slot_invalid")
        utc_slot = slot.astimezone(timezone.utc)
        if origin == "cloudflare-rasd-cron-v1":
            valid = utc_slot.minute == 0
        else:
            valid = (utc_slot.minute == 0 and utc_slot.hour in (19, 20)
                     and utc_slot.astimezone(CAIRO).hour == 22)
        if not valid:
            raise RuntimeError("cloudflare_dispatch_slot_invalid")
        delay = datetime.now(timezone.utc) - utc_slot
        if not timedelta(seconds=-30) <= delay <= CLOUDFLARE_SLOT_TOLERANCE:
            raise RuntimeError("cloudflare_dispatch_slot_expired")
        return
    # Backup is strictly schedule-only: it must never turn a manual push or
    # a workflow_dispatch into a protected mail-sending entrypoint.
    if workflow_ref != EXPECTED_WORKFLOW:
        raise RuntimeError("backup_workflow_not_authorized_for_push")
    marker = env.get("RASD_OWNER_PUSH_CONFIRM")
    if (event != "push" or env.get("GITHUB_ACTOR") != "Hatem1984"
            or marker not in {
                "RASD-OWNER-DAILY-2026-10-23",
                "RASD-OWNER-NEWSROOM-2026-10-24",
            }):
        raise RuntimeError("owner_oneoff_delivery_not_authorized")
    local = datetime.now(timezone.utc).astimezone(CAIRO)
    day = local.date().isoformat()
    approved = ((marker == "RASD-OWNER-DAILY-2026-10-23"
                 and day == "2026-10-23" and local.hour == 22)
                or (marker == "RASD-OWNER-NEWSROOM-2026-10-24"
                    and day == "2026-10-24" and 14 <= local.hour < 21))
    if not approved:
        raise RuntimeError("owner_oneoff_delivery_outside_cairo_date_window")


# Fixed digest of the additional address explicitly approved by the owner.
# Keep the address itself in the protected Actions secret, not source.
APPROVED_REPORT_COPY_SHA256 = "3a7d7bbeab13d39598527216af04d1ab59f098c57c1dfc2eb93f604f487a0051"


def approved_report_copy(sender: str, primary: str) -> str | None:
    """One explicitly authorized extra Gmail recipient; absent means legacy mode."""
    raw = os.environ.get("RASD_REPORT_CC", "")
    if not raw.strip() and os.environ.get("RASD_REPORT_CC_REQUIRED") == "true":
        raise RuntimeError("report_copy_recipient_required")
    if not raw:
        return None
    candidate = raw.strip().casefold()
    if (not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", candidate)
            or candidate in (sender.casefold(), primary.casefold())
            or not hmac.compare_digest(
                hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
                APPROVED_REPORT_COPY_SHA256)):
        raise RuntimeError("report_copy_recipient_not_approved")
    return candidate


def protected_credentials() -> tuple[str, str, str, PrivateGitHubLedger]:
    env = os.environ
    sender = env.get("RASD_GMAIL_SENDER", "").strip().lower()
    recipient = env.get("RASD_REPORT_TO", "").strip().lower()
    # Google displays app passwords grouped with spaces. Normalize only
    # whitespace in memory, matching the tested protected SMTP preflight.
    password = "".join(env.get("RASD_GMAIL_APP_PASSWORD", "").split())
    token = env.get("RASD_PRIVATE_LEDGER_TOKEN", "").strip()
    if not re.fullmatch(r"[^@\s]+@gmail\.com", sender):
        raise RuntimeError("sender_must_be_dedicated_gmail")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", recipient):
        raise RuntimeError("recipient_invalid")
    if sender == recipient:
        raise RuntimeError("sender_and_recipient_must_differ")
    if len(password) < 12 or len(token) < 16:
        raise RuntimeError("missing_protected_credentials")
    # Validate required copy identity before any private ledger I/O.
    approved_report_copy(sender, recipient)
    ledger = PrivateGitHubLedger(token)
    state, _ = ledger.read()
    actual = hashlib.sha256(recipient.encode()).hexdigest()
    if not hmac.compare_digest(actual, state["approved_recipient_sha256"]):
        raise RuntimeError("private_ledger_recipient_not_approved")
    return sender, recipient, password, ledger


def validate_story(item: dict, config: dict) -> None:
    if item.get("id") != article_id(item.get("url", "")):
        raise ValueError("untrusted_story_identifier")
    by_name = [f for f in config["feeds"] if f["name"] == item.get("source")]
    feed = by_name[0] if len(by_name) == 1 else None
    if feed is None and item.get("feed_id"):
        by_id = [f for f in config["feeds"] if f["id"] == item["feed_id"]]
        feed = by_id[0] if len(by_id) == 1 else None
    host = urlsplit(item["url"]).hostname
    from capture_public import approved_publisher_for_host
    if feed is None:
        # Owner decision 2026-12-15: an item accepted earlier can be stored
        # without a feed identity. A Google-discovered story carries the
        # publisher's own name in `source` and, before this change, no
        # feed_id, so no config feed matches it. It was already delivered
        # under an approved publisher, so re-accept it only when its host is
        # an approved publisher. That is the exact trust check the Google
        # News discovery path applies before delivery: no new publisher is
        # trusted and no other delivery gate is relaxed.
        if approved_publisher_for_host(host) is None:
            raise ValueError("unapproved_news_publisher")
    elif feed.get("google_news") is True:
        if approved_publisher_for_host(host) is None:
            raise ValueError("unapproved_news_publisher")
    elif host not in feed["allowed_article_hosts"]:
        raise ValueError("unapproved_news_publisher")
    if not item.get("headline") or not item.get("published_at_cairo"):
        raise ValueError("incomplete_story")


def discover_interval_news(config: dict, now: datetime, *, inspector=inspect,
                           allow_degraded: bool = False,
                           source_records: list[dict] | None = None,
                           age_hours: int = 72) -> list[dict]:
    """Read ALL current saved-keyword matches before deciding the per-email cap.

    A bounded 72-hour recovery window catches publishable items after missed
    GitHub scheduler runs, provided the original RSS still exposes them.
    Previously reserved/sent items are filtered using the private ledger, and
    a publisher image HOLD is never treated as a delivery. An RSS feed that
    no longer exposes older entries cannot be reconstructed by this scan.
    The 15-story cap applies to each new message, never the discovered pool.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("naive_news_clock_forbidden")
    if type(age_hours) is not int or age_hours not in (24, 48, 72):
        raise ValueError("unapproved_newsroom_lookback")
    checked = now.astimezone(timezone.utc)
    observed = inspector(config, now=checked, article_limit=200,
                         require_complete_items=True)
    # Optional, owner-controlled activation; absent in the production profile
    # until the separate admission decision. No historical supplement delivery.
    if config.get("alborsa_listing_activation_utc") is not None:
        from alborsa_original_listing import apply_to_inspection
        observed = apply_to_inspection(config, observed, checked)
    if observed.get("matched_article_pool_truncated") or len(observed["matched_public_articles"]) > 200:
        raise RuntimeError("news_inventory_silent_truncation_hold")
    if source_records is not None:
        source_records.extend({
            "feed_id": s["feed_id"], "status": s["status"],
            "verified_links": s.get("verified_links", 0),
            **({"failure_code": s["error_code"]}
               if s.get("status") == "failed" and "error_code" in s
               else {}),
            # A page instead of a feed is a different story from broken XML.
            **({"html_instead_of_feed": True}
               if s.get("xml_input_looked_like_html") else {}),
        } for s in observed["sources"])
    if not allow_degraded and any(s["status"] != "ok" for s in observed["sources"]):
        raise RuntimeError("source_not_healthy")
    newest = {}
    for original in observed["matched_public_articles"]:
        candidate = candidate_from_feed(original, config, checked)
        if candidate is None:
            continue
        stamp = parsedate_to_datetime(candidate["published"])
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise RuntimeError("publisher_date_unverifiable")
        stamp = stamp.astimezone(timezone.utc)
        if not checked - timedelta(hours=age_hours) <= stamp <= checked:
            continue
        delivery_max_age = config.get("delivery_max_age_hours")
        if type(delivery_max_age) is int and delivery_max_age > 0:
            if stamp < checked - timedelta(hours=delivery_max_age):
                continue
        row = {"id": candidate["id"], "headline": candidate["headline"],
               "publisher_excerpt": candidate.get("publisher_excerpt", ""),
               "source": candidate["source"], "url": candidate["url"],
               "published_at_cairo": stamp.astimezone(CAIRO).strftime("%Y-%m-%d %H:%M %Z"),
               "published_display_cairo": cairo_display_time(stamp)}
        # A Google-discovered item is published by an outlet that has no feed
        # of its own in the config, so its feed identity and reviewed publisher
        # must travel with the story or the delivery gates cannot re-validate it.
        for key in ("feed_id", "publisher"):
            if candidate.get(key):
                row[key] = candidate[key]
        if candidate.get("publisher")=="elbalad.news":
            row["published"]=candidate["published"]
        newest.setdefault(row["id"], (stamp, row))
    return [x[1] for x in sorted(newest.values(), key=lambda x: x[0], reverse=True)]


def prepare_word(items: list[dict], config: dict, output: Path,
                 *, title: str, start: str, end: str,
                 capture=proof_capture) -> tuple[Path, list[dict]]:
    """Capture each ORIGINAL publisher page and verify its exact drawing in Word."""
    if not items or len(items) > MAX_ROLLUP:
        raise ValueError("no_stories_or_excessive_rollup")
    if len({x["id"] for x in items}) != len(items):
        raise ValueError("duplicate_story_ids")
    output.mkdir(parents=True, exist_ok=True)
    verified = []
    stories = []
    for index, item in enumerate(items):
        validate_story(item, config)
        screenshot = output / f"publisher-{index+1:03d}.jpg"
        result = capture(item, config["feeds"], screenshot)
        if result.get("status") != "verified":
            raise RuntimeError("publisher_screenshot_hold")
        copy = dict(item)
        copy["evidence_image_path"] = str(screenshot)
        if result.get("publication_date_status"):
            copy["publication_date_status"]=result["publication_date_status"]
        stories.append(copy)
        verified.append({"id": item["id"], "status": "verified", "sha256": result["sha256"]})
    report = {
        "title": title, "display_window_start": start,
        "display_window_end": end, "coverage": "HEALTHY",
        "verified_links": len(stories), "articles": stories,
        "sources": [{"feed_id": f["id"], "status": "ok", "verified_links": 0,
                     "error_type": None} for f in config["feeds"]],
        "limitations": "تقرير صحفي من روابط ناشرين أصلية مع صور صفحات موثقة."
        " التكرار الدلالي للأحداث يحتاج مراجعة تحريرية؛ الرصد مقصور على"
        " مصادر RSS المعتمدة. لا اختلاق عند غياب الأخبار.",
    }
    from elbalad_date_evidence import CONFLICT, DISCLOSURE
    if any(x.get("publication_date_status")==CONFLICT for x in stories):
        report["limitations"] += DISCLOSURE
    dest = output / "RASD-News-With-Original-Screenshots.docx"
    render_docx(report, dest)
    if not word_images_match_capture_digests(dest, verified):
        dest.unlink(missing_ok=True)
        raise RuntimeError("word_screenshot_identity_hold")
    size = dest.stat().st_size
    if not 3000 <= size <= MAX_WORD_BYTES:
        dest.unlink(missing_ok=True)
        raise RuntimeError("gmail_attachment_size_hold")
    return dest, verified




def persist_source_health(ledger, window: str, health: list[dict]) -> bool:
    """Record this hour's source failures in the private ledger.

    A ledger write must never fail an hour: the record is for later reading
    (the daily coverage note and the consecutive-failure guard), not for
    delivery, so a failure here logs and returns False. The slot is recorded
    at hour granularity, so a re-run of the same hour cannot double count.
    """
    try:
        if not isinstance(window, str) or len(window) != 17 or not window.endswith("Z"):
            raise ValueError("invalid_source_health_window")
        hour = window[:14] + "00Z"
        failures = {}
        for row in health:
            if row.get("status") != "ok":
                failures[row["feed_id"]] = row.get("failure_code", "other")
        state, sha = ledger.read()
        updated = record_source_health(state, hour[:10], hour[11:], failures)
        if updated != state:
            ledger.write(updated, sha)
        return True
    except Exception:
        print("::warning::RASD_SOURCE_HEALTH_WRITE_FAILED window=%s" % window,
              flush=True)
        return False


def coverage_degraded_count(source_records: list[dict]) -> int:
    """Count the failures that are real holes in coverage.

    A reviewed dead source is reported in the source note and is not a hole.
    Every other failure is: a publisher-side fault that repeats hour after
    hour is a loss of coverage, so it keeps the partial label until it clears.
    """
    return sum(1 for row in source_records
               if row["status"] != "ok"
               and not confirmed_dead(row["feed_id"]))


def coverage_degraded(rejected: int, pending_approved_news: int,
                      source_records: list[dict]) -> bool:
    """A reviewed dead origin is reported, but it is not missing coverage."""
    return bool(rejected or pending_approved_news
                or coverage_degraded_count(source_records))


INTERVAL_BODY_INTRO = ("تقرير رصد للمتابعة والتحليل. المرفق Word يحوي لقطات شاشة"
                       " لصفحات الأخبار الأصلية، وعناوينها وتواريخها وروابطها.\n")

# Plain Arabic for the reason codes a reader can act on. Anything else falls
# back to a neutral phrase rather than leaking a machine code into the email.
UNAVAILABLE_REASON_AR = {
    "rss_xml_malformed": "خلل في صيغة RSS من جهة الناشر",
    "http_403": "رفض الناشر الوصول",
    "http_429": "تقييد مؤقت من جوجل",
    "network_timeout": "انتهت مهلة الاتصال",
    # Every code the fetcher can actually return must name itself, otherwise
    # the reader gets the same empty phrase for unrelated faults.
    "upstream_network_error": "لم يستجب الموقع",
    "feed_http_or_redirect_error": "الموقع يحوّل الطلب إلى عنوان آخر",
    "feed_redirect_blocked": "الموقع يحوّل الطلب إلى عنوان آخر",
    "http_301": "الموقع يحوّل الطلب إلى عنوان آخر",
    "http_302": "الموقع يحوّل الطلب إلى عنوان آخر",
    "http_303": "الموقع يحوّل الطلب إلى عنوان آخر",
    "http_307": "الموقع يحوّل الطلب إلى عنوان آخر",
    "http_308": "الموقع يحوّل الطلب إلى عنوان آخر",
    "feed_endpoint_not_reviewed": "المصدر غير معتمد في قائمة المصادر",
    "rss_size_limit_exceeded": "خلاصة الأخبار تجاوزت الحد المسموح",
    "rss_gzip_decode_failed": "تعذّر فك ضغط خلاصة الأخبار",
    "not_rss": "الصفحة ليست خلاصة أخبار",
    "DTD_or_entity_forbidden": "خلاصة الأخبار تحتوي بناءً غير مسموح",
    # Never reached by a live fetch now: the fetcher names its own faults.
    # Kept so an older ledger row still renders a sentence.
    "other": "خلل غير محدد في المصدر",
    "http_unexpected_status": "ردّ الموقع بحالة غير متوقعة",
    "tls_handshake_failed": "تعذّر إقامة اتصال آمن مع الموقع",
    "connection_reset": "قطع الموقع الاتصال قبل اكتمال القراءة",
    "incomplete_read": "لم يكتمل وصول الخلاصة من الموقع",
    "unexpected_client_error": "خلل غير معتاد أثناء قراءة الخلاصة",
    # The verification holds. These are the codes the fetcher raises when it
    # cannot prove an item, and each one is a different fault for the reader.
    "alborsa_listing_coverage_hold": "لم يُثبت تطابق قائمة أخبار البورصة",
    "rss_channel_unverifiable": "تعذّر التحقق من بيانات قناة الناشر",
    "rss_original_item_identity_unverifiable":
        "تعذّر التحقق من هوية الخبر في صفحة الناشر",
    "rss_original_item_date_unverifiable":
        "تعذّر التحقق من تاريخ النشر في صفحة الناشر",
    "rss_original_duplicate_conflict": "تكرار متعارض داخل خلاصة الناشر",
    "rss_original_publisher_date_conflict_hold":
        "تعارض بين تاريخ الخلاصة وتاريخ صفحة الناشر",
    "rss_supplement_coverage_hold": "تعذّر إثبات تغطية المصدر الإضافي",
    "rss_supplement_identity_conflict": "تعارض في هوية خبر المصدر الإضافي",
}

# The ministry section is appended by a separate module. When that append
# fails, the press report is preserved and the body says so, but the reason
# used to be swallowed by a bare except: a missing module looked exactly like
# a failed capture. These name the reason in the body and in the log.
OFFICIAL_HOLD_REASON_AR = {
    "official_section_module_missing": "مكوّن قسم الوزارة غير متوفر في هذه النسخة",
    "official_time_budget_hold": "انتهت مهلة التحقق من الموقع الرسمي",
    "official_listing_changed_or_unavailable":
        "صفحة أخبار الوزارة لم تكن ثابتة أثناء الفحص",
    "official_no_verified_new_original_today":
        "لم يثبت بيان رسمي بتاريخ اليوم في الصفحة الأولى",
    "official_daily_word_integrity_hold": "تعذّر التحقق من صور القسم الرسمي",
    "official_daily_word_size_hold": "حجم ملف القسم الرسمي خارج الحد المسموح",
    "official_section_error": "خلل غير محدد أثناء التحقق من الموقع الرسمي",
}


def official_hold_reason(exc: BaseException) -> tuple[str, str]:
    """Name why the ministry section was held, instead of swallowing it."""
    if isinstance(exc, ImportError):
        code = "official_section_module_missing"
        return code, OFFICIAL_HOLD_REASON_AR[code]
    detail = str(exc) or ""
    for code in OFFICIAL_HOLD_REASON_AR:
        if code != "official_section_error" and detail.startswith(code):
            return code, OFFICIAL_HOLD_REASON_AR[code]
    return "official_section_error", OFFICIAL_HOLD_REASON_AR["official_section_error"]


def official_note_required(status_notice, official_status: str) -> bool:
    """The ministry note belongs to every state of that section, not only HOLD.

    On 26 December the daily carried the restored section and six press items,
    and the body said nothing about it, because the note sat inside a condition
    that only held when there was a status notice or a held section.
    """
    return bool(status_notice) or official_status in (
        "HOLD_BASE_REPORT_PRESERVED", "VERIFIED_FIRST_PAGE",
        "NO_VERIFIED_DATE_MATCH_FIRST_PAGE", "HOLD")


def official_section_note(official_status: str, hold_note: str = "") -> str:
    """Arabic sentence for the daily body naming the ministry section state."""
    if official_status == "HOLD_BASE_REPORT_PRESERVED":
        reason = f"السبب: {hold_note}؛ " if hold_note else ""
        return ("تعذر استكمال القسم الرسمي للوزارة (HOLD)؛ " + reason +
                "حُفظ التقرير الصحفي الأساسي دون حذف محتواه.\n")
    if official_status == "VERIFIED_FIRST_PAGE":
        return ("يتضمن المستند قسمًا مستقلًا للبيانات الرسمية الموثقة "
                "من الصفحة الأولى المفحوصة لقائمة أخبار الوزارة.\n")
    if official_status == "NO_VERIFIED_DATE_MATCH_FIRST_PAGE":
        return ("لم يثبت تطابق تاريخ بيانات رسمية في الصفحة الأولى "
                "المفحوصة؛ لا يثبت ذلك عدم نشر بيانات أخرى.\n")
    if official_status == "HOLD":
        return ("القسم الرسمي للوزارة معلق (HOLD)؛ "
                "لم يكتمل التحقق، ولا تُحتسب بيانات غير موثقة.\n")
    return ""

# Arabic display names for the sources that carry the ministry brief, so the
# email never shows an internal English feed label to an Arabic reader.
FEED_NAME_AR = {
    "hapi": "حابي",
    "almasryalyoum": "المصري اليوم",
    "shorouk": "الشروق",
    "alborsa": "البورصة",
    "masrawy": "مصرواي",
    "almessa": "المساء",
    "elbalad": "صدى البلد",
    "vetogate": "فيتو",
    "dailynewsegypt": "ديلي نيوز إيجيبت",
    "egyptindependent": "إيجيبت إندبندنت",
    "egyptianstreets": "إيجيبتيان ستريتس",
    "skynewsarabia": "سكاي نيوز عربية",
    "inp_official": "معهد التخطيط القومي",
    "alnaharegypt": "النهار",
    "aawsat": "الشرق الأوسط",
    "cnnarabic": "سي إن إن بالعربية",
    "bbcarabic": "بي بي سي عربي",
    "aljazeera_ar": "الجزيرة",
    "khaleejtimes_business": "خليج تايمز",
    "bbcworld": "بي بي سي",
    "un_news": "أخبار الأمم المتحدة",
    "amwalalghad": "أموال الغد",
    "mit_tr": "إم آي تي تكنولوجي ريفيو",
    "verge_ai": "ذا فيرج",
    "techcrunch": "تك كرانش",
    "cnbc_top": "سي إن بي سي",
    "gnews_planning_minister": "وزير التخطيط",
    "gnews_planning_ministry": "وزارة التخطيط والتعاون الدولي",
    "gnews_planning_institute": "معهد التخطيط القومي",
    "gnews_planning_minister_f": "وزيرة التخطيط",
}


def _reason_ar(code: str) -> str:
    """Plain Arabic for a failure code, never the machine code itself."""
    if code in UNAVAILABLE_REASON_AR:
        return UNAVAILABLE_REASON_AR[code]
    if code.startswith("http_5") or code in ("network_timeout",
                                             "connection_error"):
        return "خلل مؤقت في خادم الناشر"
    if code.startswith("http_4"):
        return "رفض الناشر الوصول"
    if code == "rss_original_item_future_date":
        return "تاريخ النشر لدى الناشر غير متوافق"
    return "تعذّر الوصول إليه"


def _source_target(config: dict, feed_id) -> str:
    """What the reader is told could not be read.

    A Google News entry is a saved search, not a publisher. Naming its subject
    as if it were a source reads as a claim about that subject ("could not read
    the minister"), which is not what failed: the search results did.
    """
    feeds = {feed.get("id"): feed for feed in config.get("feeds", [])}
    feed = feeds.get(feed_id) or {}
    label = str(FEED_NAME_AR.get(feed_id) or feed.get("name") or feed_id)
    label = label.replace("Google News: ", "")
    if feed.get("google_news") is True:
        return "بحث جوجل عن " + label
    return label


def unavailable_source_sentence(config: dict, source_records: list[dict]) -> str:
    """One plain sentence naming what could not be read, and why.

    The reader should not have to open the Word file to learn what the partial
    coverage label means. One sentence only, even when several sources failed.
    """
    failed = [row for row in source_records if row.get("status") != "ok"]
    if not failed:
        return ""
    first = failed[0]
    label = _source_target(config, first.get("feed_id"))
    code = first.get("error_code") or first.get("failure_code") or ""
    if first.get("html_instead_of_feed"):
        reason = "أعاد الموقع صفحة غير صالحة بدلًا من خلاصة الأخبار"
    else:
        reason = _reason_ar(str(code))
    if len(failed) == 1:
        sentence = ("ملاحظة تغطية: تعذّر قراءة مصدر واحد في هذه الفترة وهو "
                    + str(label) + "، والسبب: " + reason)
    else:
        sentence = ("ملاحظة تغطية: تعذّر قراءة " + str(len(failed))
                    + " مصادر في هذه الفترة، أولها " + str(label)
                    + "، والسبب: " + reason)
    return sentence + ".\n"


def coverage_short_clause(config: dict, source_records: list[dict]) -> str:
    """One short clause naming which source is short and why.

    Replaces the old general hold line ("N RSS sources were unavailable"), so
    the reader learns the source and the cause without opening anything else.
    """
    failed = [row for row in source_records if row.get("status") != "ok"]
    if not failed:
        return ""
    first = failed[0]
    label = _source_target(config, first.get("feed_id"))
    code = str(first.get("error_code") or first.get("failure_code") or "")
    if first.get("html_instead_of_feed"):
        reason = "أعاد الموقع صفحة غير صالحة بدلًا من خلاصة الأخبار"
    else:
        reason = _reason_ar(code)
    if len(failed) == 1:
        return (" التغطية جزئية: تعذّر قراءة " + label
                + "، والسبب: " + reason + ".")
    return (" التغطية جزئية: تعذّر قراءة " + str(len(failed))
            + " مصادر، أولها " + label + "، والسبب: " + reason + ".")


def dead_source_note(source_records: list[dict]) -> str:
    """One plain sentence for the report body; never part of the subject."""
    dead = [row["feed_id"] for row in source_records
            if row["status"] != "ok" and confirmed_dead(row["feed_id"])]
    if not dead:
        return ""
    return (" المصادر التالية معطّلة من جهة الناشر نفسه ولا تُحتسب أعطالها"
            " نقصًا في التغطية: " + "، ".join(dead) + ".")


def prepare_source_limited_verified_word(items: list[dict], config: dict,
                                        output: Path, *, title: str,
                                        start: str, end: str,
                                        source_records: list[dict],
                                        pending_approved_news: int = 0,
                                        held_items: list[dict] | None = None,
                                        report_kind: str = "half_hourly",
                                        capture=proof_capture
                                        ) -> tuple[Path, list[dict], int, bool]:
    """Real original screenshots ONLY; blocked articles remain eligible for retry.

    A newsletter is explicitly marked source-limited when an approved feed or
    publisher page fails. This deliberately does not pretend complete coverage.
    Any integrity/identity exception stops the entire delivery before reserve.
    """
    if report_kind not in {"half_hourly", "hourly"}:
        raise ValueError("source_limited_report_kind_invalid")
    if report_kind == "hourly" and any(
            item.get("hourly_publication_bucket") not in
            {"within_previous_hour", "recovered_older"} for item in items):
        raise ValueError("hourly_publication_bucket_missing")
    if not items or len(items) > MAX_BATCH:
        raise ValueError("invalid_source_limited_batch")
    if len({a.get("id") for a in items}) != len(items):
        raise ValueError("duplicate_source_limited_article")
    expected_ids = [f["id"] for f in config["feeds"]]
    if (len(source_records) != len(expected_ids) or
            [s.get("feed_id") for s in source_records] != expected_ids or
            any(s.get("status") not in {"ok", "failed"} for s in source_records)):
        raise ValueError("source_health_metadata_missing_or_untrusted")
    # Fail before network/image I/O for ANY unsafe candidate.
    for article in items:
        validate_story(article, config)
    output.mkdir(parents=True, exist_ok=True)
    selected, verified = [], []
    rejected = 0
    for index, item in enumerate(items, 1):
        screenshot = output / f"publisher-{index:03d}.jpg"
        proof = capture(item, config["feeds"], screenshot)
        if proof.get("status") != "verified":
            # A known original-page refusal remains a traceable HOLD, not a
            # fabricated picture or an accepted ledger entry.
            if proof.get("status") != "hold":
                raise RuntimeError("invalid_original_capture_receipt")
            # Finite pre-approved categories only; never log URLs, bodies,
            # exception strings or credentials from the original website.
            safe_reason = proof.get("reason")
            from gate11_runner import SAFE_CAPTURE_FAILURE_CODES
            if safe_reason not in SAFE_CAPTURE_FAILURE_CODES:
                safe_reason = "other"
            print("::warning::RASD_ORIGINAL_IMAGE_HOLD"
                  f" publisher={item['source']!r} reason={safe_reason}",
                  flush=True)
            if held_items is not None:
                held_items.append({
                    "id": item["id"], "headline": item["headline"],
                    "url": item["url"], "source": item["source"],
                    "published_at_cairo": item["published_at_cairo"],
                    "published_display_cairo": item["published_display_cairo"],
                    "reason": safe_reason,
                })
            rejected += 1
            continue
        digest = proof.get("sha256")
        if (not isinstance(digest, str) or
                re.fullmatch(r"[0-9a-f]{64}", digest) is None or
                not screenshot.is_file() or
                hashlib.sha256(screenshot.read_bytes()).hexdigest() != digest):
            raise RuntimeError("original_capture_digest_mismatch")
        selected.append({**item, "evidence_image_path": str(screenshot),
                         **({"publication_date_status":proof["publication_date_status"]}
                            if proof.get("publication_date_status") else {})})
        verified.append({"id": item["id"], "status": "verified",
                         "sha256": digest})
    if not selected:
        raise RuntimeError("no_original_publisher_page_verified")
    if not 0 <= pending_approved_news <= 200:
        raise ValueError("invalid_deferred_news_count")
    degraded = coverage_degraded(rejected, pending_approved_news, source_records)
    source_rows = [{
        "feed_id": row["feed_id"], "status": row["status"],
        "verified_links": row.get("verified_links", 0),
        "error_type": None if row["status"] == "ok" else "original_feed_unavailable",
    } for row in source_records]
    limitations = (
        "كل صورة في التقرير ملتقطة من صفحة الناشر الأصلية ومطابقة لبصمة"
        " JPEG الموجودة فعليًا داخل ملف Word. المطابقة على مستوى"
        " الرابط المنشور، وليست تجميعًا تحريريًا للأحداث المستقلة."
    )
    from elbalad_date_evidence import CONFLICT, DISCLOSURE
    if any(x.get("publication_date_status")==CONFLICT for x in selected):
        limitations += DISCLOSURE
    if any(x.get("possible_related_coverage") for x in selected):
        limitations += ' توجد تغطيات محتمل ارتباطها بحدث سابق؛ تم الاحتفاظ بالروابط المختلفة لتجنب إسقاط تحديث حقيقي.'
    limitations += dead_source_note(source_records)
    normalised = [row["feed_id"] for row in source_records
                  if row.get("xml_entities_normalised")]
    if normalised:
        # Say it plainly: the publisher's feed was malformed and a named set of
        # HTML entities was rewritten to its numeric form. The article text is
        # untouched, and the reader can see that normalisation happened.
        limitations += (
            " ملاحظة توثيق: المصدر التالي أرسل رموز HTML غير معرّفة في XML"
            " فحُوّلت الرموز المسماة إلى مقابلها الرقمي دون أي تغيير في النص: "
            + "، ".join(normalised) + ".")
    named = [row for row in source_records
             if row["status"] != "ok" and not confirmed_dead(row["feed_id"])]
    if degraded:
        if rejected:
            limitations += (
                f" تغطية جزئية معلنة: {rejected} روابط مطابقة تعذر إثبات"
                " صورها ولم تُحسب كأخبار مُسلّمة، ويمكن فحصها لاحقًا.")
        if named:
            # Name the missing source and the reason in one clause instead of
            # a general "some feeds were unavailable" line.
            limitations += coverage_short_clause(config, named)
    if pending_approved_news:
        limitations += (
            f" {pending_approved_news} أخبار جديدة معتمدة من RSS تنتظر فحص"
            " الصورة الأصلية في دورة الرصد التالية؛ ولم تُحسب مُسلّمة."
        )
    report = {
        "title": title + (" — نطاق جزئي" if degraded else ""),
        "display_window_start": start, "display_window_end": end,
        "ministry_media_grid": True,
        "report_period": "interval",
        "report_kind": report_kind,
        **({"hourly_in_period": sum(
               item["hourly_publication_bucket"] == "within_previous_hour"
               for item in selected),
            "hourly_recovered": sum(
               item["hourly_publication_bucket"] == "recovered_older"
               for item in selected)} if report_kind == "hourly" else {}),
        "coverage": "SOURCE_LIMITED" if degraded else "HEALTHY",
        "verified_links": sum(x["verified_links"] for x in source_rows),
        "articles": selected,
        "sources": source_rows, "limitations": limitations,
        "held_candidates": held_items or [],
        "scope_note": (
            f"{len(config['feeds'])} مصدرًا من قنوات RSS المفعّلة"
            " ضمن سجل بحث يضم 100 مصدرًا؛ والبقية قيد التأهيل وليست"
            " مرصودة تلقائيًا. عدد الروابط لا يعني شمول السوق."
        ),
    }
    word = output / "RASD-News-With-Original-Screenshots.docx"
    render_docx(report, word)
    if not word_images_match_capture_digests(word, verified):
        word.unlink(missing_ok=True)
        raise RuntimeError("word_screenshot_identity_hold")
    if not 3000 <= word.stat().st_size <= MAX_WORD_BYTES:
        word.unlink(missing_ok=True)
        raise RuntimeError("gmail_attachment_size_hold")
    return word, selected, rejected, degraded


def prepare_first_verified_word(candidates: list[dict], config: dict, output: Path,
                                *, title: str, start: str, end: str,
                                capture=proof_capture) -> tuple[dict, Path, list[dict]]:
    """Select ONE genuine, independently verified article for manual mail QA.

    This is not the complete interval or daily report: those still require
    every selected original publisher screenshot, without fallback. A blocked
    publisher page is never replaced by RSS text, a generated image or an
    unapproved alternate website. No private reservation or SMTP occurs here.
    """
    if not candidates:
        raise RuntimeError("first_live_no_new_approved_story")
    if len(candidates) > MAX_BATCH:
        raise RuntimeError("first_live_excessive_unsent_news")
    for index, story in enumerate(candidates, start=1):
        try:
            doc, verified = prepare_word(
                [story], config, output / f"candidate-{index:02d}",
                title=title, start=start, end=end, capture=capture)
        except RuntimeError as error:
            if str(error) != "publisher_screenshot_hold":
                raise
            # Do not print publisher URL, page text or untrusted exceptions.
            print("RASD_FIRST_LIVE_CANDIDATE_CAPTURE=HOLD", flush=True)
            continue
        if len(verified) != 1 or verified[0].get("id") != story["id"] or (
                verified[0].get("status") != "verified"):
            raise RuntimeError("first_live_word_evidence_identity_hold")
        return story, doc, verified
    raise RuntimeError("first_live_no_verified_original_publisher_story")


def _reserve_story_entries(state: dict, stories: list[dict],
                           report_day: str) -> dict:
    for item in stories:
        state, action = reserve_entry(state, item["id"], now_iso())
        if action != "reserved":
            raise RuntimeError("news_reservation_failed")
        # Private metadata only; never write article bodies or JPEGs to public repo.
        state["entries"][item["id"]].update({
            "kind": "interval_item", "day_cairo": report_day,
            "news": {k: item[k] for k in (
                "id", "headline", "publisher_excerpt", "source", "url",
                "published_at_cairo", "published_display_cairo")}
                     | {k: item[k] for k in ("feed_id", "publisher")
                        if item.get(k)},
        })
    return state


def reserve_stories(ledger: PrivateGitHubLedger, stories: list[dict],
                    report_day: str) -> None:
    """One private compare-and-swap write BEFORE any SMTP attempt.

    A transient private-ledger API failure here has sent nothing, so the
    reservation is retried a bounded number of times instead of losing the
    whole hourly report. Each retry re-reads the ledger first and treats an
    already-recorded reservation as durable, so a write that landed despite
    the error is never duplicated and a fresh compare-and-swap SHA is used.
    """
    state, sha = ledger.read()
    for item in stories:
        if item["id"] in state["entries"]:
            raise RuntimeError("news_already_reserved_or_sent")
    state = _reserve_story_entries(state, stories, report_day)
    error: RuntimeError | None = None
    for attempt in range(1, LEDGER_RESERVE_ATTEMPTS + 1):
        try:
            # Independent readback inside write() enforces durability.
            ledger.write(state, sha)
            return
        except RuntimeError as exc:
            error = exc
        if attempt == LEDGER_RESERVE_ATTEMPTS:
            break
        _time.sleep(LEDGER_RESERVE_BACKOFF_SECONDS)
        state, sha = ledger.read()
        missing = []
        for item in stories:
            entry = state["entries"].get(item["id"])
            if entry is None:
                missing.append(item)
            elif (entry.get("kind") != "interval_item" or
                  entry.get("status") not in ("reserved", "smtp_accepted")):
                raise RuntimeError("news_already_reserved_or_sent")
        if not missing:
            return
        state = _reserve_story_entries(state, missing, report_day)
    raise error if error is not None else RuntimeError("news_reservation_failed")


def send_one_word(word: Path, *, sender: str, recipient: str, password: str,
                  subject: str, key: str, body_text: str | None = None,
                  prepared_pair: tuple[bytes, bytes] | None = None) -> str:
    if sender == recipient or not re.fullmatch(r"[0-9a-f]{24}", key):
        raise ValueError("invalid_transport_identity")
    copy = approved_report_copy(sender, recipient)
    destinations = [recipient] + ([copy] if copy else [])
    msg = EmailMessage()
    msg["From"], msg["To"] = sender, recipient
    if copy:
        msg["Cc"] = copy
    msg["Subject"] = subject
    msg["Message-ID"] = f"<rasd-{key}@gmail.com>"
    msg["X-RASD-Delivery-ID"] = key
    msg.set_content(
        (body_text if body_text is not None else INTERVAL_BODY_INTRO)
        + "\nنسخة PDF مطابقة مرفقة للقراءة على الهاتف.\n")
    attach_report_pair(msg, word.read_bytes(), word.name, prepared_pair=prepared_pair)
    # NEVER retry after an uncertain SMTP exception; private reservation stays HOLD.
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=25,
                              context=ssl.create_default_context()) as smtp:
            smtp.login(sender, password)
            # One SMTP message and one private reservation for both destinations.
            # A partial refusal is an uncertain delivery: HOLD, never automatic retry.
            refused = smtp.send_message(msg, from_addr=sender, to_addrs=destinations)
            if refused:
                raise RuntimeError("recipient_refused")
    except Exception:
        raise RuntimeError("smtp_uncertain_reconcile_sent_manually") from None
    return str(msg["Message-ID"])


def news_for_rollup(state: dict, day: str, config: dict,
                    allow_overflow: bool = False) -> list[dict]:
    """Roll up accepted mail in [prior 22:00 Cairo, today's 22:00 Cairo).

    Calendar midnight is NOT the operational report cutoff. A news alert
    accepted at 22:30 cannot silently disappear from both daily reports.
    Filtering by durable SMTP accepted_at also survives Cairo DST switches.
    """
    cutoff = datetime.combine(date.fromisoformat(day), time(22, 0), tzinfo=CAIRO)
    previous = datetime.combine(cutoff.date() - timedelta(days=1),
                                time(22, 0), tzinfo=CAIRO)
    news = []
    # The daily consolidator checks each SENT Word's images against the stories
    # it is handed, so a day must never receive part of a Word: half a Word
    # fails the image count and holds the whole bulletin. Items normally share
    # one accepted_at (the send instant), which makes a split impossible; these
    # two maps make that contract explicit and keep a Word whole if a future
    # change ever lets one straddle the 22:00 boundary.
    inside_word_items = {}
    outside_word_entries = {}
    for key, entry in state["entries"].items():
        if entry.get("kind") != "interval_item" or entry.get("status") != "smtp_accepted":
            continue
        accepted_raw = entry.get("accepted_at")
        if not isinstance(accepted_raw, str):
            raise RuntimeError("private_accepted_timestamp_missing")
        try:
            accepted = datetime.fromisoformat(accepted_raw)
        except ValueError:
            raise RuntimeError("private_accepted_timestamp_invalid") from None
        if accepted.tzinfo is None or accepted.utcoffset() is None:
            raise RuntimeError("private_accepted_timezone_missing")
        accepted = accepted.astimezone(CAIRO)
        word = entry.get("message_id") or key
        if not previous <= accepted < cutoff:
            outside_word_entries.setdefault(word, []).append((key, entry))
            continue
        item = entry.get("news")
        if not isinstance(item, dict) or item.get("id") != key:
            raise RuntimeError("private_sent_news_corrupted")
        validate_story(item, config)
        news.append(item)
        inside_word_items.setdefault(word, set()).add(key)
    for word, rows in outside_word_entries.items():
        if word not in inside_word_items:
            continue
        # A Word straddles the boundary: take it whole rather than hand the
        # consolidator a subset of its images.
        added = 0
        for key, entry in rows:
            item = entry.get("news")
            if not isinstance(item, dict) or item.get("id") != key:
                raise RuntimeError("private_sent_news_corrupted")
            validate_story(item, config)
            news.append(item)
            added += 1
        print("RASD_WORD_STRADDLES_WINDOW message_id=%s included=%d"
              % (word, added + len(inside_word_items[word])), flush=True)
    if len(news) > MAX_ROLLUP and not allow_overflow:
        raise RuntimeError("rollup_exceeds_60_verified_items_manual_review")
    # All original items from each SENT Word must remain intact for Gmail
    # archive attachment verification. Fresh future intervals are filtered
    # for cross-publisher duplicates BEFORE sending and private reservation.
    return sorted(news, key=lambda x: (x["published_at_cairo"], x["id"]))

def split_rollup_parts(news: list, state: dict | None = None,
                       limit: int = MAX_ROLLUP) -> list[list]:
    """Split an over-sized day into ordered parts, none over `limit`.

    A day bigger than one bulletin is split rather than refused or truncated:
    the reader gets two labelled parts instead of nothing, and no accepted
    story is dropped. Parts are ordered by publish time, so part one is the
    earlier half of the day.

    Stories that travelled in the SAME sent hourly Word stay together: the
    daily is consolidated from those Words, and the consolidator checks each
    Word's images against the stories it is given. Splitting a Word across two
    parts would ask it for a subset of a Word's pictures and hold.
    """
    if type(limit) is not int or limit <= 0:
        raise ValueError("invalid_rollup_part_limit")
    ordered = sorted(news, key=lambda x: (x["published_at_cairo"], x["id"]))
    if len(ordered) <= limit:
        return [ordered]
    groups = []
    if isinstance(state, dict) and isinstance(state.get("entries"), dict):
        by_message = {}
        for row in ordered:
            entry = state["entries"].get(row.get("id")) or {}
            key = entry.get("message_id") or row["id"]
            by_message.setdefault(key, []).append(row)
        groups = list(by_message.values())
        groups.sort(key=lambda g: (g[0]["published_at_cairo"], g[0]["id"]))
    else:
        groups = [[row] for row in ordered]
    count = -(-len(ordered) // limit)
    target = len(ordered) / count
    parts, current, running = [], [], 0
    for group in groups:
        current.extend(group)
        running += len(group)
        # Cut at a Word boundary once this part is at least its balanced share,
        # so a 65-item day becomes two parts rather than three ragged ones.
        if len(parts) < count - 1 and running >= target:
            parts.append(current)
            current, running = [], 0
    if current:
        parts.append(current)
    return parts


def rollup_part_key(day: str, index: int, total: int) -> str:
    """One private ledger key per part; a single-part day keeps the old key."""
    if total == 1:
        return digest_key("rollup:" + day)
    return digest_key("rollup:%s:part%d" % (day, index))


def rollup_part_title(day_label: str, index: int, total: int) -> str:
    base = "رصد | التقرير المجمع للأخبار المرسلة | " + day_label
    if total == 1:
        return base
    ordinal = {1: "الأول", 2: "الثاني", 3: "الثالث", 4: "الرابع"}.get(index, str(index))
    return base + " — الجزء " + ordinal + " من " + str(total)


def rollup_split_body(index: int, total: int, items: int, day_items: int) -> str:
    """The first line a reader sees when a day arrives in more than one part."""
    ordinal = {1: "الأول", 2: "الثاني", 3: "الثالث", 4: "الرابع"}.get(index, str(index))
    return ("تجاوز عدد الأخبار المقبولة اليوم حجم نشرة واحدة، لذلك يصل "
            "التقرير المجمع في " + str(total) + " أجزاء. هذا الجزء "
            + ordinal + " ويحوي " + str(items) + " خبرًا من أصل "
            + str(day_items) + " خبرًا، ولم يُحذف أي خبر.\n")


def send_split_rollup(*, parts: list, day: str, config: dict, output: Path,
                      state: dict, ledger, sender: str, recipient: str,
                      password: str, day_label: str, end_label: str) -> dict:
    """Send one labelled daily Word per part; no story is dropped or duplicated.

    Each part has its own private ledger key, so a part already sent is never
    sent again and a resumed run can finish the remaining parts. An integrity
    failure inside a part stops the sequence and surfaces as a failure: a
    half-delivered daily is reported, never papered over.
    """
    total = len(parts)
    day_items = sum(len(part) for part in parts)
    receipts = []
    for index, part in enumerate(parts, start=1):
        key = rollup_part_key(day, index, total)
        if key in state.get("entries", {}):
            continue
        title = rollup_part_title(day_label, index, total)
        if os.environ.get("RASD_DAILY_SENT_ARCHIVE_ENABLED") == "true":
            from daily_sent_consolidator import consolidate_sent_words
            doc, _ = consolidate_sent_words(
                part, state, output, sender=sender, recipient=recipient,
                app_password=password,
                approved_copy=approved_report_copy(sender, recipient),
                title=title,
                start="الساعة 22:00 من اليوم السابق بتوقيت القاهرة",
                end=end_label, config=config,
                source_health=day_source_health(state, day))
        else:
            doc, _ = prepare_word(
                part, config, output, title=title,
                start="الساعة 22:00 من اليوم السابق بتوقيت القاهرة",
                end=end_label)
        prepared_pair = prepare_report_pair(doc)
        if ledger.reserve(key, recipient) != "reserved":
            raise RuntimeError("rollup_part_not_reserved")
        receipt = send_one_word(
            doc, prepared_pair=prepared_pair, sender=sender,
            recipient=recipient, password=password, subject=title, key=key,
            body_text=rollup_split_body(index, total, len(part), day_items))
        ledger.mark_smtp_accepted(key, receipt)
        receipts.append(receipt)
    return {
        "status": "daily_split_smtp_accepted_unconfirmed_inbox",
        "parts": total,
        "items": day_items,
        "parts_sent_this_run": len(receipts),
        "smtp_accepted": True,
        "inbox_delivery_verified": False,
    }


def smart_interval_no_mail(*, config: dict, health: list[dict],
                           window: str, held_articles: int = 0,
                           waiting_articles: int = 0) -> dict:
    """Opt-in half-hour result-only policy. No Word, SMTP or private CAS writes.

    The existing scheduled workflow logs this result as its durable run
    metadata; the source/inbox ledgers remain unchanged. HOLD events remain
    eligible for later verification, not declared approved/sent.
    """
    if (type(held_articles) is not int or type(waiting_articles) is not int or
            not 0 <= held_articles <= 200 or not 0 <= waiting_articles <= 200):
        raise RuntimeError("interval_status_invalid_hold_count")
    expected = [item["id"] for item in config["feeds"]]
    if (len(expected) != len(health) or
            [item.get("feed_id") for item in health] != expected or
            any(item.get("status") not in ("ok", "failed") for item in health)):
        raise RuntimeError("source_health_metadata_missing_or_untrusted")
    # Never present an incomplete observation as proof of no new news.
    # Feed IDs are existing, approved config identifiers, not publisher text.
    if (any(not isinstance(fid, str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]{0,49}", fid) for fid in expected)
            or len(expected) != len(set(expected))):
        raise RuntimeError("source_health_metadata_missing_or_untrusted")
    failed_ids = [entry["feed_id"] for entry in health
                  if entry["status"] == "failed"]
    if any(entry.get("failure_code", "other") not in SOURCE_FAILURE_CODES
           for entry in health if entry["status"] == "failed"):
        raise RuntimeError("source_health_failure_code_untrusted")
    failure_codes = {
        entry["feed_id"]: entry.get("failure_code", "other")
        for entry in health if entry["status"] == "failed"
    }
    degraded = coverage_degraded_count(health)
    pending = held_articles + waiting_articles
    result = {
        "status": ("EVIDENCE_HOLD" if pending else
                   "SOURCE_UNAVAILABLE_NO_VERIFIED_NEWS" if degraded else
                   "NO_NEW_VERIFIED_NEWS"),
        "window": window,
        "items": 0,
        "held_articles": held_articles,
        "waiting_approved_news": waiting_articles,
        "sources_checked": len(expected),
        "sources_failed": degraded,
        "failed_source_ids": failed_ids,
        "failed_source_reasons": failure_codes,
        "coverage_status": "PARTIAL" if degraded else "HEALTHY",
        "smtp_accepted": False,
        "inbox_delivery_verified": False,
        "cas_mutated": False,
    }
    print("RASD_SMART_INTERVAL_RESULT=" + json.dumps(
        result, ensure_ascii=False, sort_keys=True), flush=True)
    return result


def send_empty_interval_status(*, ledger: PrivateGitHubLedger,
                               recipient: str, sender: str, password: str,
                               state: dict, config: dict, health: list[dict],
                               window: str, start: datetime, now: datetime,
                               output: Path, held_articles: int = 0,
                               waiting_articles: int = 0,
                               held_items: list[dict] | None = None) -> dict:
    """One Word status per eligible empty 30m slot, not a fabricated news report.

    Distinct FROM the 22:00 news rollup: no 'interval_item' kind is written
    for a zero-news receipt, so the daily Word contains only accepted
    photographed real news. Same private CAS guards all redundant clocks.
    An authentic already-reserved/accepted article email in this same UTC
    window suppresses the zero-news notice.
    """
    if (type(held_articles) is not int or not 0 <= held_articles <= 200 or
            type(waiting_articles) is not int or not 0 <= waiting_articles <= 200):
        raise RuntimeError("interval_status_invalid_hold_count")
    for held_item in (held_items or []):
        validate_story(held_item, config)
        if not isinstance(held_item.get("reason"), str):
            raise RuntimeError("invalid_held_item_reason")
    if len(held_items or []) > held_articles:
        raise RuntimeError("held_items_outnumber_hold_count")
    expected_ids = [feed["id"] for feed in config["feeds"]]
    if (len(health) != len(expected_ids) or
            [row.get("feed_id") for row in health] != expected_ids or
            any(row.get("status") not in ("ok", "failed") for row in health)):
        raise RuntimeError("source_health_metadata_missing_or_untrusted")
    cutoff = start + timedelta(minutes=30)
    for entry in state["entries"].values():
        if not isinstance(entry, dict) or entry.get("kind") != "interval_item":
            continue
        for field in ("accepted_at", "reserved_at"):
            stamp = entry.get(field)
            if not isinstance(stamp, str):
                continue
            try:
                when = datetime.fromisoformat(stamp)
                if when.tzinfo is not None and start <= when.astimezone(timezone.utc) < cutoff:
                    return {"status": "interval_news_already_recorded_no_empty_status",
                            "smtp_accepted": False}
            except ValueError:
                raise RuntimeError("private_accepted_timestamp_invalid") from None
    degraded = coverage_degraded_count(health)
    named_failures = [row for row in health
                      if row["status"] != "ok"
                      and not confirmed_dead(row["feed_id"])]
    source_rows = []
    for row in health:
        count = row.get("verified_links", 0)
        if type(count) is not int or count < 0 or count > 10000:
            raise RuntimeError("source_health_metadata_missing_or_untrusted")
        source_rows.append({
            "feed_id": row["feed_id"], "status": row["status"],
            "verified_links": count if row["status"] == "ok" else 0,
            "error_type": None if row["status"] == "ok" else "original_feed_unavailable",
        })
    title = ("رصد | تقرير حالة المتابعة الساعية | "
             + cairo_display_time(start))
    pending = held_articles + waiting_articles
    report = {
        "title": title, "display_window_start": cairo_display_time(start),
        "display_window_end": cairo_display_time(now),
        "coverage": ("ORIGINAL_IMAGE_HOLD_NO_VERIFIED_DELIVERY" if pending
                     else "SOURCE_LIMITED_NO_VERIFIED_NEW_DELIVERY" if degraded
                     else "NO_VERIFIED_NEW_DELIVERY"),
        "verified_links": sum(row["verified_links"] for row in source_rows),
        "articles": [], "sources": source_rows,
        "held_candidates": held_items or [],
        "scope_note": (
            f"{len(config['feeds'])} مصدرًا من قنوات RSS المفعّلة"
            " ضمن سجل بحث يضم 100 مصدرًا؛ والبقية قيد التأهيل وليست"
            " مرصودة تلقائيًا. عدد الروابط لا يعني شمول السوق."
        ),
        "limitations": (
            ("هذا تقرير حالة تشغيل لا يحمل أخبارًا أو صورًا غير موثقة؛ "
             f"ظهرت {pending} مواد مطابقة غير مُسلّمة بسبب تعذّر "
             "توثيق صور صفحات الناشرين الأصلية؛ ستظل قابلة لإعادة الفحص. "
             if pending else
             "هذا تقرير حالة تشغيل وليس تقريرًا صحفيًا مصورًا؛ لم توجد أخبار "
             "جديدة مستوفية لشروط الإرسال وغير موجودة في سجل التسليم خلال الفحص.")
            + " لا يثبت ذلك عدم نشر أخبار في السوق أو اكتمال تغطية كل الناشرين."
            " عدّاد روابط RSS يعبّر عن عناصر التغذيات المقروءة فعلًا"
            " في هذه الدورة، وليس عدد الأخبار المتعلقة بالوزارة أو"
            " دليلًا على اكتمال سوق الأخبار."
            + (coverage_short_clause(config, named_failures)
               if degraded else "")
        ),
    }
    doc = output / "RASD-Half-Hour-No-New-Verified-News-Status.docx"
    render_docx(report, doc)
    from docx import Document
    if (not doc.is_file() or
            not 3000 <= doc.stat().st_size <= MAX_WORD_BYTES or
            Document(doc).inline_shapes):
        doc.unlink(missing_ok=True)
        raise RuntimeError("interval_status_word_integrity_hold")
    key = digest_key("interval-status:" + window)
    if key in state["entries"]:
        return {"status": "interval_status_already_reserved_or_sent",
                "smtp_accepted": False}
    prepared_pair = prepare_report_pair(doc)
    reservation = ledger.reserve(key, recipient)
    if reservation != "reserved":
        return {"status": "interval_status_not_reserved",
                "smtp_accepted": False}
    receipt = send_one_word(
        doc, sender=sender, recipient=recipient, password=password,
        subject=title, key=key, prepared_pair=prepared_pair,
        body_text=("نشرة الحالة الساعية مرفقة في Word."
                   + (" بعض المواد المطابقة معلّقة لعدم توافر صور ناشرين أصلية؛"
                      " لا تُعد أخبارًا مُسلّمة." if pending else
                      " لا توجد أخبار جديدة موثقة مُسلّمة في هذه الدورة.")
                   + " حالة أي مصدر متعذر مذكورة صراحة في المرفق."),
    )
    ledger.mark_smtp_accepted(key, receipt)
    return {"status": (
                "interval_evidence_hold_status_smtp_accepted_unconfirmed_inbox"
                if pending else "interval_status_smtp_accepted_unconfirmed_inbox"),
            "items": 0, "held_articles": held_articles,
            "waiting_articles": waiting_articles,
            "source_limited": bool(degraded or pending),
            "smtp_accepted": True}


def run_scheduled(mode: str, clock: datetime | None = None) -> dict:
    phase_marker("start:" + mode)
    require_github_scheduler()
    phase_marker("schedule_authorized")
    now = datetime.now(timezone.utc) if clock is None else clock
    schedule_kind = os.environ.get("RASD_JOB_CRON", "")
    owner_control = os.environ.get("GITHUB_WORKFLOW_REF") == OWNER_CONTROL_WORKFLOW
    if owner_control:
        if mode != require_owner_control():
            raise RuntimeError("owner_control_mode_mismatch")
        # Internal mapping only AFTER separate exact workflow and action validation.
        # The normal current interval and bounded daily recovery share existing CAS.
        schedule_kind = HALF_HOUR_CRON
    owner_oneoff = mode in {"rollup_owner_once", "interval_owner_once"}
    if mode == "interval_owner_once" and (
            os.environ.get("RASD_OWNER_PUSH_CONFIRM") !=
            "RASD-OWNER-NEWSROOM-2026-10-24"):
        raise RuntimeError("wrong_owner_newsroom_marker")
    event = os.environ.get("GITHUB_EVENT_NAME")
    if owner_oneoff:
        if event != "push" or schedule_kind:
            raise RuntimeError("owner_oneoff_mode_event_mismatch")
        # One-time, exact owner-initiated backfill; never a regular push,
        # workflow_dispatch, another account, or a different Cairo day.
        local = now.astimezone(CAIRO)
        marker = os.environ.get("RASD_OWNER_PUSH_CONFIRM")
        approved = (
            (mode == "rollup_owner_once"
             and marker == "RASD-OWNER-DAILY-2026-10-23"
             and local.date().isoformat() == "2026-10-23"
             and local.hour == 22)
            or
            (mode == "interval_owner_once"
             and marker == "RASD-OWNER-NEWSROOM-2026-10-24"
             and local.date().isoformat() == "2026-10-24" and 14 <= local.hour < 21)
        )
        if not approved:
            raise RuntimeError("owner_oneoff_mode_outside_cairo_date_window")
        phase = "rollup" if mode == "rollup_owner_once" else "interval"
    else:
        # require_github_scheduler() already authenticates normal schedules.
        # Reject only real push contexts here; offline tests explicitly mock
        # the outer guard and must remain independent of ambient CI event.
        if event == "push":
            raise RuntimeError("manual_or_push_cannot_start_periodic_delivery")
        phase = scheduled_phase(schedule_kind, now)
    # GitHub may drop or delay the exact 22:00 Cairo event. The next
    # authentic half-hour schedule occurrence is allowed to reconcile ONE
    # missing daily bulletin from the most recent completed 22:00 window.
    # Never allow manual_dispatch, PR, alternate cron, or unbounded replay.
    recovery = mode == "rollup_recovery"
    if recovery and schedule_kind not in (HALF_HOUR_CRON, BACKUP_HALF_HOUR_CRON, CLOUDFLARE_CRON):
        raise RuntimeError("daily_recovery_not_half_hour_schedule")
    if phase == "skip" and not recovery:
        return {"status": "skip_non_target_cairo_slot", "smtp_accepted": False}
    # 22:07 and 22:18 Cairo are backup opportunities for the 22:00
    # bulletin; NEVER issue another interval email during its window.
    if recovery and phase == "skip":
        local = now.astimezone(CAIRO)
        if local.hour != 22 or local.minute < 7:
            return {"status": "skip_non_target_cairo_slot", "smtp_accepted": False}
    if mode != phase and not (recovery and phase in ("interval", "skip")) and not owner_oneoff:
        raise RuntimeError("scheduled_mode_cron_mismatch")
    # A stale 22:00 report is a manual-reconciliation task, never an
    # automatic surprise email when an unrelated Word-parser fix ships.
    # Return BEFORE reading private credentials/CAS; do NOT invent a hold
    # reservation or overwrite historical SMTP state.
    if recovery and not automatic_daily_recovery_window(now)[1]:
        return {"status": "expired_daily_recovery_requires_owner_review",
                "smtp_accepted": False, "cas_mutated": False,
                "private_ledger_read": False}
    sender, recipient, password, ledger = protected_credentials()
    phase_marker("credentials_and_ledger_ready")
    config = json.loads(Path("sources_newsroom_active.json").read_text(encoding="utf-8"))
    window, day, start = cairo_window(now)
    if recovery:
        day, _within_approved_recovery_age = automatic_daily_recovery_window(now)
    state, _ = ledger.read()
    phase_marker("ledger_state_loaded")
    with tempfile.TemporaryDirectory(prefix="rasd-scheduled-") as folder:
        output = Path(folder)
        if mode in ("interval", "interval_owner_once"):
            phase_marker("discovery_start")
            health = []
            available = discover_interval_news(
                config, now, allow_degraded=True, source_records=health,
                **({"age_hours":48} if mode == "interval_owner_once" else {}))
            phase_marker("discovery_done")
            # Recorded before any delivery decision, so an empty hour is
            # recorded too and the guard can tell "clean" from "not run".
            persist_source_health(ledger, window, health)
            if mode != "interval_owner_once":
                # Approved stories that scrolled off their feed but are still
                # inside the freshness window are carried back into the pool
                # instead of being counted as lost.
                try:
                    _previous = (upgraded_ledger(state).get("queue") or {}).get("waiting") or {}
                    _carried = carried_waiting_items(
                        _previous, state.get("entries", {}), now,
                        config.get("delivery_max_age_hours"))
                except (RuntimeError, ValueError, AttributeError):
                    # A malformed or absent queue must never stop delivery.
                    print("::warning::RASD_QUEUE_CARRY_FAILED", flush=True)
                    _carried = []
                if _carried:
                    _seen = {a.get("id") for a in available}
                    available = available + [a for a in _carried
                                              if a.get("id") not in _seen]
                    print("RASD_QUEUE_CARRIED_BACK count=%d" % len(_carried),
                          flush=True)
            if mode == "interval_owner_once":
                # Retrospective only: strictly Oct23 publisher timestamps.
                available = [a for a in available
                             if a["published_at_cairo"].startswith("2026-10-23 ")]
            unsent = [a for a in available if a["id"] not in state["entries"]]
            from event_identity import distinct_publisher_coverages, related_event_pairs
            history = [v["news"] for v in state["entries"].values()
                       if isinstance(v, dict)
                       and v.get("kind") == "interval_item"
                       and v.get("status") in ("reserved", "smtp_accepted")
                       and isinstance(v.get("news"), dict)]
            stories, repeated_events = distinct_publisher_coverages(unsent, history)
            related=related_event_pairs(stories,history)
            if related:
                print("RASD_POSSIBLE_RELATED_COVERAGE_PAIRS="+str(len(related)),flush=True)
                linked_ids={b for a,b in related}
                stories=[{**item,"possible_related_coverage":True} if item["id"] in linked_ids
                         else item for item in stories]
            if repeated_events:
                print("RASD_SAME_EVENT_HELD_COUNT=" + str(len(repeated_events)),
                      flush=True)
            if not stories:
                if mode == "interval_owner_once":
                    return {"status": "no_new_verified_news", "smtp_accepted": False}
                if os.environ.get("RASD_SMART_NO_EMPTY_INTERVAL_EMAIL") == "true":
                    return smart_interval_no_mail(
                        config=config, health=health, window=window)
                return send_empty_interval_status(
                    ledger=ledger, recipient=recipient, sender=sender,
                    password=password, state=state, config=config, health=health,
                    window=window, start=start, now=now, output=output)
            # Do not fail all delivery when an irregular GitHub cron lets
            # more than one Word's worth of newly published stories accumulate.
            # Oldest accepted publication goes first so backlog cannot age out
            # solely because newer feed items repeatedly take priority.
            # Newest-first is the owner's 14 Dec decision and stays. Without
            # reserved slots a run whose arrivals exceed MAX_BATCH would never
            # serve the tail of this queue: the oldest waiting item loses every
            # hour and ages out undelivered.
            stories = order_stories_for_delivery(stories, config)
            stories, backlog, oldest_reserved = select_delivery_batch(
                stories, MAX_BATCH,
                per_source_cap=config.get("max_batch_per_source", MAX_BATCH),
                reserved_oldest=RESERVED_OLDEST_SLOTS)
            if backlog or oldest_reserved:
                print("RASD_OLDEST_BACKLOG_RESERVED slots=%d used=%d ids=%s"
                      % (RESERVED_OLDEST_SLOTS, len(oldest_reserved),
                         ",".join(oldest_reserved) or "-"), flush=True)
            phase_marker("selection_done")
            waiting = len(backlog)
            if waiting:
                print("::warning::RASD_VERIFIED_STORIES_BACKLOG_PENDING="
                      + str(waiting), flush=True)
            title = ("رصد | استدراك أخبار 23 أكتوبر بصور ناشريها الأصلية"
                     if mode == "interval_owner_once" else
                     "رصد | أخبار جديدة من الفحص الدوري | " + cairo_display_time(start))
            held_items = []
            try:
                doc, delivered, held_count, limited = prepare_source_limited_verified_word(
                    stories, config, output, title=title,
                    start=cairo_display_time(start),
                    end=cairo_display_time(now), source_records=health,
                    held_items=held_items,
                    **({"pending_approved_news":waiting} if waiting else {}))
            except RuntimeError as exc:
                # Every discovered, approved article was attempted, but NONE
                # had a verified original-publisher screenshot. This is a
                # source-access HOLD (not a system crash, fake success or
                # authorization to email RSS-only text). Do not reserve or
                # mutate private state: a later run can safely retry.
                # Any other issue (digest, DOCX, corruption, credentials)
                # remains a hard failure and must not be hidden.
                if str(exc) != "no_original_publisher_page_verified":
                    raise
                if mode == "interval_owner_once":
                    return {
                        "status": "hold_all_original_publisher_captures_unavailable",
                        "items": 0,
                        "eligible_articles": len(stories) + waiting,
                        "held_articles": len(stories),
                        "waiting_articles": waiting,
                        "smtp_accepted": False,
                        "coverage_status": "SOURCE_ACCESS_HOLD_NO_DELIVERY",
                    }
                if os.environ.get("RASD_SMART_NO_EMPTY_INTERVAL_EMAIL") == "true":
                    return smart_interval_no_mail(
                        config=config, health=health, window=window,
                        held_articles=len(stories), waiting_articles=waiting)
                return send_empty_interval_status(
                    ledger=ledger, recipient=recipient, sender=sender,
                    password=password, state=state, config=config, health=health,
                    window=window, start=start, now=now, output=output,
                    held_articles=len(stories), waiting_articles=waiting,
                    held_items=held_items)
            phase_marker("interval_word_ready")
            # Only successfully captured/embedded originals enter private CAS.
            # Blocked items remain unsent, so later scheduled scans can retry.
            prepared_pair = prepare_report_pair(doc)
            reserve_stories(ledger, delivered, day)
            message_key = digest_key("interval:" + window + ":" + ",".join(x["id"] for x in delivered))
            subject = title + (" [تغطية جزئية/متأخرة]" if limited or waiting else "")
            phase_marker("interval_smtp_start")
            receipt = send_one_word(
                doc, sender=sender, recipient=recipient,
                password=password, subject=subject, key=message_key,
                body_text=(INTERVAL_BODY_INTRO
                           + unavailable_source_sentence(config, health)),
                prepared_pair=prepared_pair)
            phase_marker("interval_smtp_accepted")
            # SMTP accepts exactly one Word message containing N stories.
            # Persist all N receipts together in ONE private CAS commit, not
            # N separate writes that can leave a half-accepted daily rollup.
            ledger.mark_smtp_accepted_many(
                [article["id"] for article in delivered], receipt)
            # The queue is persisted only after the deliveries are durable, so
            # an item that went out this hour is never counted as lost.
            persist_waiting_queue(ledger, backlog,
                                  {article["id"] for article in delivered},
                                  now, config)
            phase_marker("interval_ledger_committed")
            return {"status": "smtp_accepted_unconfirmed_inbox",
                    "items": len(delivered), "source_limited": bool(limited or waiting),
                    "original_screenshots_held": held_count,
                    "waiting_approved_news": waiting}
        if mode in ("rollup", "rollup_recovery", "rollup_owner_once"):
            rollup_key = digest_key("rollup:" + day)
            if rollup_key in state["entries"]:
                # Reserved is NOT SMTP accepted; and SMTP accepted is NOT
                # evidence of inbox arrival. Preserve exactly-once blocking
                # for BOTH states; only report the true durable ledger status.
                existing = state["entries"][rollup_key]
                if not isinstance(existing, dict):
                    raise RuntimeError("daily_rollup_ledger_entry_invalid")
                actual = existing.get("status")
                if actual == "reserved":
                    return {
                        "status": "rollup_reserved_pending_manual_reconciliation",
                        "smtp_accepted": False,
                        "inbox_delivery_verified": False,
                        "manual_reconciliation_required": True,
                    }
                if actual == "smtp_accepted":
                    return {
                        "status": "rollup_already_smtp_accepted_unconfirmed_inbox",
                        "smtp_accepted": False,  # no NEW SMTP in this run
                        "inbox_delivery_verified": False,
                        "manual_reconciliation_required": False,
                    }
                if actual == "hold":
                    return {
                        "status": "rollup_ledger_hold_requires_review",
                        "smtp_accepted": False,
                        "inbox_delivery_verified": False,
                        "manual_reconciliation_required": True,
                    }
                raise RuntimeError("daily_rollup_ledger_status_invalid")
            phase_marker("rollup_start")
            stories = news_for_rollup(state, day, config, allow_overflow=True)
            phase_marker("rollup_items_validated")
            day_label, end_label = cairo_rollup_label(day)
            parts = split_rollup_parts(stories, state)
            if len(parts) > 1:
                print("RASD_ROLLUP_SPLIT parts=%d items=%d"
                      % (len(parts), len(stories)), flush=True)
                return send_split_rollup(
                    parts=parts, day=day, config=config, output=output,
                    state=state, ledger=ledger, sender=sender,
                    recipient=recipient, password=password,
                    day_label=day_label, end_label=end_label)
            if not stories:
                # No accepted verified newsroom items is itself a genuine
                # daily operational fact. Deliver an explicitly labelled
                # ZERO-news status Word, NOT a fabricated news report.
                # No candidate or fake image is inserted.
                title = "رصد | تقرير حالة المتابعة: لا أخبار مصوّرة مُسلّمة | " + day_label
                report = {
                    "title": title,
                    "display_window_start": "الساعة 22:00 من اليوم السابق بتوقيت القاهرة",
                    "display_window_end": end_label,
                    "coverage": "NO_ACCEPTED_VERIFIED_NEWS",
                    "ministry_media_grid": True,
                    "verified_links": 0,
                    "articles": [],
                    "sources": [],
                    "limitations": (
                        "هذا تقرير حالة تشغيل وليس تقرير تغطية صحفية كاملة. "
                        "لم تُقبل أي رسائل ساعية تحتوي صور صفحات ناشرين "
                        "موثقة ضمن نافذة الـ24 ساعة المنتهية عند 22:00 القاهرة. "
                        "العدد صفر يخص الرسائل المقبولة في سجل التسليم الخاص "
                        "ولا يثبت عدم نشر أخبار في السوق؛ قد تكون أخبار "
                        "منشورة لكن التقاط صفحة الناشر أو قراءة RSS معلقًا."
                    ),
                }
                doc = output / "RASD-Daily-No-Verified-News-Status.docx"
                render_docx(report, doc)
                from docx import Document
                if (not doc.is_file() or
                        not 3000 <= doc.stat().st_size <= MAX_WORD_BYTES or
                        Document(doc).inline_shapes):
                    doc.unlink(missing_ok=True)
                    raise RuntimeError("daily_status_word_integrity_hold")
                no_news = True
            else:
                title = "رصد | التقرير المجمع للأخبار المرسلة | " + day_label
                try:
                    if os.environ.get("RASD_DAILY_SENT_ARCHIVE_ENABLED") == "true":
                        # Production daily report is ONE consolidated copy
                        # of already DELIVERED originals, never a new browser
                        # visit that the publisher may now block.
                        from daily_sent_consolidator import consolidate_sent_words
                        doc, _ = consolidate_sent_words(
                            stories, state, output, sender=sender,
                            recipient=recipient, app_password=password,
                            approved_copy=approved_report_copy(sender, recipient),
                            title=title,
                            start="الساعة 22:00 من اليوم السابق بتوقيت القاهرة",
                            end=end_label, config=config,
                            source_health=day_source_health(state, day))
                    else:
                        # Offline legacy/test mode: no IMAP and no new sends.
                        doc, _ = prepare_word(
                            stories, config, output, title=title,
                            start="الساعة 22:00 من اليوم السابق بتوقيت القاهرة",
                            end=end_label)
                    photo_hold = False
                except RuntimeError as exc:
                    # A publisher can revoke public browser access AFTER an
                    # alert was genuinely delivered. Do not fabricate/omit
                    # accepted stories or turn any integrity error into success.
                    if str(exc) != "publisher_screenshot_hold":
                        raise
                    title = ("رصد | تقرير حالة: أخبار مُرسلة وصورها غير متاحة"
                             " لإعادة الالتقاط | " + day_label)
                    report = {
                        "title": title,
                        "display_window_start":
                            "الساعة 22:00 من اليوم السابق بتوقيت القاهرة",
                        "display_window_end": end_label,
                        "coverage": "PREVIOUSLY_ACCEPTED_NEWS_IMAGE_HOLD",
                        "verified_links": len(stories),
                        "articles": stories,  # Source URLs and titles, no images.
                        "sources": [],
                        "limitations": (
                            "هذه نشرة حالة للمراسلات المُثبتة في السجل الخاص"
                            " وليست التقرير اليومي المصوّر النهائي. الأخبار"
                            " التالية كانت قد أُرسلت بصورها الأصلية في رسائل"
                            " ساعية سابقة، لكن صور الصفحات تعذّر إعادة"
                            " التقاطها الآن من الناشر؛ لا نختلق صورًا بديلة."
                            " راجع التنبيهات الأصلية المحفوظة في البريد."
                        ),
                    }
                    doc = output / "RASD-Daily-Sent-News-Image-HOLD.docx"
                    render_docx(report, doc)
                    from docx import Document
                    if (not doc.is_file() or
                            not 3000 <= doc.stat().st_size <= MAX_WORD_BYTES or
                            len(Document(doc).inline_shapes) != 0):
                        doc.unlink(missing_ok=True)
                        raise RuntimeError("daily_image_hold_word_integrity_hold")
                    photo_hold = True
                no_news = False
            official_status, official_count = "NOT_ENABLED", 0
            official_hold_note = ""
            if (mode in ("rollup", "rollup_recovery")
                    and os.environ.get("RASD_DAILY_OFFICIAL_APPEND_ENABLED") == "true"):
                from daily_official_section import append_official_daily
                try:
                    doc, official_status, official_count = append_official_daily(
                        doc, output, target_day=date.fromisoformat(day))
                except Exception as exc:
                    official_status, official_count = "HOLD_BASE_REPORT_PRESERVED", 0
                    hold_code, official_hold_note = official_hold_reason(exc)
                    print("RASD_DAILY_OFFICIAL_HOLD code=" + hold_code +
                          " error=" + type(exc).__name__)
            date_only_status, date_only_rows = "NOT_ENABLED", []
            if (mode in ("rollup","rollup_recovery") and
                    config.get("daily_date_only_press_enabled") is True):
                from daily_date_only_press import ACTIVATION, collect, append_section
                if date.fromisoformat(day) >= ACTIVATION:
                    try:
                        date_only_rows,date_only_status=collect(
                            config,state,output,date.fromisoformat(day),now)
                        doc=append_section(doc,output,date_only_rows,date_only_status,
                                           date.fromisoformat(day))
                    except Exception:
                        date_only_rows=[]
                        date_only_status="HOLD_BASE_REPORT_PRESERVED"
            prepared_pair = prepare_report_pair(doc)
            if date_only_rows:
                from daily_date_only_press import reserve_daily
                reservation=reserve_daily(ledger,rollup_key,recipient,date_only_rows)
            else:
                reservation = ledger.reserve(rollup_key, recipient)
            if reservation != "reserved":
                return {"status": "rollup_not_reserved", "smtp_accepted": False}
            status_notice = no_news or (not no_news and photo_hold)
            description = (
                "تقرير حالة الرصد مرفق في ملف Word. لم يُقبل إرسال أخبار "
                "صحفية مصوّرة ضمن النافذة وفق سجل التسليم؛ لا يثبت ذلك "
                "عدم نشر أخبار، وقد تكون بعض المصادر أو أدلة الصور معلقة.\n"
                if no_news else (
                    "تقرير حالة الرصد مرفق في ملف Word. العناوين والروابط "
                    "لأخبار سبق قبول إرسالها موثقة، لكن تعذر إعادة التقاط "
                    "صور الناشرين. هذا ليس تقريرًا صحفيًا مصورًا نهائيًا.\n"
                    if photo_hold else None))
            mail_args = {
                "sender": sender, "recipient": recipient, "password": password,
                "subject": title, "key": rollup_key,
            }
            # The ministry note belongs to every state of that section, not
            # only to the held one: a day with news and a verified section used
            # to send a body that never mentioned the section at all.
            if official_note_required(status_notice, official_status):
                if description is None:
                    description = (
                        "التقرير الصحفي المجمع مرفق في ملف Word، وفق الأخبار "
                        "التي سبق قبول إرسالها.\n")
                description += official_section_note(
                    official_status, official_hold_note)
                mail_args["body_text"] = description
            if date_only_rows:
                mail_args["subject"] += " [قسم أخبار إضافية]"
                mail_args["body_text"] = (mail_args.get("body_text") or
                    "التقرير الصحفي المجمع مرفق في ملف Word.\n") + (
                    "يتضمن قسمًا مستقلًا لأخبار موثقة بيوم النشر دون ساعة مؤكدة: "
                    +str(len(date_only_rows))+" خبرًا. لا تدخل هذه الأخبار في عدد التنبيهات السابقة.\n")
            elif date_only_status=="HOLD_BASE_REPORT_PRESERVED":
                mail_args["body_text"]=(mail_args.get("body_text") or
                    "التقرير الصحفي المجمع مرفق في ملف Word.\n")+(
                    "تعذر استكمال قسم الأخبار ذات الساعة غير المؤكدة؛ حُفظ التقرير الأساسي.\n")
            phase_marker("rollup_smtp_start")
            receipt = send_one_word(doc, prepared_pair=prepared_pair, **mail_args)
            phase_marker("rollup_smtp_accepted")
            if date_only_rows:
                from daily_date_only_press import accept_daily
                accept_daily(ledger,rollup_key,date_only_rows,receipt)
            else:
                ledger.mark_smtp_accepted(rollup_key, receipt)
            return {
                "status": (
                    "daily_no_verified_news_status_smtp_accepted_unconfirmed_inbox"
                    if no_news else (
                        "daily_image_hold_status_smtp_accepted_unconfirmed_inbox"
                        if photo_hold else "daily_smtp_accepted_unconfirmed_inbox")),
                "items": len(stories),
                "official_section_status": official_status,
                "official_section_items": official_count,
                **({"date_only_section_status":date_only_status,
                    "date_only_section_items":len(date_only_rows)}
                   if date_only_status!="NOT_ENABLED" else {}),
                "is_explicit_zero_accepted_news_notice": no_news,
                "is_explicit_image_capture_hold_notice": (
                    not no_news and photo_hold),
            }
    raise RuntimeError("unsupported_scheduled_mode")



# Only fixed, reviewed failure codes may leave the public GitHub runner.
# Never print an exception's arbitrary text, URL, secret or private ledger.
PUBLIC_SCHEDULED_HOLD_CODES = frozenset({
    "report_copy_recipient_not_approved",
    "report_copy_recipient_required",
    "private_ledger_commit_not_visible",
    "private_ledger_commit_receipt_invalid",
    "private_ledger_request_failed",
    "private_ledger_read_invalid",
    "private_ledger_payload_invalid",
    "batch_reservation_not_eligible",
    "news_already_reserved_or_sent",
    "smtp_receipt_persistence_uncertain_manual_reconcile",
    "smtp_uncertain_reconcile_sent_manually",
    "report_pdf_integrity_hold",
    "word_screenshot_identity_hold",
    "gmail_attachment_size_hold",
    "source_not_healthy",
    "news_inventory_silent_truncation_hold",
    "rollup_exceeds_60_verified_items_manual_review",
    "daily_status_word_integrity_hold",
    "interval_status_word_integrity_hold",
    "original_capture_digest_mismatch",
    "daily_consolidated_original_digest_hold",
    "daily_consolidated_word_size_hold",
    "daily_consolidation_duplicate_article_hold",
    "daily_consolidation_incomplete_private_ledger",
    "daily_consolidation_item_count_hold",
    "daily_consolidation_ledger_integrity_hold",
    "daily_consolidation_missing_original_images",
    "daily_imap_archive_unavailable_hold",
    "daily_imap_login_hold",
    "daily_sent_attachment_identity_hold",
    "daily_sent_attachment_missing",
    "daily_sent_batch_count_hold",
    "daily_sent_folder_identity_hold",
    "daily_sent_folder_list_hold",
    "daily_sent_folder_select_hold",
    "daily_sent_grid_article_identity_hold",
    "daily_sent_grid_card_identity_hold",
    "daily_sent_grid_card_order_hold",
    "daily_sent_grid_cover_identity_hold",
    "daily_sent_grid_image_count_hold",
    "daily_sent_grid_image_relationship_hold",
    "daily_sent_grid_missing_originals_hold",
    "daily_sent_grid_original_jpeg_hold",
    "daily_sent_grid_original_url_hold",
    "daily_sent_grid_original_visual_hold",
    "daily_sent_grid_publication_date_hold",
    "daily_sent_image_count_hold",
    "daily_sent_image_order_hold",
    "daily_sent_image_relationship_hold",
    "daily_sent_jpeg_signature_hold",
    "daily_sent_jpeg_visual_hold",
    "daily_sent_message_ambiguous",
    "daily_sent_message_fetch_hold",
    "daily_sent_message_headers_hold",
    "daily_sent_message_identity_hold",
    "daily_sent_message_not_found",
    "daily_sent_message_size_hold",
    "daily_sent_original_headlines_hold",
    "daily_sent_original_urls_hold",
})


def safe_scheduled_hold_reason(error: Exception) -> str:
    """Expose only allowlisted operational diagnosis; no raw exception text."""
    if type(error) in (RuntimeError, ValueError):
        if str(error) in PUBLIC_SCHEDULED_HOLD_CODES:
            return str(error)
    return "other_held_failure"


# Bounded, fixed-shape failure diagnosis for the public Actions run summary.
# Only a coarse phase trail, the exception type, a scrubbed message and the
# last frames are exposed: never article bodies, private ledger content,
# credentials or an arbitrary exception string from an untrusted response.
PHASE_BREADCRUMBS: list[str] = []
MAX_PHASE_BREADCRUMBS = 40
SUMMARY_MAX_LINES = 40
_SECRET_ENV_NAME = re.compile(r"(PASSWORD|TOKEN|SECRET|CREDENTIAL|KEY)", re.I)


def phase_marker(name: str) -> None:
    """Record one coarse phase marker so a later failure names its stage."""
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name):
        return
    PHASE_BREADCRUMBS.append(name)
    del PHASE_BREADCRUMBS[:-MAX_PHASE_BREADCRUMBS]


def scrub_secrets(text: str) -> str:
    """Remove configured secret values from text before it leaves the runner."""
    cleaned = text
    for key, value in os.environ.items():
        if (_SECRET_ENV_NAME.search(key) and isinstance(value, str)
                and len(value) >= 8):
            cleaned = cleaned.replace(value, "<redacted>")
    return cleaned


def failure_diagnostics(error: BaseException) -> str:
    """Exception type, scrubbed message, phase trail and last frames only."""
    lines = [
        "RASD_FAILURE_TYPE=" + type(error).__name__,
        "RASD_FAILURE_MESSAGE=" + scrub_secrets(str(error))[:600],
        "RASD_FAILURE_PHASES=" + (",".join(PHASE_BREADCRUMBS[-12:]) or "none"),
    ]
    for frame in traceback.extract_tb(error.__traceback__)[-5:]:
        lines.append("RASD_FAILURE_FRAME=" + Path(frame.filename).name
                     + ":" + str(frame.lineno) + ":" + frame.name)
    return "\n".join(lines[:SUMMARY_MAX_LINES])


def write_failure_diagnostics(error: BaseException) -> None:
    """Print the diagnosis and mirror it into the run summary when available."""
    block = failure_diagnostics(error)
    print(block, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not summary:
        return
    try:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("### RASD scheduled failure\n```\n" + block + "\n```\n")
    except OSError:
        return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=["interval", "interval_owner_once", "rollup", "rollup_recovery", "rollup_owner_once", "dry_run"],
        required=True)
    args = parser.parse_args()
    if args.mode == "dry_run":
        # NO credentials, private state, browser or SMTP.
        slot, day, _ = cairo_window(datetime.now(timezone.utc))
        print(json.dumps({"mode": "dry_run_no_network", "slot": slot, "cairo_day": day,
                          "smtp_sent": False, "schedule_live": False}))
        return
    try:
        result = run_scheduled(args.mode)
        if result.get("status") == "hold_all_original_publisher_captures_unavailable":
            print("::warning::RASD_SOURCE_ACCESS_HOLD: all approved original"
                  " publisher pages unavailable to hosted browser;"
                  " 0 emails, 0 private reservations; retry at next scheduled slot.",
                  flush=True)
        print(json.dumps(result, ensure_ascii=False))
    except Exception as error:
        print("RASD_SCHEDULED_HOLD_REASON="
              + safe_scheduled_hold_reason(error), flush=True)
        print("RASD_SCHEDULED_HOLD: inspect protected state; no blind resend")
        write_failure_diagnostics(error)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
