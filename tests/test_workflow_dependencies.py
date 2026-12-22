"""Prevent GitHub Actions dependency drift from disabling secure preflight.

Pure offline repository contract checks, no GitHub account access or secrets.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ("gate11-ci.yml",)
TEST_REQUIREMENTS = "python -m pip install -r requirements-test.txt"


class WorkflowDependenciesContractTests(unittest.TestCase):
    def test_single_manifest_contains_current_offline_and_owner_crypto_libraries(self):
        entries = (ROOT / "requirements-test.txt").read_text(encoding="utf-8").splitlines()
        packages = set()
        for line in entries:
            line = line.strip()
            if line and not line.startswith("#"):
                packages.add(re.split(r"[<>=!~]", line, maxsplit=1)[0].casefold())
        self.assertEqual(packages, {"pillow", "python-docx", "cryptography", "tzdata", "pytest", "requests"})
        # Cairo ZoneInfo needs IANA timezone data on Windows, not on CI Linux.
        self.assertEqual(
            len([line for line in entries if line.strip().startswith("tzdata")
                 and 'sys_platform == "win32"' in line]), 1)

    def test_every_workflow_uses_the_same_test_dependencies(self):
        for name in WORKFLOWS:
            with self.subTest(workflow=name):
                source = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
                self.assertIn(TEST_REQUIREMENTS, source)
                self.assertNotIn("python -m pip install \"Pillow", source)


    def test_main_branch_ci_is_non_privileged_and_without_scheduled_mail(self):
        source = (ROOT / ".github/workflows/gate11-ci.yml").read_text(encoding="utf-8")
        self.assertIn("contents: read", source)
        self.assertNotRegex(source, r"(?m)^\s*schedule\s*:")
        self.assertNotIn("RASD_GMAIL_APP_PASSWORD:", source)
        self.assertNotIn("RASD_PRIVATE_LEDGER_TOKEN:", source)


if __name__ == "__main__":
    unittest.main()
