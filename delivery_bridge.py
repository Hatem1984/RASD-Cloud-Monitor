"""Gate 11: private delivery ledger and Gmail SMTP transport.

Public source code, but ALL delivery state and credentials stay private.
No delivery is attempted without explicit caller authorization.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import smtplib
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from monitor import article_id
from capture_public import APPROVED_PUBLISHERS, allowed_url

PRIVATE_REPO = "Hatem1984/RASD-Pilot"
PRIVATE_BRANCH = "rasd-private-delivery-state"
PRIVATE_FILE = "delivery-state.json"
HEX_ID = re.compile(r"^[0-9a-f]{24}$")
RECIPIENT_DIGEST = re.compile(r"^[0-9a-f]{64}$")
MAX_LEDGER_ITEMS = 20000
# Bounded read-only grace period for an acknowledged CAS write.
LEDGER_READBACK_DELAYS = (0.5, 1.0, 2.0)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


QUEUE_SCHEMA_VERSION = 3
QUEUE_MAX_WAITING = 5000
QUEUE_MAX_RECENT_LOSSES = 50
LOST_REASONS = ("vanished_from_feed", "expired_before_delivery")
DAY_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# Schema 4 adds the per-window source-health record. It lives here because
# this ledger is the only durable store the hourly run already writes to.
HEALTH_SCHEMA_VERSION = 4
HEALTH_DAYS_KEPT = 7
HEALTH_MAX_WINDOWS_PER_DAY = 48
WINDOW_KEY = re.compile(r"^(?:[01]\d|2[0-3]):00Z$")
FEED_KEY = re.compile(r"^[a-z][a-z0-9_-]{0,49}$")
FAILURE_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def empty_source_health() -> dict:
    """Which source failed in which window, kept for a week."""
    return {"days": {}}


def _validate_source_health(health: dict) -> dict:
    if not isinstance(health, dict) or set(health) != {"days"}:
        raise ValueError("invalid_source_health_shape")
    days = health["days"]
    if not isinstance(days, dict) or len(days) > HEALTH_DAYS_KEPT:
        raise ValueError("invalid_source_health_days")
    for day, windows in days.items():
        if not isinstance(day, str) or not DAY_KEY.fullmatch(day):
            raise ValueError("invalid_source_health_day")
        if (not isinstance(windows, dict)
                or len(windows) > HEALTH_MAX_WINDOWS_PER_DAY):
            raise ValueError("invalid_source_health_windows")
        for window, failures in windows.items():
            if not isinstance(window, str) or not WINDOW_KEY.fullmatch(window):
                raise ValueError("invalid_source_health_window")
            if not isinstance(failures, dict) or len(failures) > 200:
                raise ValueError("invalid_source_health_failures")
            for feed_id, code in failures.items():
                if not isinstance(feed_id, str) or not FEED_KEY.fullmatch(feed_id):
                    raise ValueError("invalid_source_health_feed")
                if not isinstance(code, str) or not FAILURE_KEY.fullmatch(code):
                    raise ValueError("invalid_source_health_code")
    return health


def record_source_health(state: dict, day: str, window: str,
                         failures: dict) -> dict:
    """Write one window's failures. Idempotent: a re-run cannot double count.

    An empty mapping still records the window, so the day knows how many runs
    it saw and the previous-window guard can tell "clean" from "not run".
    """
    state = upgraded_ledger(state)
    if not isinstance(day, str) or not DAY_KEY.fullmatch(day):
        raise ValueError("invalid_source_health_day")
    if not isinstance(window, str) or not WINDOW_KEY.fullmatch(window):
        raise ValueError("invalid_source_health_window")
    if not isinstance(failures, dict):
        raise ValueError("invalid_source_health_failures")
    clean = {}
    for feed_id, code in failures.items():
        if not isinstance(feed_id, str) or not FEED_KEY.fullmatch(feed_id):
            raise ValueError("invalid_source_health_feed")
        if not isinstance(code, str) or not FAILURE_KEY.fullmatch(code):
            raise ValueError("invalid_source_health_code")
        clean[feed_id] = code
    new = json.loads(json.dumps(state))
    days = new["source_health"]["days"]
    windows = days.setdefault(day, {})
    windows[window] = clean
    if len(windows) > HEALTH_MAX_WINDOWS_PER_DAY:
        raise ValueError("invalid_source_health_windows")
    for stale in sorted(days)[:-HEALTH_DAYS_KEPT]:
        days.pop(stale, None)
    _validate_source_health(new["source_health"])
    return new


def source_health_runs(state: dict, day: str) -> int:
    """How many windows were recorded for that day."""
    days = (state.get("source_health") or {}).get("days") or {}
    windows = days.get(day) or {}
    return len(windows)


def source_health_failures(state: dict, day: str) -> dict:
    """How many recorded windows each feed failed in, for that day."""
    days = (state.get("source_health") or {}).get("days") or {}
    windows = days.get(day) or {}
    counts = {}
    for failures in windows.values():
        for feed_id in failures:
            counts[feed_id] = counts.get(feed_id, 0) + 1
    return counts


def failed_in_previous_window(state: dict, day: str, window: str,
                              feed_id: str) -> bool:
    """Did this feed fail in the window immediately before this one?

    A reviewed publisher-side fault is only excused while it is intermittent.
    Failing hour after hour is a real loss of coverage.
    """
    try:
        hour = int(window.split(":")[0])
        when = datetime.fromisoformat(day + "T00:00:00+00:00")
    except (AttributeError, ValueError):
        raise ValueError("invalid_source_health_window") from None
    if hour == 0:
        previous_day = (when - timedelta(days=1)).date().isoformat()
        previous_window = "23:00Z"
    else:
        previous_day = day
        previous_window = "%02d:00Z" % (hour - 1)
    days = (state.get("source_health") or {}).get("days") or {}
    failures = (days.get(previous_day) or {}).get(previous_window)
    if not isinstance(failures, dict):
        return False
    return feed_id in failures


HEALTH_EXCUSE_MAX_CONSECUTIVE_HOURS = 3
HEALTH_EXCUSE_MAX_CONSECUTIVE_DAYS = 3


def _hour_of(window: str) -> int:
    if not isinstance(window, str) or not WINDOW_KEY.fullmatch(window):
        raise ValueError("invalid_source_health_window")
    return int(window.split(":")[0])


def _previous_window(day: str, window: str) -> tuple[str, str]:
    hour = _hour_of(window)
    if not isinstance(day, str) or not DAY_KEY.fullmatch(day):
        raise ValueError("invalid_source_health_day")
    when = datetime.fromisoformat(day + "T00:00:00+00:00")
    if hour == 0:
        return (when - timedelta(days=1)).date().isoformat(), "23:00Z"
    return day, "%02d:00Z" % (hour - 1)


def _failures_in(state: dict, day: str, window: str):
    days = (state.get("source_health") or {}).get("days") or {}
    return (days.get(day) or {}).get(window)


def _consecutive_failed_windows(state: dict, day: str, window: str,
                                feed_id: str) -> int:
    """How many windows in a row, ending at the previous one, held this feed."""
    streak = 0
    cursor_day, cursor_window = day, window
    while streak < HEALTH_EXCUSE_MAX_CONSECUTIVE_HOURS:
        cursor_day, cursor_window = _previous_window(cursor_day, cursor_window)
        failures = _failures_in(state, cursor_day, cursor_window)
        if not isinstance(failures, dict) or feed_id not in failures:
            break
        streak += 1
    return streak


def _consecutive_failed_days(state: dict, day: str, feed_id: str) -> int:
    """How many days in a row, ending yesterday, recorded this feed failing."""
    days = (state.get("source_health") or {}).get("days") or {}
    when = datetime.fromisoformat(day + "T00:00:00+00:00")
    streak = 0
    for step in range(1, HEALTH_EXCUSE_MAX_CONSECUTIVE_DAYS + 1):
        previous = (when - timedelta(days=step)).date().isoformat()
        windows = days.get(previous)
        if not isinstance(windows, dict):
            break
        if not any(feed_id in (failures or {}) for failures in windows.values()):
            break
        streak += 1
    return streak


def _next_hour(window: str) -> str:
    return "%02d:00Z" % ((_hour_of(window) + 1) % 24)


def day_source_health(state: dict, day: str) -> dict:
    """Per feed: how many of the day's recorded runs it missed, and whether
    every miss was a one-hour blip rather than a hole in coverage.

    A hole is two adjacent recorded windows that both failed, or a feed that
    has already needed excusing on the two days before. An empty or unreadable
    record yields nothing, so the daily says nothing rather than inventing
    coverage.
    """
    try:
        if not isinstance(day, str) or not DAY_KEY.fullmatch(day):
            raise ValueError("invalid_source_health_day")
        windows = ((state.get("source_health") or {}).get("days") or {}).get(day)
        if not isinstance(windows, dict):
            return {}
        recorded = sorted(windows)
        runs = len(recorded)
        misses: dict = {}
        for window in recorded:
            failures = windows.get(window)
            if not isinstance(failures, dict):
                continue
            for feed, code in failures.items():
                misses.setdefault(feed, []).append((window, code))
        out = {}
        for feed, hits in misses.items():
            hours = [window for window, _ in hits]
            adjacent = any(_next_hour(hours[i]) == hours[i + 1]
                           and _next_hour(hours[i]) in windows
                           for i in range(len(hours) - 1))
            days = _consecutive_failed_days(state, day, feed)
            out[feed] = {
                "missed": len(hours),
                "runs": runs,
                "codes": sorted({code for _, code in hits}),
                "hole": bool(adjacent) or days + 1 >= HEALTH_EXCUSE_MAX_CONSECUTIVE_DAYS,
            }
        return out
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}


def source_failure_verdict(state: dict, day: str, window: str, feed_id: str,
                           failed_now: bool = False) -> str:
    """Decide whether one source's failure is an excused intermittent.

    "excused" means: the feed failed in the window immediately before this one,
    is not failing now, has not failed three windows in a row, and today is not
    the third day in a row it needs excusing. Everything else is "failed".

    It fails closed. A ledger that cannot be read, a malformed window, or a
    missing previous record is never an excuse.
    """
    if failed_now:
        return "failed"
    try:
        streak = _consecutive_failed_windows(state, day, window, feed_id)
        days = _consecutive_failed_days(state, day, feed_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        return "failed"
    if streak < 1:
        return "failed"
    if streak >= HEALTH_EXCUSE_MAX_CONSECUTIVE_HOURS:
        return "failed"
    if days + 1 >= HEALTH_EXCUSE_MAX_CONSECUTIVE_DAYS:
        return "failed"
    return "excused"


def empty_queue() -> dict:
    """The waiting set and the loss counter that survive between runs."""
    return {"waiting": {}, "lost": {"count": 0, "by_day": {}, "recent": []}}


def _validate_queue(queue: dict) -> dict:
    if not isinstance(queue, dict) or set(queue) != {"waiting", "lost"}:
        raise ValueError("invalid_private_queue_shape")
    waiting = queue["waiting"]
    if not isinstance(waiting, dict) or len(waiting) > QUEUE_MAX_WAITING:
        raise ValueError("invalid_private_queue_waiting")
    for key, item in waiting.items():
        if not HEX_ID.fullmatch(key) or not isinstance(item, dict):
            raise ValueError("invalid_private_queue_item")
        # A row written before the candidate was stored carries only the three
        # summary fields. It is still valid: it simply cannot be carried back.
        if set(item) not in ({"published_at", "source", "first_seen"},
                             {"published_at", "source", "first_seen", "item"}):
            raise ValueError("invalid_private_queue_item_shape")
        for key in ("published_at", "source", "first_seen"):
            if not isinstance(item[key], str) or not item[key]:
                raise ValueError("invalid_private_queue_item_value")
        if "item" not in item:
            continue
        # The whole candidate is kept so an item that scrolls off its feed can
        # still be delivered later, instead of being counted as lost.
        carried = item["item"]
        if not isinstance(carried, dict):
            raise ValueError("invalid_private_queue_carried_item")
        for key in ("id", "url", "headline", "source",
                    "published_at_cairo", "published_display_cairo"):
            if not isinstance(carried.get(key), str) or not carried[key]:
                raise ValueError("invalid_private_queue_carried_item")
        if not carried["url"].startswith("https://") or len(carried["url"]) > 2048:
            raise ValueError("invalid_private_queue_carried_url")
        if len(json.dumps(carried, ensure_ascii=False)) > 4000:
            raise ValueError("private_queue_carried_item_too_large")
    lost = queue["lost"]
    if not isinstance(lost, dict) or set(lost) != {"count", "by_day", "recent"}:
        raise ValueError("invalid_private_queue_loss_shape")
    if type(lost["count"]) is not int or lost["count"] < 0:
        raise ValueError("invalid_private_queue_loss_count")
    if not isinstance(lost["by_day"], dict):
        raise ValueError("invalid_private_queue_loss_days")
    for day, number in lost["by_day"].items():
        if not DAY_KEY.fullmatch(day) or type(number) is not int or number < 0:
            raise ValueError("invalid_private_queue_loss_day")
    if not isinstance(lost["recent"], list) or len(lost["recent"]) > QUEUE_MAX_RECENT_LOSSES:
        raise ValueError("invalid_private_queue_loss_recent")
    for row in lost["recent"]:
        if not isinstance(row, dict) or set(row) != {"id", "day", "reason",
                                                     "published_at", "source"}:
            raise ValueError("invalid_private_queue_loss_row")
        if not HEX_ID.fullmatch(str(row["id"])) or row["reason"] not in LOST_REASONS:
            raise ValueError("invalid_private_queue_loss_row_value")
        if not DAY_KEY.fullmatch(str(row["day"])):
            raise ValueError("invalid_private_queue_loss_row_day")
    return queue


def validate_ledger(state: dict) -> dict:
    if not isinstance(state, dict):
        raise ValueError("invalid_private_ledger_shape")
    version = state.get("schema_version")
    expected = {"schema_version", "entries", "approved_recipient_sha256"}
    if version in (QUEUE_SCHEMA_VERSION, HEALTH_SCHEMA_VERSION):
        expected = expected | {"queue"}
    if version == HEALTH_SCHEMA_VERSION:
        expected = expected | {"source_health"}
    if set(state) != expected:
        raise ValueError("invalid_private_ledger_shape")
    if (version not in (2, QUEUE_SCHEMA_VERSION, HEALTH_SCHEMA_VERSION)
            or not isinstance(state["entries"], dict)
            or not isinstance(state["approved_recipient_sha256"], str)
            or not RECIPIENT_DIGEST.fullmatch(state["approved_recipient_sha256"])):
        raise ValueError("invalid_private_ledger_version")
    if len(state["entries"]) > MAX_LEDGER_ITEMS:
        raise ValueError("private_ledger_capacity_exceeded")
    for key, item in state["entries"].items():
        if not HEX_ID.fullmatch(key) or not isinstance(item, dict):
            raise ValueError("invalid_delivery_entry")
        if item.get("status") not in ("reserved", "smtp_accepted", "hold"):
            raise ValueError("invalid_delivery_status")
        if not isinstance(item.get("reserved_at"), str):
            raise ValueError("invalid_reservation_time")
        if item["status"] == "smtp_accepted":
            if not isinstance(item.get("accepted_at"), str) or not isinstance(item.get("message_id"), str):
                raise ValueError("invalid_smtp_receipt")
    if version in (QUEUE_SCHEMA_VERSION, HEALTH_SCHEMA_VERSION):
        _validate_queue(state["queue"])
    if version == HEALTH_SCHEMA_VERSION:
        _validate_source_health(state["source_health"])
    return state


def upgraded_ledger(state: dict) -> dict:
    """Return a current-schema copy, adding whatever the version lacks."""
    validate_ledger(state)
    if state["schema_version"] == HEALTH_SCHEMA_VERSION:
        return state
    upgraded = json.loads(json.dumps(state))
    if state["schema_version"] == 2:
        upgraded["queue"] = empty_queue()
    upgraded["schema_version"] = HEALTH_SCHEMA_VERSION
    upgraded["source_health"] = empty_source_health()
    validate_ledger(upgraded)
    return upgraded


def reserve_entry(state: dict, key: str, clock: str) -> tuple[dict, str]:
    """Never automatically retry an existing reservation or accepted email."""
    state = upgraded_ledger(state)
    if not isinstance(key, str) or not HEX_ID.fullmatch(key):
        raise ValueError("invalid_article_id")
    if key in state["entries"]:
        return state, "already_accepted" if state["entries"][key]["status"] == "smtp_accepted" else "manual_review_hold"
    if len(state["entries"]) >= MAX_LEDGER_ITEMS:
        raise ValueError("private_ledger_capacity_exceeded")
    new = json.loads(json.dumps(state))
    new["entries"][key] = {"status": "reserved", "reserved_at": clock}
    return new, "reserved"


def complete_entry(state: dict, key: str, clock: str, message_id: str) -> dict:
    state = upgraded_ledger(state)
    entry = state["entries"].get(key)
    if not entry or entry["status"] != "reserved":
        raise ValueError("missing_or_final_reservation")
    if not (message_id.startswith("<rasd-") and message_id.endswith(">")):
        raise ValueError("invalid_message_id")
    result = json.loads(json.dumps(state))
    result["entries"][key] = {**entry, "status": "smtp_accepted",
                               "accepted_at": clock, "message_id": message_id}
    return result


class NoGitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise RuntimeError("private_ledger_redirect_forbidden")


class PrivateGitHubLedger:
    """GitHub Contents API, separate PRIVATE repository, compare-and-swap SHA."""
    def __init__(self, token: str):
        if not token or len(token) < 16:
            raise ValueError("missing_private_ledger_credential")
        self._token = token
        self._url = ("https://api.github.com/repos/" + PRIVATE_REPO +
                     "/contents/" + PRIVATE_FILE)

    def _request(self, method: str, payload: dict | None = None) -> dict:
        data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        url = self._url + ("?ref=" + PRIVATE_BRANCH if method == "GET" else "")
        request = Request(url, method=method, data=data, headers={
            "Authorization": "Bearer " + self._token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RASD-Gate11-private-ledger",
            "Content-Type": "application/json",
        })
        if method == "GET":
            request.add_header("Cache-Control", "no-cache")
        # Never log requests, exception bodies, token, or private response data.
        try:
            opener = build_opener(NoGitHubRedirect(), HTTPSHandler(context=ssl.create_default_context()))
            with opener.open(request, timeout=20) as response:
                return json.loads(response.read(3_000_000).decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError):
            raise RuntimeError("private_ledger_request_failed") from None

    def read(self) -> tuple[dict, str]:
        item = self._request("GET")
        if item.get("encoding") != "base64" or not item.get("sha"):
            raise RuntimeError("private_ledger_read_invalid")
        try:
            state = json.loads(base64.b64decode(item["content"], validate=False))
            return validate_ledger(state), item["sha"]
        except (ValueError, TypeError, KeyError):
            raise RuntimeError("private_ledger_payload_invalid") from None

    def write(self, state: dict, sha: str) -> None:
        validate_ledger(state)
        content = base64.b64encode((json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode()).decode()
        response = self._request("PUT", {"message": "gate11: update private mail acceptance ledger",
                                         "branch": PRIVATE_BRANCH, "sha": sha, "content": content})
        # A successful HTTP return alone is not evidence that the intended
        # reservation/receipt is now durable. Read it back BEFORE Gmail SMTP.
        if (not isinstance(response, dict)
                or not isinstance(response.get("commit"), dict)
                or not isinstance(response["commit"].get("sha"), str)
                or not response["commit"]["sha"]):
            raise RuntimeError("private_ledger_commit_receipt_invalid")
        # A GET against a branch can briefly return its previous blob after
        # an acknowledged PUT. Retry only that stale observation, never PUT
        # or SMTP. A different, unexpected blob is a conflict, not a reason
        # to accept a subset of the intended state.
        for delay in (0.0, *LEDGER_READBACK_DELAYS):
            if delay:
                time.sleep(delay)
            actual, actual_sha = self.read()
            if actual == state and actual_sha and actual_sha != sha:
                return
            if not actual_sha or actual_sha != sha:
                break
        raise RuntimeError("private_ledger_commit_not_visible")

    def reserve(self, article_key: str, sender: str) -> str:
        state, sha = self.read()
        recipient = hashlib.sha256(sender.strip().casefold().encode("utf-8")).hexdigest()
        if not hmac.compare_digest(recipient, state["approved_recipient_sha256"]):
            raise ValueError("recipient_not_approved_by_private_ledger")
        updated, action = reserve_entry(state, article_key, now_iso())
        if action == "reserved":
            # Commit must complete BEFORE SMTP transmission.
            self.write(updated, sha)
        return action

    def mark_smtp_accepted(self, article_key: str, message_id: str) -> None:
        """Persist one accepted SMTP receipt; never retry the write or SMTP."""
        state, sha = self.read()
        final = complete_entry(state, article_key, now_iso(), message_id)
        try:
            self.write(final, sha)
        except RuntimeError as original_error:
            # The write may have committed despite a failed API response or
            # stale readback. Only the exact durable receipt resolves it.
            try:
                current, current_sha = self.read()
            except (RuntimeError, ValueError):
                raise original_error from None
            if (not current_sha or current_sha == sha or
                    current["entries"].get(article_key) != final["entries"][article_key]):
                raise original_error from None

    def record_queue(self, waiting: dict, lost_events: list, day: str) -> dict:
        """Persist the waiting set and the loss counter in the private ledger.

        The queue shares the ledger file so one CAS write keeps delivery state
        and queue state consistent. A schema-2 ledger is upgraded in place.
        """
        if not isinstance(waiting, dict) or not isinstance(lost_events, list):
            raise ValueError("invalid_queue_payload")
        if not DAY_KEY.fullmatch(str(day)):
            raise ValueError("invalid_queue_day")
        state, sha = self.read()
        upgraded = upgraded_ledger(state)
        queue = json.loads(json.dumps(upgraded["queue"]))
        queue["waiting"] = waiting
        for row in lost_events:
            queue["lost"]["count"] += 1
            queue["lost"]["by_day"][day] = queue["lost"]["by_day"].get(day, 0) + 1
            queue["lost"]["recent"] = (queue["lost"]["recent"] + [row])[
                -QUEUE_MAX_RECENT_LOSSES:]
        upgraded["queue"] = queue
        _validate_queue(queue)
        self.write(upgraded, sha)
        return queue

    def mark_smtp_accepted_many(self, article_keys: list[str],
                                message_id: str) -> None:
        """Atomically accept one Word email containing several news articles.

        Validate ALL article reservations before the single private CAS PUT.
        If CAS/readback fails after SMTP, preserve all reservations for
        owner reconciliation; NEVER automatically send a second copy.
        """
        if (not isinstance(article_keys, list) or not 1 <= len(article_keys) <= 15
                or len(set(article_keys)) != len(article_keys)):
            raise ValueError("invalid_newsroom_email_article_batch")
        state, sha = self.read()
        for key in article_keys:
            if not isinstance(key, str) or not HEX_ID.fullmatch(key):
                raise ValueError("invalid_article_id")
            if (key not in state["entries"] or
                    state["entries"][key].get("status") != "reserved" or
                    state["entries"][key].get("kind") != "interval_item"):
                raise RuntimeError("batch_reservation_not_eligible")
        accepted_at = now_iso()
        final = state
        for key in article_keys:
            final = complete_entry(final, key, accepted_at, message_id)
        try:
            self.write(final, sha)
        except RuntimeError:
            # An accepted SMTP message is never resent. If GitHub returned an
            # ambiguous write/readback failure AFTER persisting the receipt,
            # verify the EXACT per-article acceptance and Message-ID in the
            # durable private ledger. A missing or conflicting result remains
            # a manual HOLD; this code does not retry the POST/PUT or SMTP.
            try:
                current, _ = self.read()
            except (RuntimeError, ValueError):
                raise RuntimeError(
                    "smtp_receipt_persistence_uncertain_manual_reconcile") from None
            if any(
                    current["entries"].get(key, {}).get("status") != "smtp_accepted" or
                    current["entries"][key].get("message_id") != message_id or
                    current["entries"][key].get("accepted_at") != accepted_at
                    for key in article_keys):
                raise RuntimeError(
                    "smtp_receipt_persistence_uncertain_manual_reconcile") from None


def build_email(article: dict, screenshot: bytes, sender: str) -> EmailMessage:
    """Only one sender/recipient; identity is from protected Actions secrets."""
    if not sender or not re.fullmatch(r"[^@\s]+@gmail\.com", sender, re.I):
        raise ValueError("sender_must_be_a_gmail_address")
    if article.get("selection") != "live_feed_discovery" or not article.get("published"):
        raise ValueError("historical_or_undated_article_forbidden")
    url = article.get("url", "")
    key = article.get("id", "")
    headline = article.get("headline", "")
    publisher = article.get("publisher", "")
    if key != article_id(url) or not HEX_ID.fullmatch(key):
        raise ValueError("article_fingerprint_mismatch")
    if publisher not in APPROVED_PUBLISHERS or not allowed_url(url, publisher):
        raise ValueError("untrusted_publisher_for_delivery")
    if not isinstance(headline, str) or not headline.strip() or "\r" in headline or "\n" in headline:
        raise ValueError("invalid_headline")
    if not (screenshot.startswith(b"\xff\xd8") and 8000 <= len(screenshot) <= 3_000_000):
        raise ValueError("missing_or_oversized_verified_jpeg")
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = sender
    msg["Subject"] = "رصد | " + headline.strip()[:160]
    # Stable identity helps audit; it alone does not provide transactional delivery.
    msgid = "<rasd-" + key + "@gmail.com>"
    msg["Message-ID"] = msgid
    msg["X-RASD-Article-ID"] = key
    msg.set_content("خبر جديد من مصدره الأصلي\n\n" + headline.strip() +
                    "\n\nرابط الناشر: " + url +
                    "\n\nالصورة مرفقة من صفحة الناشر الأصلية.\n")
    msg.add_attachment(screenshot, maintype="image", subtype="jpeg",
                       filename="publisher-original.jpg")
    return msg


def gmail_submit(msg: EmailMessage, sender: str, app_password: str,
                 *, smtp_factory=smtplib.SMTP_SSL) -> str:
    """Return SMTP acceptance (NOT inbox delivery). Never silently retry."""
    if not app_password:
        raise ValueError("missing_gmail_credential")
    if msg["From"] != sender or msg["To"] != sender:
        raise ValueError("recipient_not_the_approved_sender")
    if msg.get_all("Cc") or msg.get_all("Bcc"):
        raise ValueError("extra_recipients_forbidden")
    # SMTP errors are not logged, since servers can include addresses in text.
    try:
        with smtp_factory("smtp.gmail.com", 465, timeout=25,
                          context=ssl.create_default_context()) as smtp:
            smtp.login(sender, app_password)
            refused = smtp.send_message(msg, from_addr=sender, to_addrs=[sender])
            if refused:
                raise RuntimeError("smtp_recipient_refused")
    except Exception:
        raise RuntimeError("gmail_smtp_status_uncertain_check_sent_folder") from None
    return str(msg["Message-ID"])


def deliver_reserved(article: dict, image_file: Path, *,
                     sender: str, approved_recipient: str,
                     app_password: str, ledger: PrivateGitHubLedger,
                     smtp_factory=smtplib.SMTP_SSL) -> str:
    """At-most-one automatic SMTP attempt per article in private ledger.

    If SMTP or receipt persistence fails, reservation remains and future runs
    HOLD (requires human reconciliation with Gmail Sent), not resend.
    """
    if sender != approved_recipient or not sender:
        raise ValueError("approved_recipient_mismatch")
    if not image_file.is_file():
        raise ValueError("verified_image_not_available")
    message = build_email(article, image_file.read_bytes(), sender)
    action = ledger.reserve(article["id"], sender)
    if action != "reserved":
        return action
    receipt = gmail_submit(message, sender, app_password, smtp_factory=smtp_factory)
    ledger.mark_smtp_accepted(article["id"], receipt)
    return "smtp_accepted"
