"""Relay watchdog: bounded, read-only, and never a delivery path.

The watchdog exists because the 30-minute cadence depends on the external
Cloudflare worker alone. These tests lock the decision logic (fresh, stale,
missing, paused) and the read-only contract of the workflow.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from relay_watchdog import evaluate

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def run(minutes_ago, conclusion="success"):
    return {"created_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            "conclusion": conclusion}


class RelayWatchdogTests(unittest.TestCase):
    def test_recent_success_is_healthy_and_silent(self):
        out = evaluate([run(20)], now=NOW)
        self.assertEqual(out["status"], "RELAY_HEALTHY")
        self.assertEqual(out["exit_code"], 0)

    def test_stale_relay_fails_loudly(self):
        out = evaluate([run(400)], now=NOW)
        self.assertEqual(out["status"], "RELAY_STALE")
        self.assertEqual(out["exit_code"], 1)

    def test_failed_runs_never_count_as_a_heartbeat(self):
        out = evaluate([run(5, "failure"), run(400)], now=NOW)
        self.assertEqual(out["status"], "RELAY_STALE")
        self.assertEqual(out["successful_relay_runs"], 1)

    def test_empty_history_is_not_healthy(self):
        out = evaluate([], now=NOW)
        self.assertEqual(out["status"], "NO_SUCCESSFUL_RELAY_RUN")
        self.assertEqual(out["exit_code"], 1)

    def test_malformed_rows_are_ignored_not_trusted(self):
        out = evaluate([{"created_at": "not-a-date", "conclusion": "success"},
                        {"conclusion": "success"}, "junk", run(10)], now=NOW)
        self.assertEqual(out["status"], "RELAY_HEALTHY")
        self.assertEqual(out["successful_relay_runs"], 1)

    def test_paused_is_loud_once_a_day_and_quiet_otherwise(self):
        early = evaluate([run(10)], now=NOW.replace(hour=9), paused=True)
        self.assertEqual(early["status"], "PAUSED_ALARM")
        self.assertEqual(early["exit_code"], 1)
        later = evaluate([run(10)], now=NOW.replace(hour=15), paused=True)
        self.assertEqual(later["status"], "PAUSED_NOTICE")
        self.assertEqual(later["exit_code"], 0)

    def test_threshold_is_bounded(self):
        for bad in (0, 5, 5000, "180", True):
            with self.subTest(threshold=bad), self.assertRaises(ValueError):
                evaluate([run(1)], now=NOW, max_age_minutes=bad)

    def test_workflow_is_read_only_and_needs_no_private_secret(self):
        text = (ROOT / ".github/workflows/rasd-relay-watchdog.yml").read_text(
            encoding="utf-8")
        self.assertIn("relay_watchdog.py", text)
        self.assertIn("actions: read", text)
        self.assertIn("23 */3 * * *", text)
        self.assertIn("secrets.GITHUB_TOKEN", text)
        for forbidden in ("RASD_GMAIL", "PRIVATE_LEDGER", "RASD_REPORT_TO",
                          "send_message(", "smtplib", "contents: write",
                          "environment: rasd-production"):
            self.assertNotIn(forbidden, text)

    def test_watchdog_script_has_no_delivery_or_credential_access(self):
        source = (ROOT / "relay_watchdog.py").read_text(encoding="utf-8")
        for forbidden in ("smtplib", "RASD_GMAIL_APP_PASSWORD",
                          "PrivateGitHubLedger", "send_message("):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
