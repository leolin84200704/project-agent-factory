#!/usr/bin/env python3
"""Behavioral tests for tools/dream/dream_engine.py, `paf dream`, and `run-dream.sh`."""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import importlib.util
import io
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOL_DIR = Path(__file__).resolve().parent
FACTORY_ROOT = TOOL_DIR.parent.parent
PAF_BIN = FACTORY_ROOT / "bin" / "paf"
DREAM_ENGINE_PY = TOOL_DIR / "dream_engine.py"
RUN_DREAM_SH = FACTORY_ROOT / "framework" / "scripts" / "run-dream.sh"
INSTALL_LAUNCHD_SH = FACTORY_ROOT / "framework" / "scripts" / "install-launchd.sh"


def _load_dream_engine():
    name = "paf_test_dream_engine"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, DREAM_ENGINE_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class TestDreamEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="paf-dream-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_instance(
        self,
        *,
        style: str = "personal",
        dream_cfg: dict | None = None,
    ) -> Path:
        root = self.tmp / f"agent-{style}"
        if root.exists():
            shutil.rmtree(root)
        (root / ".agent-factory").mkdir(parents=True)
        cfg: dict = {
            "instance": "demo-p" if style == "personal" else "demo-c",
            "profile": "personal" if style == "personal" else "engineering",
            "index_style": style,
            "build_journal_index": True,
        }
        if style == "personal":
            cfg["tier_dirs"] = {"stm": "short-term-memory", "ltm": "long-term-memory"}
            (root / "AGENT.md").write_text("# Personal Agent\n", encoding="utf-8")
            stm_dir = root / "short-term-memory"
        else:
            stm_dir = root / "storage" / "short_term_memory"
            (root / "archive").mkdir(parents=True)
            (root / "CLAUDE.md").write_text("# Code Agent\n", encoding="utf-8")

        if dream_cfg is not None:
            cfg["dream"] = dream_cfg
        (root / ".agent-factory" / "instance.json").write_text(
            json.dumps(cfg, indent=2), encoding="utf-8"
        )
        stm_dir.mkdir(parents=True)
        (root / "long-term-memory").mkdir(parents=True)
        (root / "journal").mkdir(parents=True)

        (stm_dir / "item-1.md").write_text(
            "---\n"
            "id: item-1\n"
            "title: Active task\n"
            "status: active\n"
            "updated: 2026-12-19\n"
            "tags: [alpha, beta, gamma]\n"
            "summary: Active task summary\n"
            "---\n\n# Item 1\n",
            encoding="utf-8",
        )
        (root / "journal" / "2026-12-19-session.md").write_text(
            "---\ndate: 2026-12-19\nslug: session\ndistilled: false\n---\n\n# Session\n",
            encoding="utf-8",
        )
        return root

    def _run_paf_dream(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(PAF_BIN), "dream", *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_dry_run_and_compatibility_shim_without_writing_files(self) -> None:
        root = self._make_instance(
            style="code",
            dream_cfg={
                "model": "sonnet",
                "throttle_hours": 24,
                "reconcile_cmd": ["python3", "scripts/reconcile.py", "--apply"],
                "never_forget": ["emr_integration", "compliance"],
                "domain_hooks": ["Check wave docs for completed tasks"],
            },
        )
        res = self._run_paf_dream("--dir", str(root), "--dry-run", "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["status"], "dry_run")
        self.assertEqual(data["instance"], "demo-c")
        self.assertEqual(data["profile"], "engineering")
        self.assertEqual(data["model"], "claude-sonnet-5-6")
        self.assertEqual(data["env_overrides"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertIn("--output-format", data["command"])
        self.assertIn("--strict-mcp-config", data["command"])
        self.assertIn("emr_integration, compliance", data["prompt"])
        self.assertIn("Check wave docs for completed tasks", data["prompt"])
        self.assertIn("propose-lesson", data["prompt"])
        self.assertFalse((root / "logs").exists())

        # Legacy `run-dream.sh --dry` delegates directly into `paf dream --dry-run` hermetically
        # (using PAF_FACTORY_ROOT with an empty HOME so CI never falls back to ~/personal_project).
        fake_home = self.tmp / "fake-home"
        fake_bin = self.tmp / "fake-bin"
        fake_home.mkdir()
        fake_bin.mkdir()
        hermetic_env = dict(os.environ)
        hermetic_env["HOME"] = str(fake_home)
        hermetic_env["PAF_FACTORY_ROOT"] = str(FACTORY_ROOT)
        (root / "scripts").mkdir(exist_ok=True)
        shim = root / "scripts" / "run-dream.sh"
        shutil.copy2(RUN_DREAM_SH, shim)
        r_shim = subprocess.run(
            ["/bin/bash", str(shim), "--dry"],
            env=hermetic_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r_shim.returncode, 0, r_shim.stdout + r_shim.stderr)
        self.assertIn("DRY_RUN_DREAM: instance=demo-c", r_shim.stdout)

        # Zero-argument `/bin/bash run-dream.sh` (how legacy launchd plists invoke it) must not
        # fail under macOS bash 3.2 `set -u` unbound-variable rules on empty "$@".
        stub_factory = self.tmp / "stub-factory"
        (stub_factory / "bin").mkdir(parents=True)
        (stub_factory / "tools" / "dream").mkdir(parents=True)
        (stub_factory / "tools" / "dream" / "dream_engine.py").write_text("# stub\n", encoding="utf-8")
        write_executable(
            stub_factory / "bin" / "paf",
            "#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n",
        )
        zero_arg_env = dict(hermetic_env)
        zero_arg_env["PAF_FACTORY_ROOT"] = str(stub_factory)
        r_zero = subprocess.run(
            ["/bin/bash", str(shim)],
            env=zero_arg_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r_zero.returncode, 0, r_zero.stdout + r_zero.stderr)
        zero_argv = json.loads(r_zero.stdout)
        self.assertEqual(zero_argv[:2], ["dream", "--dir"])
        self.assertEqual(Path(zero_argv[2]).resolve(), root.resolve())

        # install-launchd.sh wires ONLY com.<instance>.dream plist to `bin/paf dream --dir`
        # and never creates retired com.<instance>.weekly.plist.
        write_executable(fake_bin / "launchctl", "#!/bin/bash\nexit 0\n")
        inst_env = dict(hermetic_env)
        inst_env["PATH"] = f"{fake_bin}:{inst_env.get('PATH', '')}"
        r_inst = subprocess.run(
            ["/bin/bash", str(INSTALL_LAUNCHD_SH), "--agent-dir", str(root)],
            env=inst_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r_inst.returncode, 0, r_inst.stdout + r_inst.stderr)
        plist = fake_home / "Library" / "LaunchAgents" / f"com.{root.name}.dream.plist"
        self.assertTrue(plist.is_file())
        parsed_plist = plistlib.loads(plist.read_bytes())
        prog_args = parsed_plist["ProgramArguments"]
        self.assertEqual(Path(prog_args[1]).resolve(), PAF_BIN.resolve())
        self.assertEqual(prog_args[2:4], ["dream", "--dir"])
        self.assertEqual(Path(prog_args[4]).resolve(), root.resolve())
        # Verify the exact python3 interpreter embedded in the plist actually executes `paf dream --dry-run`.
        r_plist_exec = subprocess.run(
            [*prog_args, "--dry-run"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r_plist_exec.returncode, 0, r_plist_exec.stdout + r_plist_exec.stderr)
        self.assertIn("DRY_RUN_DREAM: instance=demo-c", r_plist_exec.stdout)

        weekly_plist = fake_home / "Library" / "LaunchAgents" / f"com.{root.name}.weekly.plist"
        self.assertFalse(weekly_plist.exists())

    def test_full_pipeline_json_envelope_prose_safety_post_hooks_and_throttle(self) -> None:
        reconcile_script = self.tmp / "reconcile.py"
        reconcile_marker = self.tmp / "reconcile-ran.txt"
        reconcile_script.write_text(
            "from pathlib import Path\n"
            f"Path({str(reconcile_marker)!r}).write_text('reconciled', encoding='utf-8')\n"
            "print('RECONCILED_ITEMS=2')\n",
            encoding="utf-8",
        )

        # Fake claude CLI emitting real `--output-format json` envelopes:
        # - attempt 1: is_error=True with api_error_status=529 (triggers retry)
        # - attempt 2: is_error=False while prose explicitly mentions "API Error"
        #   (proves structured JSON evaluation never false-positives on incident summaries!)
        attempts_file = self.tmp / "claude-attempts.txt"
        captured_args = self.tmp / "claude-captured.json"
        fake_claude = write_executable(
            self.tmp / "fake-claude",
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            f"af = Path({str(attempts_file)!r})\n"
            "n = int(af.read_text()) + 1 if af.exists() else 1\n"
            "af.write_text(str(n))\n"
            "if n == 1:\n"
            "    print(json.dumps({'is_error': True, 'api_error_status': 529, 'result': 'overloaded'}))\n"
            "    sys.exit(0)\n"
            f"Path({str(captured_args)!r}).write_text(json.dumps({{\n"
            "    'argv': sys.argv[1:],\n"
            "    'disable_auto_mem': os.environ.get('CLAUDE_CODE_DISABLE_AUTO_MEMORY'),\n"
            "    'cwd': os.getcwd(),\n"
            "}))\n"
            "print(json.dumps({'is_error': False, 'api_error_status': None, "
            "'result': 'Distilled an API Error 529 incident cleanly.'}))\n"
            "sys.exit(0)\n",
        )

        root = self._make_instance(
            style="personal",
            dream_cfg={
                "model": "opus",
                "throttle_hours": 72,
                "reconcile_cmd": [sys.executable, str(reconcile_script)],
                "domain_hooks": ["Drain inbox lanes"],
            },
        )
        # Wire optional post-dream scripts (extract-failures.py + eval.py) to verify parity.
        (root / "scripts").mkdir(exist_ok=True)
        hook_marker = self.tmp / "post-hooks.txt"
        (root / "scripts" / "extract-failures.py").write_text(
            f"from pathlib import Path\nPath({str(hook_marker)!r}).write_text('extract', encoding='utf-8')\n",
            encoding="utf-8",
        )
        (root / "scripts" / "eval.py").write_text("import sys\nprint('eval ok', sys.argv[1:])\n", encoding="utf-8")

        res = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(fake_claude),
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        hb = json.loads(res.stdout)
        self.assertEqual(hb["status"], "ok")
        self.assertEqual(hb["attempts"], 2)
        self.assertEqual(hb["reconcile_rc"], 0)
        self.assertEqual(hb["post_hooks"], {"extract-failures.py": 0, "eval.py": 0})
        self.assertTrue(reconcile_marker.is_file())
        self.assertTrue(hook_marker.is_file())

        # Verify claude received disabled auto-memory, pinned model, strict empty MCP, and Phase 0 output.
        cap = json.loads(captured_args.read_text(encoding="utf-8"))
        self.assertEqual(cap["disable_auto_mem"], "1")
        self.assertEqual(cap["argv"][cap["argv"].index("--model") + 1], "claude-opus-5-6")
        self.assertIn("--strict-mcp-config", cap["argv"])
        self.assertIn("RECONCILED_ITEMS=2", cap["argv"][cap["argv"].index("-p") + 1])

        # Phase 4 deterministically rebuilt STM and journal L2 indexes; Phase 5 wrote log + heartbeat.
        self.assertTrue((root / "short-term-memory" / "_index.md").is_file())
        self.assertTrue((root / "journal" / "_index.md").is_file())
        today = dt.date.today().isoformat()
        self.assertTrue((root / "logs" / f"dream-{today}.md").is_file())

        # Second run inside 72h throttle window skips without invoking claude again.
        r_skip = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(fake_claude),
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
            "--json",
        )
        self.assertEqual(r_skip.returncode, 0, r_skip.stdout + r_skip.stderr)
        self.assertEqual(json.loads(r_skip.stdout)["status"], "skipped_throttled")
        self.assertEqual(attempts_file.read_text(encoding="utf-8"), "2")

        # A forced failing run must preserve `last_success_at` so throttle stays intact afterward.
        failing_claude = write_executable(
            self.tmp / "fail-once-claude",
            "#!/usr/bin/env python3\nimport json\n"
            "print(json.dumps({'is_error': True, 'api_error_status': 500, 'result': 'boom'}))\n",
        )
        r_force_fail = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(failing_claude),
            "--max-attempts", "1",
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
            "--force",
        )
        self.assertEqual(r_force_fail.returncode, 1)
        hb_after_fail = json.loads((root / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_after_fail["status"], "failed")
        self.assertIn("last_success_at", hb_after_fail)

        r_still_throttled = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(fake_claude),
            "--skip-network-check",
            "--no-notify",
            "--json",
        )
        self.assertEqual(r_still_throttled.returncode, 0)
        self.assertEqual(json.loads(r_still_throttled.stdout)["status"], "skipped_throttled")

    def test_missing_claude_and_persistent_api_error_fail_loud(self) -> None:
        root = self._make_instance(style="code", dream_cfg={"throttle_hours": 72})
        r_missing = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(self.tmp / "nonexistent-claude-bin"),
            "--skip-network-check",
            "--no-notify",
        )
        self.assertEqual(r_missing.returncode, 1)
        self.assertIn("claude CLI not found", r_missing.stderr)
        hb_fail = json.loads((root / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_fail["status"], "failed")

        # With no prior successful run, failed heartbeat must NOT suppress retries.
        always_err = write_executable(
            self.tmp / "err-claude",
            "#!/usr/bin/env python3\nimport json\n"
            "print(json.dumps({'is_error': True, 'api_error_status': 529, 'result': 'overloaded'}))\n",
        )
        r_err = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(always_err),
            "--max-attempts", "2",
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
        )
        self.assertEqual(r_err.returncode, 1)
        self.assertIn("FAILED after 2 attempt", r_err.stderr)
        hb_err = json.loads((root / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_err["status"], "failed")
        self.assertEqual(hb_err["attempts"], 2)

    def test_custom_dream_log_preserved_nonzero_reconcile_continues_and_legacy_throttle(self) -> None:
        today = dt.date.today().isoformat()
        bad_reconcile = self.tmp / "bad_reconcile.py"
        bad_reconcile.write_text("import sys\nsys.stderr.write('.env not found\\n')\nsys.exit(2)\n", encoding="utf-8")
        custom_claude = write_executable(
            self.tmp / "custom-claude",
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
            "assert '.env not found' in prompt, prompt\n"
            f"log = Path('logs/dream-{today}.md')\n"
            "log.parent.mkdir(parents=True, exist_ok=True)\n"
            "log.write_text('# Custom Model Dream Log\\nKept intact.\\n', encoding='utf-8')\n"
            "print(json.dumps({'is_error': False, 'api_error_status': None, 'result': 'done'}))\n",
        )
        root = self._make_instance(
            style="code",
            dream_cfg={
                "reconcile_cmd": [sys.executable, str(bad_reconcile)],
                "throttle_hours": 48,
            },
        )
        res = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(custom_claude),
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        hb = json.loads(res.stdout)
        self.assertEqual(hb["reconcile_rc"], 2)
        self.assertEqual(
            (root / "logs" / f"dream-{today}.md").read_text(encoding="utf-8"),
            "# Custom Model Dream Log\nKept intact.\n",
        )

        # Legacy instance with recent dream log and no heartbeat file yet still respects throttle_hours.
        (root / "logs" / ".dream-heartbeat.json").unlink()
        r_legacy = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(custom_claude),
            "--skip-network-check",
            "--no-notify",
            "--json",
        )
        self.assertEqual(r_legacy.returncode, 0, r_legacy.stdout + r_legacy.stderr)
        skip_data = json.loads(r_legacy.stdout)
        self.assertEqual(skip_data["status"], "skipped_throttled")
        self.assertIn("legacy dream log", skip_data["reason"])

    def test_failure_notification_sanitizes_multiline_error_for_osascript(self) -> None:
        dream_engine = _load_dream_engine()
        root = self._make_instance(style="code", dream_cfg={"throttle_hours": 24})

        # Multi-line non-JSON failure output (the typical crash/CLI-error path) containing
        # newlines, carriage returns, tabs, quotes, and backslashes.
        crashing_claude = write_executable(
            self.tmp / "crash-claude",
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "sys.stderr.write('line 1: \"bad flag\"\\r\\n\\tline 2: C:\\\\tmp\\\\err\\n')\n"
            "sys.stdout.write('stdout line A\\nstdout line B\\n')\n"
            "sys.exit(2)\n",
        )
        osa_capture = self.tmp / "osascript-argv.json"
        fake_osa_bin = self.tmp / "fake-osa-bin"
        fake_osa_bin.mkdir()
        write_executable(
            fake_osa_bin / "osascript",
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            f"Path({str(osa_capture)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n",
        )

        patched_path = f"{fake_osa_bin}:{os.environ.get('PATH', '')}"
        with (
            mock.patch.object(dream_engine.platform, "system", return_value="Darwin"),
            mock.patch.dict(os.environ, {"PATH": patched_path}),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = dream_engine.run_dream(
                root,
                max_attempts=1,
                retry_delay_sec=0,
                claude_bin=str(crashing_claude),
                skip_network_check=True,
                notify=True,
            )

        self.assertEqual(rc, 1)
        self.assertTrue(osa_capture.is_file(), "expected osascript to be invoked on failure")
        osa_argv = json.loads(osa_capture.read_text(encoding="utf-8"))
        self.assertEqual(osa_argv[0], "-e")
        script = osa_argv[1]
        self.assertNotIn("\n", script)
        self.assertNotIn("\r", script)
        self.assertTrue(script.startswith('display notification "'))
        self.assertIn('with title "demo-c"', script)
        self.assertIn('\\"bad flag\\"', script)
        self.assertIn("\\\\tmp\\\\err", script)

        # Truncating before escaping must never leave a dangling trailing backslash.
        boundary = dream_engine._sanitize_applescript_literal("a" * 179 + '"\\', 180)
        self.assertTrue(boundary.endswith('\\"'))
        self.assertEqual(len(boundary), 181)

    def test_unparsable_envelope_and_pretty_printed_json_evaluation(self) -> None:
        root = self._make_instance(style="code", dream_cfg={"throttle_hours": 72})
        today = dt.date.today().isoformat()

        # 1. Exit 0 with non-JSON "API Error" on stdout (empty stderr) must FAIL,
        # never stamp status=ok, never write a fallback dream log, and never set last_success_at.
        stdout_api_err = write_executable(
            self.tmp / "stdout-api-err-claude",
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "print('API Error: 529 Overloaded\\nPlease retry later')\n"
            "sys.exit(0)\n",
        )
        r_api_err = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(stdout_api_err),
            "--max-attempts", "1",
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
        )
        self.assertEqual(r_api_err.returncode, 1, r_api_err.stdout + r_api_err.stderr)
        hb_err = json.loads((root / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_err["status"], "failed")
        self.assertNotIn("last_success_at", hb_err)
        self.assertFalse((root / "logs" / f"dream-{today}.md").exists())

        # 2. Exit 0 with completely empty stdout must also FAIL (no envelope emitted).
        empty_claude = write_executable(
            self.tmp / "empty-claude",
            "#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n",
        )
        r_empty = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(empty_claude),
            "--max-attempts", "1",
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
        )
        self.assertEqual(r_empty.returncode, 1, r_empty.stdout + r_empty.stderr)
        hb_empty = json.loads((root / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_empty["status"], "failed")

        # 3. Pretty-printed multi-line JSON envelopes must parse cleanly on both error and success,
        # preserving prose safety when a successful summary mentions "API Error".
        attempts_file = self.tmp / "pretty-attempts.txt"
        pretty_claude = write_executable(
            self.tmp / "pretty-claude",
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            f"af = Path({str(attempts_file)!r})\n"
            "n = int(af.read_text()) + 1 if af.exists() else 1\n"
            "af.write_text(str(n))\n"
            "if n == 1:\n"
            "    print(json.dumps({'is_error': True, 'api_error_status': 529, 'result': 'overloaded'}, indent=2))\n"
            "    sys.exit(0)\n"
            "print(json.dumps({'is_error': False, 'api_error_status': None, "
            "'result': 'Distilled an API Error 529 incident cleanly.'}, indent=2))\n"
            "sys.exit(0)\n",
        )
        r_pretty = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(pretty_claude),
            "--max-attempts", "2",
            "--retry-delay-sec", "0",
            "--skip-network-check",
            "--no-notify",
            "--json",
        )
        self.assertEqual(r_pretty.returncode, 0, r_pretty.stdout + r_pretty.stderr)
        hb_ok = json.loads(r_pretty.stdout)
        self.assertEqual(hb_ok["status"], "ok")
        self.assertEqual(hb_ok["attempts"], 2)

    def test_memory_write_lock_resolves_git_common_dir_blocks_writers_and_times_out(self) -> None:
        dream_engine = _load_dream_engine()

        # 1. Non-git directory uses .agent-factory lock without fabricating a `.git` folder.
        non_git = self._make_instance(style="code")
        non_git_lock = dream_engine.resolve_memory_write_lock_path(non_git)
        self.assertEqual(non_git_lock, non_git.resolve() / ".agent-factory" / "paf-memory-write.lock")
        self.assertFalse((non_git / ".git").exists())

        # 2. Git repo and linked git worktree share the exact same `<git_common_dir>/paf-memory-write.lock`.
        git_repo = self._make_instance(style="personal")
        clean_git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        clean_git_env.update({
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.test",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.test",
        })
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=git_repo, env=clean_git_env, check=True)
        subprocess.run(["git", "add", "."], cwd=git_repo, env=clean_git_env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=git_repo, env=clean_git_env, check=True)
        wt_dir = self.tmp / "linked-wt"
        subprocess.run(
            ["git", "worktree", "add", "-q", "-b", "wt-branch", str(wt_dir), "main"],
            cwd=git_repo,
            env=clean_git_env,
            check=True,
        )
        repo_lock = dream_engine.resolve_memory_write_lock_path(git_repo)
        wt_lock = dream_engine.resolve_memory_write_lock_path(wt_dir)
        self.assertEqual(repo_lock, git_repo.resolve() / ".git" / "paf-memory-write.lock")
        self.assertEqual(wt_lock, repo_lock)

        # 3. External flock holder serializes `run_dream`, and lock stays held during `claude -p`.
        events_file = self.tmp / "lock-events.txt"
        probe_claude = write_executable(
            self.tmp / "probe-lock-claude",
            "#!/usr/bin/env python3\n"
            "import fcntl, json\n"
            "from pathlib import Path\n"
            f"lp = Path({str(repo_lock)!r})\n"
            f"ef = Path({str(events_file)!r})\n"
            "with lp.open('a+', encoding='utf-8') as fh:\n"
            "    try:\n"
            "        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "        state = 'UNLOCKED_BUG'\n"
            "    except BlockingIOError:\n"
            "        state = 'LOCKED_OK'\n"
            "with ef.open('a', encoding='utf-8') as out:\n"
            "    out.write(f'claude:{state}\\n')\n"
            "print(json.dumps({'is_error': False, 'api_error_status': None, 'result': 'ok'}))\n",
        )

        acquired_ev = threading.Event()

        def _hold_external(sec: float) -> None:
            repo_lock.parent.mkdir(parents=True, exist_ok=True)
            with repo_lock.open("a+", encoding="utf-8") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    with events_file.open("a", encoding="utf-8") as out:
                        out.write("holder:start\n")
                    acquired_ev.set()
                    time.sleep(sec)
                    with events_file.open("a", encoding="utf-8") as out:
                        out.write("holder:end\n")
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

        holder_thread = threading.Thread(target=_hold_external, args=(0.4,))
        holder_thread.start()
        self.assertTrue(acquired_ev.wait(timeout=2.0))
        res_ok = self._run_paf_dream(
            "--dir", str(wt_dir),
            "--claude-bin", str(probe_claude),
            "--lock-timeout-sec", "5",
            "--skip-network-check",
            "--no-notify",
            "--force",
            "--json",
        )
        holder_thread.join(timeout=2.0)
        self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)
        self.assertEqual(
            events_file.read_text(encoding="utf-8").splitlines(),
            ["holder:start", "holder:end", "claude:LOCKED_OK"],
        )

        # Lock is released cleanly after run_dream exits.
        with repo_lock.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

        # 4. Lock contention exceeding `--lock-timeout-sec` fails closed and writes failure heartbeat.
        acquired_ev.clear()
        holder_long = threading.Thread(target=_hold_external, args=(0.8,))
        holder_long.start()
        self.assertTrue(acquired_ev.wait(timeout=2.0))
        res_to = self._run_paf_dream(
            "--dir", str(git_repo),
            "--claude-bin", str(probe_claude),
            "--lock-timeout-sec", "0.15",
            "--skip-network-check",
            "--no-notify",
            "--force",
        )
        holder_long.join(timeout=2.0)
        self.assertEqual(res_to.returncode, 1)
        self.assertIn("paf-memory-write.lock", res_to.stderr)
        hb_to = json.loads((git_repo / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_to["status"], "failed")
        self.assertIn("memory_write_lock_timeout", hb_to["error"])

    def test_dream_model_defaults_and_alias_upgrades(self) -> None:
        dream_engine = _load_dream_engine()
        self.assertEqual(dream_engine.DEFAULT_DREAM_MODEL, "claude-opus-5-6")
        self.assertEqual(dream_engine.resolve_dream_model(None), "claude-opus-5-6")
        self.assertEqual(dream_engine.resolve_dream_model("opus"), "claude-opus-5-6")
        self.assertEqual(dream_engine.resolve_dream_model("opus[1m]"), "claude-opus-5-6")
        self.assertEqual(dream_engine.resolve_dream_model("sonnet"), "claude-sonnet-5-6")
        self.assertEqual(dream_engine.resolve_dream_model("sonnet[1m]"), "claude-sonnet-5-6")
        self.assertEqual(dream_engine.resolve_dream_model("haiku"), "claude-haiku-5-5")
        self.assertEqual(dream_engine.resolve_dream_model("claude-opus-5"), "claude-opus-5")
        self.assertEqual(dream_engine.resolve_dream_model("claude-opus-5-6"), "claude-opus-5-6")

        root_default = self._make_instance(style="personal")
        res_def = self._run_paf_dream("--dir", str(root_default), "--dry-run", "--json")
        self.assertEqual(res_def.returncode, 0, res_def.stdout + res_def.stderr)
        self.assertEqual(json.loads(res_def.stdout)["model"], "claude-opus-5-6")

        res_explicit = self._run_paf_dream(
            "--dir", str(root_default), "--model", "claude-opus-5", "--dry-run", "--json"
        )
        self.assertEqual(res_explicit.returncode, 0, res_explicit.stdout + res_explicit.stderr)
        self.assertEqual(json.loads(res_explicit.stdout)["model"], "claude-opus-5")


if __name__ == "__main__":
    unittest.main()
