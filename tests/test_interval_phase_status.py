"""A delivered hour must not be marked failed by a recovery-phase exception.

Run 51674506098 (2026-12-24 22:00Z) went red although its interval phase had
finished, because the workflow treated any non-zero exit from the recovery
phase as a failure of the whole run. The run status is what the owner and the
watchdog read, so a red hour that delivered is noise, and noise hides a real
red hour. These tests run the workflow's own shell snippet against a stub
interpreter, so they check behaviour rather than text.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/rasd-cloudflare-dispatch.yml"
STEP = "Run protected original-publisher newsroom interval"


def interval_script() -> str:
    source = WORKFLOW.read_text(encoding="utf-8")
    start = source.index(f"- name: {STEP}")
    run_at = source.index("        run: |\n", start) + len("        run: |\n")
    body = []
    for line in source[run_at:].splitlines():
        if line.strip() and not line.startswith("          "):
            break
        body.append(line[10:] if line.startswith("          ") else "")
    return "\n".join(body) + "\n"


class IntervalPhaseStatusTests(unittest.TestCase):
    def run_workflow_script(self, interval_code: int, rollup_code: int):
        script = interval_script()
        self.assertIn("rollup_recovery", script)
        with tempfile.TemporaryDirectory() as folder:
            folder_path = Path(folder)
            stub_dir = folder_path / "bin"
            stub_dir.mkdir()
            stub = stub_dir / "python"
            stub.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                f'  *"--mode interval"*) exit {interval_code} ;;\n'
                f'  *"--mode rollup_recovery"*) echo "RASD_SCHEDULED_HOLD_REASON=fake_recovery_error"; exit {rollup_code} ;;\n'
                "esac\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
            summary = folder_path / "summary.md"
            summary.write_text("", encoding="utf-8")
            script_path = folder_path / "step.sh"
            script_path.write_text(script, encoding="utf-8")
            env = dict(os.environ)
            env["PATH"] = f"{stub_dir}:{env['PATH']}"
            env["GITHUB_STEP_SUMMARY"] = str(summary)
            done = subprocess.run(["bash", str(script_path)], env=env,
                                  capture_output=True, text=True, timeout=60)
            return done, summary.read_text(encoding="utf-8")

    def test_recovery_exception_after_a_finished_interval_keeps_the_run_green(self):
        done, summary = self.run_workflow_script(interval_code=0, rollup_code=1)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("RASD_ROLLUP_RECOVERY_DEGRADED exit=1", done.stdout)
        self.assertIn("RASD_ROLLUP_RECOVERY_DEGRADED", summary)
        self.assertNotIn("RASD_CLOUDFLARE_INTERVAL_OR_ROLLUP_HOLD", done.stdout)

    def test_failing_interval_still_fails_the_run(self):
        done, _ = self.run_workflow_script(interval_code=1, rollup_code=0)
        self.assertEqual(done.returncode, 1)
        self.assertIn("RASD_CLOUDFLARE_INTERVAL_OR_ROLLUP_HOLD", done.stdout)

    def test_both_phases_failing_fails_the_run(self):
        done, _ = self.run_workflow_script(interval_code=1, rollup_code=1)
        self.assertEqual(done.returncode, 1)
        self.assertIn("RASD_CLOUDFLARE_INTERVAL_OR_ROLLUP_HOLD", done.stdout)

    def test_clean_hour_is_quiet(self):
        done, summary = self.run_workflow_script(interval_code=0, rollup_code=0)
        self.assertEqual(done.returncode, 0)
        self.assertNotIn("RASD_ROLLUP_RECOVERY_DEGRADED", done.stdout)
        self.assertNotIn("RASD_CLOUDFLARE_INTERVAL_OR_ROLLUP_HOLD", done.stdout)
        self.assertEqual(summary.strip(), "")


if __name__ == "__main__":
    unittest.main()
