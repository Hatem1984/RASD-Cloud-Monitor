"""Retire expired Oct22 schedules; preserve the owner's active newsroom."""
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

class ExpiredOneOffScheduleCleanup(unittest.TestCase):


    def test_active_protected_newsroom_cron_remains_owner_approved(self):
        newsroom=(ROOT/".github/workflows/rasd-scheduled.yml").read_text("utf-8")
        # 2026-12-09: GitHub cron disabled here; the Cloudflare cron worker
        # owns both cadences and dispatches rasd-cloudflare-dispatch.yml.
        self.assertNotIn("    - cron:",newsroom)
        dispatch=(ROOT/".github/workflows/rasd-cloudflare-dispatch.yml").read_text("utf-8")
        self.assertIn("RASD_JOB_CRON: '0 * * * *'",dispatch)
        self.assertIn("RASD_AUTOMATION_ENABLED: 'true'",newsroom)
        self.assertIn("environment: rasd-production",newsroom)
        self.assertIn("vars.RASD_AUTOMATION_PAUSED != 'true'",newsroom)
        self.assertNotIn("railway",newsroom.lower())

    def test_readme_distinguishes_official_inbox_from_future_newsroom_schedule(self):
        text=(ROOT/"README.md").read_text("utf-8").splitlines()[2]
        self.assertIn("أول تشغيل Cron تلقائي لم يثبت",text)
        self.assertIn("Inbox",text)
        self.assertIn("100%",text)

if __name__=="__main__":
    unittest.main()
