#!/usr/bin/env python3
"""Behavioral tests for framework/harness/session_start_router.py and sync_harnesses.py."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent.parent
FACTORY_ROOT = HARNESS_DIR.parent.parent
ROUTER = HARNESS_DIR / "session_start_router.py"
SYNCER = HARNESS_DIR / "sync_harnesses.py"


class TestHarnessRouterAndSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="harness-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_router(self, harness: str, payload: dict) -> dict:
        proc = subprocess.run(
            [sys.executable, str(ROUTER), "--harness", harness, "--factory-root", str(FACTORY_ROOT)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=True,
        )
        return json.loads(proc.stdout)

    def test_explicit_personal_profile_isolates_from_engineering(self) -> None:
        ws = self.tmp / "invest"
        (ws / ".agent-factory").mkdir(parents=True)
        (ws / ".agent-factory" / "instance.json").write_text(
            json.dumps({"instance": "invest", "profile": "personal", "index_style": "personal"}),
            encoding="utf-8",
        )
        (ws / ".agent-verify.json").write_text('{"zone":"autonomous"}', encoding="utf-8")
        (ws / "AGENT.md").write_text("# invest\n", encoding="utf-8")
        (ws / "FEEDBACK.md").write_text("# feedback\n", encoding="utf-8")
        (ws / "CLAUDE.md").write_text("# entry\n", encoding="utf-8")
        (ws / "short-term-memory").mkdir()
        (ws / "short-term-memory" / "_index.md").write_text("# stm\n", encoding="utf-8")

        res = self._run_router("agy", {"cwd": str(ws)})
        msg = res["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("profiles/personal.md", msg)
        self.assertNotIn("profiles/engineering.md", msg)
        self.assertNotIn("general-personal-agent", msg)
        self.assertIn("short-term-memory/_index.md", msg)
        self.assertIn("AGENT.md", msg)

    def test_explicit_engineering_profile_loads_code_indexes(self) -> None:
        ws = self.tmp / "iic"
        (ws / ".agent-factory").mkdir(parents=True)
        (ws / ".agent-factory" / "instance.json").write_text(
            json.dumps({"instance": "iic", "profile": "engineering", "index_style": "code"}),
            encoding="utf-8",
        )
        (ws / "CLAUDE.md").write_text("# iic\n", encoding="utf-8")
        (ws / "storage" / "short_term_memory").mkdir(parents=True)
        (ws / "storage" / "short_term_memory" / "_index.md").write_text("# stm\n", encoding="utf-8")

        res = self._run_router("claude", {"cwd": str(ws)})
        hso = res["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "SessionStart")
        msg = hso["additionalContext"]
        self.assertIn("profiles/engineering.md", msg)
        self.assertNotIn("profiles/personal.md", msg)
        self.assertIn("storage/short_term_memory/_index.md", msg)

    def test_legacy_index_style_and_hybrid_fallback(self) -> None:
        # Legacy personal repo without explicit `profile`, carrying `.agent-verify.json` and `AGENT.md`.
        ws_personal = self.tmp / "time-coach"
        (ws_personal / ".agent-factory").mkdir(parents=True)
        (ws_personal / ".agent-factory" / "instance.json").write_text(
            json.dumps({"index_style": "personal"}), encoding="utf-8"
        )
        (ws_personal / ".agent-verify.json").write_text('{"zone":"autonomous"}', encoding="utf-8")
        (ws_personal / "AGENT.md").write_text("# tc\n", encoding="utf-8")
        plan_p = self._run_router("json", {"cwd": str(ws_personal)})["plans"][0]
        self.assertEqual(plan_p["profile"], "personal")

        # Plain service repo without instance.json or AGENT.md falls back to engineering.
        ws_code = self.tmp / "service-repo"
        ws_code.mkdir()
        (ws_code / "package.json").write_text("{}", encoding="utf-8")
        plan_c = self._run_router("json", {"cwd": str(ws_code)})["plans"][0]
        self.assertEqual(plan_c["profile"], "engineering")

    def test_sync_harnesses_is_idempotent_and_detects_drift(self) -> None:
        fake_home = self.tmp / "home"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / ".gemini" / "config" / "plugins" / "personal-agent").mkdir(parents=True)
        (fake_home / ".claude" / "settings.json").write_text(
            json.dumps({"model": "opus[1m]", "hooks": {"PreToolUse": []}}),
            encoding="utf-8",
        )

        # Before sync, --check fails (exit 1).
        r_pre = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(FACTORY_ROOT), "--home", str(fake_home), "--check"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(r_pre.returncode, 1)

        # First sync writes identical global docs to Claude and Antigravity and wires hooks.
        r_sync1 = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(FACTORY_ROOT), "--home", str(fake_home)],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertIn("Synced", r_sync1.stdout)

        claude_md = (fake_home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
        agy_md = (
            fake_home / ".gemini" / "config" / "plugins" / "personal-agent" / "rules" / "AGENTS.md"
        ).read_text(encoding="utf-8")
        self.assertEqual(claude_md, agy_md)
        self.assertIn("profiles/personal.md", claude_md)
        self.assertIn("profiles/engineering.md", claude_md)

        settings = json.loads((fake_home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(settings["hooks"]["SessionStart"]), 1)
        self.assertIn("session_start_router.py", json.dumps(settings["hooks"]["SessionStart"]))
        self.assertIn("block-core-l0-edits.sh", json.dumps(settings["hooks"]["PreToolUse"]))

        # Second sync is a clean no-op and --check passes.
        r_sync2 = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(FACTORY_ROOT), "--home", str(fake_home)],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertIn("already up to date", r_sync2.stdout)
        r_chk = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(FACTORY_ROOT), "--home", str(fake_home), "--check"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(r_chk.returncode, 0)

        # Manual drift is caught by --check.
        (fake_home / ".claude" / "CLAUDE.md").write_text("# drifted\n", encoding="utf-8")
        r_drift = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(FACTORY_ROOT), "--home", str(fake_home), "--check"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(r_drift.returncode, 1)


if __name__ == "__main__":
    unittest.main()
