#!/usr/bin/env python3
"""Behavioral tests for tools/sync/sync_machine.py and `paf sync`."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
FACTORY_ROOT = TOOL_DIR.parent.parent
PAF_BIN = FACTORY_ROOT / "bin" / "paf"


def write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class TestSyncMachine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="paf-sync-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_sync(
        self, *args: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(PAF_BIN), "sync", *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_check_apply_idempotence_drift_outbox_and_launchd(self) -> None:
        fake_home = self.tmp / "home"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / ".gemini" / "config" / "plugins" / "personal-agent").mkdir(parents=True)
        (fake_home / ".claude" / "settings.json").write_text('{"model": "opus[1m]"}\n', encoding="utf-8")
        git_cfg = self.tmp / "gitconfig"
        outbox = self.tmp / "outbox"
        stub_launchctl = write_executable(
            self.tmp / "fake-launchctl",
            "#!/bin/bash\n"
            "cat <<'EOF'\n"
            "PID\tStatus\tLabel\n"
            "-\t0\tcom.project-agent-factory.fleet-report\n"
            "-\t0\tcom.personal-agent-factory.lesson-consolidator\n"
            "-\t0\tcom.general-personal-agent.dream\n"
            "EOF\n",
        )

        common = [
            "--factory-root", str(FACTORY_ROOT),
            "--home", str(fake_home),
            "--outbox-dir", str(outbox),
            "--git-config-file", str(git_cfg),
            "--launchctl-bin", str(stub_launchctl),
            "--json",
        ]

        # 1. Before apply, --check reports drift (missing harness docs and unset core.hooksPath).
        r_pre = self._run_sync("--check", *common)
        self.assertEqual(r_pre.returncode, 1)
        pre = json.loads(r_pre.stdout)
        self.assertFalse(pre["ok"])
        self.assertFalse(pre["harnesses"]["ok"])
        self.assertFalse(pre["git_hooks"]["in_sync"])
        self.assertTrue(pre["launchd"]["available"])
        self.assertTrue(pre["launchd"]["jobs"]["com.project-agent-factory.fleet-report"])
        self.assertFalse(pre["launchd"]["jobs"]["com.leo.paf-watcher"])
        self.assertEqual(pre["launchd"]["dream_jobs"], ["com.general-personal-agent.dream"])

        # 2. Apply syncs both harnesses and writes core.hooksPath cleanly.
        r_apply = self._run_sync(*common)
        self.assertEqual(r_apply.returncode, 0, r_apply.stdout + r_apply.stderr)
        applied = json.loads(r_apply.stdout)
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["git_hooks"]["in_sync"])
        self.assertTrue(applied["git_hooks"]["updated"])

        # 3. Follow-up --check passes cleanly (idempotent).
        r_clean = self._run_sync("--check", *common)
        self.assertEqual(r_clean.returncode, 0, r_clean.stdout + r_clean.stderr)
        clean = json.loads(r_clean.stdout)
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["harnesses"]["changed_or_drifted"], [])
        self.assertEqual(clean["outbox"]["pending_count"], 0)

        # 4. Pending offline outbox item causes --check to exit 1 with an actionable warning.
        outbox.mkdir(parents=True, exist_ok=True)
        (outbox / "2026-12-20-iic-sample.json").write_text('{"proposal":{}}\n', encoding="utf-8")
        r_ob = self._run_sync("--check", *common)
        self.assertEqual(r_ob.returncode, 1)
        ob_data = json.loads(r_ob.stdout)
        self.assertFalse(ob_data["ok"])
        self.assertEqual(ob_data["outbox"]["pending_count"], 1)
        self.assertTrue(any("flush-outbox" in w for w in ob_data["warnings"]))
        (outbox / "2026-12-20-iic-sample.json").unlink()

        # 5. Pre-existing unrelated core.hooksPath is caught by --check, refused by default apply
        #    so third-party git hooks are never clobbered silently, and updated only with --force-hooks-path.
        subprocess.run(
            ["git", "config", "--file", str(git_cfg), "core.hooksPath", "/tmp/wrong-hooks"],
            check=True,
        )
        r_hook_drift = self._run_sync("--check", *common)
        self.assertEqual(r_hook_drift.returncode, 1)
        self.assertFalse(json.loads(r_hook_drift.stdout)["git_hooks"]["in_sync"])

        r_refuse = self._run_sync(*common)
        self.assertEqual(r_refuse.returncode, 1)
        refused = json.loads(r_refuse.stdout)
        self.assertFalse(refused["ok"])
        self.assertFalse(refused["git_hooks"]["in_sync"])
        self.assertFalse(refused["git_hooks"]["updated"])
        self.assertIn("refusing to overwrite", refused["git_hooks"]["error"])
        preserved = subprocess.run(
            ["git", "config", "--file", str(git_cfg), "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(preserved, "/tmp/wrong-hooks")

        r_repair = self._run_sync("--force-hooks-path", *common)
        self.assertEqual(r_repair.returncode, 0, r_repair.stdout + r_repair.stderr)
        repaired = json.loads(r_repair.stdout)
        self.assertTrue(repaired["git_hooks"]["in_sync"])
        self.assertTrue(repaired["git_hooks"]["updated"])

        # 6. Manual drift in ~/.claude/CLAUDE.md is caught by --check.
        (fake_home / ".claude" / "CLAUDE.md").write_text("# drifted\n", encoding="utf-8")
        r_doc_drift = self._run_sync("--check", *common)
        self.assertEqual(r_doc_drift.returncode, 1)
        self.assertFalse(json.loads(r_doc_drift.stdout)["harnesses"]["ok"])

        # 7. Missing/failing launchctl and corrupt settings.json report clean errors without tracebacks.
        r_no_ld = self._run_sync(
            "--check",
            "--factory-root", str(FACTORY_ROOT),
            "--home", str(fake_home),
            "--outbox-dir", str(outbox),
            "--git-config-file", str(git_cfg),
            "--launchctl-bin", str(self.tmp / "nonexistent-launchctl"),
            "--json",
        )
        no_ld = json.loads(r_no_ld.stdout)
        self.assertFalse(no_ld["launchd"]["available"])
        self.assertEqual(no_ld["launchd"]["reason"], "launchctl_missing")

        (fake_home / ".claude" / "settings.json").write_text("{corrupt-json", encoding="utf-8")
        r_bad_cfg = self._run_sync("--check", *common)
        self.assertEqual(r_bad_cfg.returncode, 1)
        bad_cfg = json.loads(r_bad_cfg.stdout)
        self.assertFalse(bad_cfg["harnesses"]["ok"])
        self.assertIn("Malformed JSON", bad_cfg["harnesses"]["error"])
        self.assertNotIn("Traceback", r_bad_cfg.stderr)

    def test_global_scope_apply_and_refuses_clobber_unrelated_hooks(self) -> None:
        fake_home = self.tmp / "global-home"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / ".gemini" / "config" / "plugins" / "personal-agent").mkdir(parents=True)
        outbox = self.tmp / "global-outbox"

        env = dict(os.environ)
        env["HOME"] = str(fake_home)
        env["XDG_CONFIG_HOME"] = str(fake_home / ".config")
        env.pop("GIT_CONFIG_GLOBAL", None)

        # No --git-config-file: exercises the default `git config --global` code path hermetically.
        common = [
            "--factory-root", str(FACTORY_ROOT),
            "--home", str(fake_home),
            "--outbox-dir", str(outbox),
            "--skip-launchd",
            "--json",
        ]

        r_pre = self._run_sync("--check", *common, env=env)
        self.assertEqual(r_pre.returncode, 1)
        self.assertFalse(json.loads(r_pre.stdout)["git_hooks"]["in_sync"])

        r_apply = self._run_sync(*common, env=env)
        self.assertEqual(r_apply.returncode, 0, r_apply.stdout + r_apply.stderr)
        applied = json.loads(r_apply.stdout)
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["git_hooks"]["in_sync"])
        self.assertTrue(applied["git_hooks"]["updated"])
        expected_hooks = str((FACTORY_ROOT / "framework" / "githooks").resolve())
        actual_global = subprocess.run(
            ["git", "config", "--global", "--get", "core.hooksPath"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(actual_global, expected_hooks)

        r_clean = self._run_sync("--check", *common, env=env)
        self.assertEqual(r_clean.returncode, 0, r_clean.stdout + r_clean.stderr)

        # Simulate a third-party global core.hooksPath (e.g. husky / pre-commit).
        subprocess.run(
            ["git", "config", "--global", "core.hooksPath", "/tmp/third-party-hooks"],
            env=env,
            check=True,
        )
        r_refuse = self._run_sync(*common, env=env)
        self.assertEqual(r_refuse.returncode, 1)
        refused = json.loads(r_refuse.stdout)
        self.assertFalse(refused["ok"])
        self.assertFalse(refused["git_hooks"]["in_sync"])
        self.assertFalse(refused["git_hooks"]["updated"])
        self.assertIn("refusing to overwrite", refused["git_hooks"]["error"])
        still_third_party = subprocess.run(
            ["git", "config", "--global", "--get", "core.hooksPath"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(still_third_party, "/tmp/third-party-hooks")

        r_force = self._run_sync("--force-hooks-path", *common, env=env)
        self.assertEqual(r_force.returncode, 0, r_force.stdout + r_force.stderr)
        forced = json.loads(r_force.stdout)
        self.assertTrue(forced["ok"])
        self.assertTrue(forced["git_hooks"]["in_sync"])
        self.assertTrue(forced["git_hooks"]["updated"])


if __name__ == "__main__":
    unittest.main()
