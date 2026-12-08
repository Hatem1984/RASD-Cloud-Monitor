"""Dead-man's switch for the external RASD relay. Read-only, no send.

The 30-minute reports are dispatched by the Cloudflare worker in
cloudflare-rasd-clock into rasd-cloudflare-dispatch.yml. GitHub's own
native schedules do not fire reliably on this repository (23 runs in 7.6
days against a 4-per-hour cron), so the worker is the only working
scheduler: if its token expires, its secret breaks or the cron is
disabled, the cadence stops and nothing says so.

This job reads the public run history and fails when the newest
successful dispatch is older than the threshold. It also makes a
forgotten RASD_AUTOMATION_PAUSED=true visible once a day instead of
silently skipping every dispatch while the worker still gets HTTP 204.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

RELAY_WORKFLOW = "rasd-cloudflare-dispatch.yml"
DEFAULT_MAX_AGE_MINUTES = 180
PAUSE_ALARM_HOUR_UTC = 9
API = "https://api.github.com"


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def evaluate(runs, *, now, paused=False,
             max_age_minutes=DEFAULT_MAX_AGE_MINUTES):
    """Bounded decision from the relay run history. Never raises on bad rows."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("watchdog_clock_required")
    if type(max_age_minutes) is not int or not 15 <= max_age_minutes <= 1440:
        raise ValueError("watchdog_threshold_invalid")
    now = now.astimezone(timezone.utc)
    successes = []
    for run in runs if isinstance(runs, list) else []:
        if not isinstance(run, dict) or run.get("conclusion") != "success":
            continue
        stamp = _stamp(run.get("created_at"))
        if stamp is not None:
            successes.append(stamp)
    latest = max(successes) if successes else None
    age = None if latest is None else round((now - latest).total_seconds() / 60, 1)
    base = {
        "relay_workflow": RELAY_WORKFLOW,
        "paused": bool(paused),
        "successful_relay_runs": len(successes),
        "latest_success_utc": None if latest is None else latest.isoformat(),
        "relay_age_minutes": age,
        "max_age_minutes": max_age_minutes,
    }
    if paused:
        alarm = now.hour == PAUSE_ALARM_HOUR_UTC
        return {**base,
                "status": "PAUSED_ALARM" if alarm else "PAUSED_NOTICE",
                "exit_code": 1 if alarm else 0,
                "detail": ("RASD_AUTOMATION_PAUSED=true: every relay dispatch is "
                           "being skipped and no report is being sent")}
    if latest is None:
        return {**base, "status": "NO_SUCCESSFUL_RELAY_RUN", "exit_code": 1,
                "detail": "no successful relay dispatch found in the run history"}
    if age is not None and age > max_age_minutes:
        return {**base, "status": "RELAY_STALE", "exit_code": 1,
                "detail": ("the external relay has not dispatched successfully "
                           "within the allowed age")}
    return {**base, "status": "RELAY_HEALTHY", "exit_code": 0, "detail": "ok"}


def _get(url, token):
    request = Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "RASD-Relay-Watchdog/1.0",
    })
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read(2_000_000).decode("utf-8"))


def _paused(repository, token):
    url = (API + "/repos/" + repository + "/actions/variables/RASD_AUTOMATION_PAUSED")
    try:
        value = _get(url, token).get("value")
    except HTTPError as error:
        if error.code == 404:
            return False
        raise
    return isinstance(value, str) and value.strip().lower() == "true"


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or "/" not in repository:
        print(json.dumps({"status": "WATCHDOG_NOT_CONFIGURED", "exit_code": 1}))
        return 1
    try:
        threshold = int(os.environ.get("RASD_WATCHDOG_MAX_AGE_MINUTES",
                                       DEFAULT_MAX_AGE_MINUTES))
    except ValueError:
        threshold = DEFAULT_MAX_AGE_MINUTES
    try:
        runs = _get(API + "/repos/" + repository + "/actions/workflows/" +
                    RELAY_WORKFLOW + "/runs?per_page=30", token).get("workflow_runs", [])
        paused = _paused(repository, token)
    except (HTTPError, URLError, TimeoutError, ValueError):
        print(json.dumps({"status": "WATCHDOG_CHECK_FAILED", "exit_code": 1}))
        return 1
    decision = evaluate(runs, now=datetime.now(timezone.utc), paused=paused,
                        max_age_minutes=threshold)
    print(json.dumps(decision, sort_keys=True))
    if decision["status"] == "PAUSED_NOTICE":
        print("::warning::RASD_AUTOMATION_PAUSED=true — every relay dispatch is "
              "being skipped; one failure per day is raised at "
              + str(PAUSE_ALARM_HOUR_UTC) + ":00 UTC")
    if decision["exit_code"]:
        print("::error::" + decision["status"])
    return decision["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
