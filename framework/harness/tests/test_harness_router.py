#!/usr/bin/env python3
"""Behavioral tests for framework/harness/session_start_router.py, sync_harnesses.py,
and block-core-l0-edits.sh.
"""

from __future__ import annotations

import json
import os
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
CORE_GUARD = HARNESS_DIR / "block-core-l0-edits.sh"
PRIVATE_REPO_NAME = "mind" + "-" + "state"


class TestHarnessRouterAndSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="harness-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_router(self, harness: str, payload: dict, *, cwd: Path | None = None) -> dict:
        proc = subprocess.run(
            [sys.executable, str(ROUTER), "--harness", harness, "--factory-root", str(FACTORY_ROOT)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=True,
            cwd=str(cwd) if cwd is not None else None,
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

    def test_private_repo_isolation_bidirectional_and_workspace_paths(self) -> None:
        private_ws = self.tmp / PRIVATE_REPO_NAME
        private_ws.mkdir()
        (private_ws / "AGENT.md").write_text("# private\n", encoding="utf-8")

        public_ws = self.tmp / "invest"
        public_ws.mkdir()
        (public_ws / "AGENT.md").write_text("# invest\n", encoding="utf-8")

        # 1. Private cwd + sibling non-private workspacePaths: emits ONLY private_ws.
        res_priv_cwd = self._run_router(
            "json",
            {"cwd": str(private_ws), "workspacePaths": [str(public_ws)]},
        )
        names_priv = [p["workspace_name"] for p in res_priv_cwd["plans"]]
        self.assertEqual(names_priv, [PRIVATE_REPO_NAME])

        # 2. Non-private cwd + private workspacePaths: emits ONLY public_ws.
        res_pub_cwd = self._run_router(
            "json",
            {"cwd": str(public_ws), "workspacePaths": [str(private_ws)]},
        )
        names_pub = [p["workspace_name"] for p in res_pub_cwd["plans"]]
        self.assertEqual(names_pub, ["invest"])

        # 3. workspacePaths-only payload with mixed workspaces (no cwd), even if the hook
        # process itself runs with os.getcwd() inside the private dir: fails closed and
        # emits ONLY the non-private workspace.
        res_mixed_no_cwd = self._run_router(
            "json",
            {"workspacePaths": [str(private_ws), str(public_ws)]},
            cwd=private_ws,
        )
        names_mixed = [p["workspace_name"] for p in res_mixed_no_cwd["plans"]]
        self.assertEqual(names_mixed, ["invest"])

        # 4. workspacePaths-only payload containing ONLY the private workspace (no cwd),
        # even if the hook process runs with os.getcwd() outside the private dir: emits
        # the private workspace.
        res_priv_only = self._run_router(
            "json",
            {"workspacePaths": [str(private_ws)]},
            cwd=public_ws,
        )
        names_priv_only = [p["workspace_name"] for p in res_priv_only["plans"]]
        self.assertEqual(names_priv_only, [PRIVATE_REPO_NAME])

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
        self.assertIn("validate-journal-write.sh", json.dumps(settings["hooks"]["PreToolUse"]))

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

    def test_sync_harnesses_replaces_symlinks_without_clobbering_factory_and_backs_up_handwritten(self) -> None:
        fake_factory = self.tmp / "fake-factory"
        (fake_factory / "profiles").mkdir(parents=True)
        (fake_factory / "framework" / "harness").mkdir(parents=True)
        (fake_factory / "CORE.md").write_text(
            "# CORE\n\nStray prose note that is not a numbered rule.\n\n1. First rule.\n2. Second rule.\n",
            encoding="utf-8",
        )
        eng_sentinel = "# Engineering L1 sentinel — must never be clobbered\n"
        (fake_factory / "profiles" / "engineering.md").write_text(eng_sentinel, encoding="utf-8")
        os.symlink("profiles/engineering.md", fake_factory / "AGENTS.md")
        hook_sentinel = "#!/bin/bash\n# HOOK_SENTINEL\nexit 0\n"
        (fake_factory / "framework" / "harness" / "block-core-l0-edits.sh").write_text(
            hook_sentinel, encoding="utf-8"
        )

        fake_home = self.tmp / "legacy-home"
        (fake_home / ".claude" / "hooks").mkdir(parents=True)
        agy_rules_dir = fake_home / ".gemini" / "config" / "plugins" / "personal-agent" / "rules"
        agy_rules_dir.mkdir(parents=True)

        # Legacy setup: symlinks pointing into the tracked factory working tree.
        claude_link = fake_home / ".claude" / "CLAUDE.md"
        agy_link = agy_rules_dir / "AGENTS.md"
        hook_link = fake_home / ".claude" / "hooks" / "block-core-l0-edits.sh"
        os.symlink(fake_factory / "AGENTS.md", claude_link)
        os.symlink(fake_factory / "AGENTS.md", agy_link)
        os.symlink(fake_factory / "framework" / "harness" / "block-core-l0-edits.sh", hook_link)

        # --check must flag symlinked targets as drifted.
        r_pre = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(fake_factory), "--home", str(fake_home), "--check"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(r_pre.returncode, 1)

        # Sync must unlink symlinks before writing and leave factory files untouched.
        subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(fake_factory), "--home", str(fake_home)],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual((fake_factory / "profiles" / "engineering.md").read_text(encoding="utf-8"), eng_sentinel)
        self.assertEqual(
            (fake_factory / "framework" / "harness" / "block-core-l0-edits.sh").read_text(encoding="utf-8"),
            hook_sentinel,
        )
        self.assertFalse(claude_link.is_symlink())
        self.assertFalse(agy_link.is_symlink())
        self.assertFalse(hook_link.is_symlink())

        generated = claude_link.read_text(encoding="utf-8")
        self.assertIn("1. First rule.", generated)
        self.assertIn("2. Second rule.", generated)
        self.assertNotIn("Stray prose note", generated)

        r_chk = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(fake_factory), "--home", str(fake_home), "--check"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(r_chk.returncode, 0)

        # Hand-written CLAUDE.md is backed up before replacement.
        hand_home = self.tmp / "handwritten-home"
        (hand_home / ".claude").mkdir(parents=True)
        custom_text = "# My personal custom CLAUDE.md\n"
        (hand_home / ".claude" / "CLAUDE.md").write_text(custom_text, encoding="utf-8")
        subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(fake_factory), "--home", str(hand_home)],
            text=True,
            capture_output=True,
            check=True,
        )
        backup = hand_home / ".claude" / "CLAUDE.md.bak"
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_text(encoding="utf-8"), custom_text)

    def test_sync_harnesses_rejects_malformed_settings_before_writing(self) -> None:
        fake_home = self.tmp / "bad-settings-home"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / ".claude" / "settings.json").write_text("{not valid json", encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, str(SYNCER), "--factory-root", str(FACTORY_ROOT), "--home", str(fake_home)],
            text=True,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Malformed JSON", proc.stderr)
        # Must fail before writing any managed files.
        self.assertFalse((fake_home / ".claude" / "CLAUDE.md").exists())


class TestBlockCoreL0Edits(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="core-guard-test-"))
        self.paf_dir = self.tmp / "project-agent-factory"
        self.paf_dir.mkdir()
        (self.paf_dir / "CORE.md").write_text("# CORE\n1. Rule one.\n", encoding="utf-8")
        self.other_dir = self.tmp / "other-repo"
        self.other_dir.mkdir()
        (self.other_dir / "CORE.md").write_text("# Other\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_guard(self, raw_input: str, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(CORE_GUARD)],
            input=raw_input,
            text=True,
            capture_output=True,
            env=env,
        )

    def _assert_denied(self, proc: subprocess.CompletedProcess[str], label: str) -> None:
        self.assertEqual(proc.returncode, 0, f"{label}: unexpected exit {proc.returncode}: {proc.stderr}")
        self.assertTrue(proc.stdout.strip(), f"{label}: expected deny JSON, got empty stdout")
        data = json.loads(proc.stdout)
        hso = data.get("hookSpecificOutput", {})
        self.assertEqual(hso.get("hookEventName"), "PreToolUse", label)
        self.assertEqual(hso.get("permissionDecision"), "deny", label)

    def _assert_allowed(self, proc: subprocess.CompletedProcess[str], label: str) -> None:
        self.assertEqual(proc.returncode, 0, f"{label}: unexpected exit {proc.returncode}: {proc.stderr}")
        self.assertEqual(proc.stdout.strip(), "", f"{label}: expected allow (empty stdout), got {proc.stdout!r}")

    def test_blocks_file_edit_tools_including_case_variants_and_symlinks(self) -> None:
        symlink_path = self.tmp / "alias-core.md"
        os.symlink(self.paf_dir / "CORE.md", symlink_path)

        deny_cases = [
            ("Edit exact path", {"tool_name": "Edit", "cwd": str(self.paf_dir), "tool_input": {"file_path": str(self.paf_dir / "CORE.md")}}),
            ("Write lowercase case-fold", {"tool_name": "Write", "cwd": str(self.paf_dir), "tool_input": {"file_path": str(self.paf_dir / "core.md")}}),
            ("MultiEdit relative path", {"tool_name": "MultiEdit", "cwd": str(self.paf_dir), "tool_input": {"path": "CORE.md"}}),
            ("NotebookEdit via symlink", {"tool_name": "NotebookEdit", "cwd": str(self.tmp), "tool_input": {"notebook_path": str(symlink_path)}}),
        ]
        for label, payload in deny_cases:
            self._assert_denied(self._run_guard(json.dumps(payload)), label)

        # Editing an unrelated repository's CORE.md is allowed.
        allow_payload = {
            "tool_name": "Edit",
            "cwd": str(self.other_dir),
            "tool_input": {"file_path": str(self.other_dir / "CORE.md")},
        }
        self._assert_allowed(self._run_guard(json.dumps(allow_payload)), "Edit unrelated CORE.md")

    def test_blocks_bash_write_vectors_and_parent_dir_invocations(self) -> None:
        deny_cmds = [
            ("redirect >", str(self.paf_dir), "echo x > CORE.md"),
            ("python open write", str(self.paf_dir), "python3 -c \"open('CORE.md','w').write('x')\""),
            ("truncate", str(self.paf_dir), "truncate -s 0 CORE.md"),
            ("ed", str(self.paf_dir), "ed CORE.md"),
            ("git checkout --", str(self.paf_dir), "git checkout -- CORE.md"),
            ("python heredoc", str(self.paf_dir), "python3 - <<'PY'\nwith open('CORE.md', 'w') as f:\n    f.write('x')\nPY"),
            ("parent dir cd && redirect", str(self.tmp), "cd project-agent-factory && echo x > CORE.md"),
            ("parent dir git -C restore", str(self.tmp), "git -C project-agent-factory restore CORE.md"),
        ]
        for label, cwd, cmd in deny_cmds:
            payload = {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": cmd}}
            self._assert_denied(self._run_guard(json.dumps(payload)), label)

        allow_cmds = [
            ("cat read-only", str(self.paf_dir), "cat CORE.md"),
            ("grep read-only", str(self.paf_dir), "grep -n Rule CORE.md"),
            ("git log read-only", str(self.paf_dir), "git log -1 CORE.md"),
            ("python read-only", str(self.paf_dir), "python3 -c \"print(open('CORE.md').read())\""),
            ("unrelated repo write", str(self.other_dir), "echo x > CORE.md"),
        ]
        for label, cwd, cmd in allow_cmds:
            payload = {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": cmd}}
            self._assert_allowed(self._run_guard(json.dumps(payload)), label)

    def test_works_without_jq_and_fails_closed_on_malformed_json(self) -> None:
        # Build a minimal PATH containing only python3 (no jq).
        min_bin = self.tmp / "min-bin"
        min_bin.mkdir()
        os.symlink(sys.executable, min_bin / "python3")
        no_jq_env = {"PATH": str(min_bin)}

        payload = {
            "tool_name": "Edit",
            "cwd": str(self.paf_dir),
            "tool_input": {"file_path": str(self.paf_dir / "CORE.md")},
        }
        self._assert_denied(self._run_guard(json.dumps(payload), env=no_jq_env), "deny without jq")
        self._assert_denied(self._run_guard("{malformed json", env=no_jq_env), "fail closed on malformed JSON")


if __name__ == "__main__":
    unittest.main()
