"""The hourly job must not lose an hour to a stalled dependency install.

Run 52035066926 (2026-12-27 01:00Z) was cancelled at the 24-minute job wall:
the install step took 21.9 minutes against 0.4-0.5 minutes on every other run
that week, so the interval step got 2.3 minutes and was killed mid-run. The
cause was unbounded network work with no cache, no per-request timeout and no
retry. These are pure offline text checks over the workflow file: no YAML
library, because requirements-test.txt does not ship one.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/rasd-cloudflare-dispatch.yml"
JOBS = ("protected-cloudflare-interval", "protected-cloudflare-cairo-daily")
STEP_SPLIT = re.compile(r"(?m)^      - ")


def job_block(source: str, job: str) -> str:
    start = source.index(f"\n  {job}:\n")
    rest = source[start + 1:]
    nxt = re.search(r"(?m)^  [a-z][a-z0-9-]+:\n", rest[1:])
    return rest if not nxt else rest[: nxt.start() + 1]


def steps(source: str, job: str) -> list[str]:
    """Each step as text whose first line carries `name:`/`uses:` at 8 spaces."""
    block = job_block(source, job)
    return ["        " + p for p in STEP_SPLIT.split(block)[1:]]


def named(step_list: list[str], prefix: str) -> list[str]:
    return [s for s in step_list if re.search(rf"(?m)^        name: {re.escape(prefix)}", s)]


def field(step: str, key: str) -> str | None:
    m = re.search(rf"(?m)^        {re.escape(key)}: (.+)$", step)
    return m.group(1).strip() if m else None


class DependencyInstallBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = WORKFLOW.read_text(encoding="utf-8")

    def test_install_is_bounded_and_retried_once(self):
        for job in JOBS:
            with self.subTest(job=job):
                job_steps = steps(self.source, job)
                install = named(job_steps, "Install ")
                self.assertEqual(len(install), 1, "exactly one primary install step")
                primary = install[0]
                step_id = field(primary, "id")
                self.assertTrue(step_id, "primary install needs an id")
                self.assertLessEqual(int(field(primary, "timeout-minutes")), 6)
                self.assertEqual(field(primary, "continue-on-error"), "true")

                retry = [s for s in job_steps if field(s, "id") == f"{step_id}_retry"]
                self.assertEqual(len(retry), 1)
                retry = retry[0]
                self.assertLessEqual(int(field(retry, "timeout-minutes")), 6)
                self.assertEqual(field(retry, "if"), f"steps.{step_id}.outcome == 'failure'")

                # two bounded attempts must leave room for the run step inside
                # the job's 24-minute wall
                run = [s for s in job_steps
                       if (field(s, "name") or "").startswith(("Run ", "Consolidate "))]
                self.assertEqual(len(run), 1)
                run_minutes = int(field(run[0], "timeout-minutes"))
                job_minutes = int(re.search(
                    rf"(?m)^  {job}:\n(?:.*\n)*?    timeout-minutes: (\d+)", self.source).group(1))
                budget = (int(field(primary, "timeout-minutes"))
                          + int(field(retry, "timeout-minutes"))
                          + run_minutes + 2)  # +2 for checkout/setup and teardown
                self.assertLessEqual(budget, job_minutes)

    def test_dependency_cache_covers_pip_and_playwright_browsers(self):
        for job in JOBS:
            with self.subTest(job=job):
                job_steps = steps(self.source, job)
                cache = [s for s in job_steps
                         if field(s, "uses") == "actions/cache@v4" and "~/.cache/pip" in s]
                self.assertEqual(len(cache), 1)
                self.assertIn("~/.cache/ms-playwright", cache[0])
                self.assertIn("requirements-test.txt", cache[0])
                names = [field(s, "name") or field(s, "uses") for s in job_steps]
                self.assertLess(names.index("Restore publisher dependency cache"),
                                names.index(field(named(job_steps, "Install ")[0], "name")))

    def test_network_calls_fail_fast_instead_of_hanging(self):
        for job in JOBS:
            with self.subTest(job=job):
                job_steps = steps(self.source, job)
                bodies = [s for s in job_steps
                          if (field(s, "name") or "").startswith(("Install ", "Retry "))]
                self.assertEqual(len(bodies), 2, "primary install and its retry")
                body = "\n".join(bodies)
                self.assertIn("--timeout 20", body)
                self.assertIn("--retries 3", body)
                self.assertIn("Acquire::http::Timeout=20", body)
                self.assertIn("Acquire::Retries=3", body)
                for line in body.splitlines():
                    if "apt-get" in line and " install " in line:
                        self.assertIn("Acquire::Retries=3", line)
                    if "pip install" in line:
                        self.assertIn("--timeout 20", line)

    def test_each_substep_prints_its_own_duration(self):
        for job in JOBS:
            with self.subTest(job=job):
                body = named(steps(self.source, job), "Install ")[0]
                self.assertIn("RASD_INSTALL_STEP", body)
                for label in ("pip", "chromium", "apt_update", "apt_install"):
                    self.assertIn(f"timed {label} ", body)

    def test_both_attempts_failing_names_itself(self):
        for job in JOBS:
            with self.subTest(job=job):
                asserts = named(steps(self.source, job), "Assert publisher dependencies")
                self.assertEqual(len(asserts), 1)
                step = asserts[0]
                self.assertEqual(field(step, "if"), "steps.deps.outcome == 'failure'")
                self.assertIn("RASD_INSTALL_FAILED phase=dependencies attempts=2", step)
                self.assertIn("GITHUB_STEP_SUMMARY", step)
                self.assertIn("exit 1", step)

    def test_a_stale_apt_lock_is_cleared_before_installing(self):
        """A killed attempt leaves a root apt-get holding the dpkg lock.

        Run 52271378866 lost the 12:00 Cairo hour this way: the first attempt
        timed out with its apt-get still running, the retry waited out the lock
        timeout and failed, and the interval never ran. Each attempt must clear
        a leftover lock before it installs.
        """
        for job in JOBS:
            with self.subTest(job=job):
                bodies = [s for s in steps(self.source, job)
                          if (field(s, "name") or "").startswith(("Install ", "Retry "))]
                self.assertEqual(len(bodies), 2)
                for body in bodies:
                    lines = body.splitlines()
                    install_at = next(i for i, line in enumerate(lines)
                                      if "apt-get" in line and " install " in line)
                    cleanup = "\n".join(lines[:install_at])
                    self.assertIn("killall -9 apt-get", cleanup)
                    self.assertIn("/var/lib/dpkg/lock-frontend", cleanup)
                    self.assertIn("dpkg --configure -a", cleanup)

    def test_the_dpkg_lock_wait_is_short(self):
        for job in JOBS:
            with self.subTest(job=job):
                bodies = "\n".join(s for s in steps(self.source, job)
                                   if (field(s, "name") or "").startswith(("Install ", "Retry ")))
                for value in re.findall(r"DPkg::Lock::Timeout=(\d+)", bodies):
                    self.assertLessEqual(int(value), 60,
                                         "a stuck lock must fail fast, not eat the step")

    def test_the_apt_packages_are_cached_and_seeded_before_install(self):
        """libreoffice is ~300 MB every hour on a fresh runner.

        The cache must feed the apt archive before the install, and a miss must
        stay harmless: the install keeps the ordinary download path.
        """
        for job in JOBS:
            with self.subTest(job=job):
                job_steps = steps(self.source, job)
                caches = [s for s in job_steps if field(s, "uses") == "actions/cache@v4"]
                self.assertEqual(len(caches), 2, "deps cache and apt cache are separate")
                apt_cache = [c for c in caches if "~/.rasd-apt-debs" in c]
                self.assertEqual(len(apt_cache), 1)
                # a fixed key would hit forever and never save the debs
                self.assertIn("github.run_id", apt_cache[0])
                self.assertIn("restore-keys", apt_cache[0])
                deps_cache = [c for c in caches if "~/.cache/pip" in c]
                self.assertEqual(len(deps_cache), 1)
                self.assertNotIn("~/.rasd-apt-debs", deps_cache[0])
                cache = apt_cache
                bodies = [s for s in job_steps
                          if (field(s, "name") or "").startswith(("Install ", "Retry "))]
                self.assertEqual(len(bodies), 2)
                for body in bodies:
                    lines = body.splitlines()
                    install_at = next(i for i, line in enumerate(lines)
                                      if "apt-get" in line and " install " in line)
                    before = "\n".join(lines[:install_at])
                    after = "\n".join(lines[install_at:])
                    self.assertIn("cp -n ~/.rasd-apt-debs/*.deb /var/cache/apt/archives/", before)
                    self.assertIn("cp -n /var/cache/apt/archives/*.deb ~/.rasd-apt-debs/", after)
                    install_line = lines[install_at]
                    self.assertNotIn("--no-download", install_line)
                    self.assertNotIn("--no-downloads", install_line)
                    self.assertNotIn("--offline", install_line)


if __name__ == "__main__":
    unittest.main()
