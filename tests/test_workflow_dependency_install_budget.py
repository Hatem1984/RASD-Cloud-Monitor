"""The hourly job must not lose an hour to a stalled dependency install.

Run 52035066926 (2026-12-27 01:00Z) was cancelled at the 24-minute job wall:
the install step took 21.9 minutes against 0.4-0.5 minutes on every other run
that week, so the interval got 2.3 minutes and was killed mid-run. The cause
was unbounded network work with no cache, no per-request timeout and no retry.
These are pure offline contract checks over the workflow file.
"""
from __future__ import annotations

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/rasd-cloudflare-dispatch.yml"
JOBS = ("protected-cloudflare-interval", "protected-cloudflare-cairo-daily")


def load() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


class DependencyInstallBudgetTests(unittest.TestCase):
    def steps(self, job: str) -> list[dict]:
        return load()["jobs"][job]["steps"]

    def install_steps(self, job: str) -> list[dict]:
        return [s for s in self.steps(job) if str(s.get("name", "")).startswith("Install ")]

    def test_install_is_bounded_and_retried_once(self):
        for job in JOBS:
            with self.subTest(job=job):
                install = self.install_steps(job)
                self.assertEqual(len(install), 1, "exactly one primary install step")
                primary = install[0]
                self.assertTrue(primary.get("id"), "primary install needs an id")
                self.assertLessEqual(primary["timeout-minutes"], 6)
                self.assertTrue(primary.get("continue-on-error"))

                retries = [s for s in self.steps(job)
                           if s.get("id") == f"{primary['id']}_retry"]
                self.assertEqual(len(retries), 1)
                retry = retries[0]
                self.assertLessEqual(retry["timeout-minutes"], 6)
                self.assertEqual(retry["if"], f"steps.{primary['id']}.outcome == 'failure'")

                # two bounded attempts must leave room for the run step inside
                # the job's 24-minute wall
                run_step = [s for s in self.steps(job)
                            if str(s.get("name", "")).startswith(("Run ", "Consolidate "))]
                self.assertEqual(len(run_step), 1)
                budget = (primary["timeout-minutes"] + retry["timeout-minutes"]
                          + run_step[0]["timeout-minutes"] + 2)  # +2 for setup/teardown
                self.assertLessEqual(budget, load()["jobs"][job]["timeout-minutes"])

    def test_dependency_cache_covers_pip_and_playwright_browsers(self):
        for job in JOBS:
            with self.subTest(job=job):
                caches = [s for s in self.steps(job) if s.get("uses") == "actions/cache@v4"]
                self.assertEqual(len(caches), 1)
                paths = str(caches[0]["with"]["path"])
                self.assertIn("~/.cache/pip", paths)
                self.assertIn("~/.cache/ms-playwright", paths)
                self.assertIn("requirements-test.txt", caches[0]["with"]["key"])
                # the cache must be restored before the install reads it
                names = [str(s.get("name", "")) for s in self.steps(job)]
                self.assertLess(names.index("Restore publisher dependency cache"),
                                names.index(self.install_steps(job)[0]["name"]))

    def test_network_calls_fail_fast_instead_of_hanging(self):
        for job in JOBS:
            with self.subTest(job=job):
                body = "\n".join(s["run"] for s in self.steps(job)
                                 if "run" in s and str(s.get("name", "")).startswith(
                                     ("Install ", "Retry ")))
                self.assertIn("--timeout 20", body)
                self.assertIn("--retries 3", body)
                self.assertIn("Acquire::http::Timeout=20", body)
                self.assertIn("Acquire::Retries=3", body)
                # every apt/pip call must carry the bounded options
                for line in body.splitlines():
                    if "apt-get" in line and "install" in line:
                        self.assertIn("Acquire::Retries=3", line)
                    if "pip install" in line:
                        self.assertIn("--timeout 20", line)

    def test_each_substep_prints_its_own_duration(self):
        for job in JOBS:
            with self.subTest(job=job):
                body = self.install_steps(job)[0]["run"]
                self.assertIn("RASD_INSTALL_STEP", body)
                for label in ("pip", "chromium", "apt_update", "apt_install"):
                    self.assertIn(f"timed {label} ", body)

    def test_both_attempts_failing_names_itself(self):
        for job in JOBS:
            with self.subTest(job=job):
                asserts = [s for s in self.steps(job)
                           if s.get("name") == "Assert publisher dependencies"]
                self.assertEqual(len(asserts), 1)
                step = asserts[0]
                self.assertEqual(step["if"], "steps.deps.outcome == 'failure'")
                self.assertIn("RASD_INSTALL_FAILED phase=dependencies attempts=2", step["run"])
                self.assertIn("GITHUB_STEP_SUMMARY", step["run"])
                self.assertIn("exit 1", step["run"])


if __name__ == "__main__":
    unittest.main()
