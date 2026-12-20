#!/usr/bin/env python3
"""Behavioral tests for tools/dream/dream_engine.py and `paf dream`."""

from __future__ import annotations

import datetime as dt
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

    def test_dry_run_composes_prompt_without_writing_files(self) -> None:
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
        self.assertEqual(data["model"], "sonnet")
        self.assertEqual(data["env_overrides"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertIn("emr_integration, compliance", data["prompt"])
        self.assertIn("Check wave docs for completed tasks", data["prompt"])
        self.assertIn("propose-lesson", data["prompt"])
        self.assertFalse((root / "logs").exists())
        self.assertFalse((root / "storage" / "short_term_memory" / "_index.md").exists())

    def test_full_pipeline_reconcile_retry_score_and_throttle(self) -> None:
        reconcile_script = self.tmp / "reconcile.py"
        reconcile_marker = self.tmp / "reconcile-ran.txt"
        reconcile_script.write_text(
            "from pathlib import Path\n"
            f"Path({str(reconcile_marker)!r}).write_text('reconciled', encoding='utf-8')\n"
            "print('RECONCILED_ITEMS=2')\n",
            encoding="utf-8",
        )

        # Fake claude CLI: fails attempt 1 with exit 0 + "API Error" (verifies we catch
        # soft API error strings), succeeds attempt 2 while asserting auto-memory is disabled
        # and model is explicitly pinned.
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
            "    print('API Error: overloaded')\n"
            "    sys.exit(0)\n"
            f"Path({str(captured_args)!r}).write_text(json.dumps({{\n"
            "    'argv': sys.argv[1:],\n"
            "    'disable_auto_mem': os.environ.get('CLAUDE_CODE_DISABLE_AUTO_MEMORY'),\n"
            "    'cwd': os.getcwd(),\n"
            "}))\n"
            "print('Consolidated cleanly.')\n"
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
        res = self._run_paf_dream(
            "--dir",
            str(root),
            "--claude-bin",
            str(fake_claude),
            "--retry-delay-sec",
            "0",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        hb = json.loads(res.stdout)
        self.assertEqual(hb["status"], "ok")
        self.assertEqual(hb["attempts"], 2)
        self.assertEqual(hb["reconcile_rc"], 0)
        self.assertTrue(reconcile_marker.is_file())

        # Verify claude received disabled auto-memory, pinned model, and Phase 0 output.
        cap = json.loads(captured_args.read_text(encoding="utf-8"))
        self.assertEqual(cap["disable_auto_mem"], "1")
        self.assertIn("--model", cap["argv"])
        model_idx = cap["argv"].index("--model")
        self.assertEqual(cap["argv"][model_idx + 1], "opus")
        prompt_idx = cap["argv"].index("-p")
        self.assertIn("RECONCILED_ITEMS=2", cap["argv"][prompt_idx + 1])

        # Phase 4 deterministically rebuilt STM and journal L2 indexes.
        self.assertTrue((root / "short-term-memory" / "_index.md").is_file())
        self.assertTrue((root / "journal" / "_index.md").is_file())
        # Phase 5 wrote fallback dream log + heartbeat.
        today = dt.date.today().isoformat()
        self.assertTrue((root / "logs" / f"dream-{today}.md").is_file())
        self.assertTrue((root / "logs" / ".dream-heartbeat.json").is_file())

        # Second run inside 72h throttle window skips without invoking claude again.
        r_skip = self._run_paf_dream(
            "--dir",
            str(root),
            "--claude-bin",
            str(fake_claude),
            "--retry-delay-sec",
            "0",
            "--json",
        )
        self.assertEqual(r_skip.returncode, 0, r_skip.stdout + r_skip.stderr)
        self.assertEqual(json.loads(r_skip.stdout)["status"], "skipped_throttled")
        self.assertEqual(attempts_file.read_text(encoding="utf-8"), "2")

        # --force overrides throttle window and runs claude again.
        r_force = self._run_paf_dream(
            "--dir",
            str(root),
            "--claude-bin",
            str(fake_claude),
            "--retry-delay-sec",
            "0",
            "--force",
            "--json",
        )
        self.assertEqual(r_force.returncode, 0, r_force.stdout + r_force.stderr)
        self.assertEqual(attempts_file.read_text(encoding="utf-8"), "3")

    def test_missing_claude_and_persistent_api_error_fail_loud(self) -> None:
        root = self._make_instance(style="code", dream_cfg={"throttle_hours": 72})
        r_missing = self._run_paf_dream(
            "--dir",
            str(root),
            "--claude-bin",
            str(self.tmp / "nonexistent-claude-bin"),
        )
        self.assertEqual(r_missing.returncode, 1)
        self.assertIn("claude CLI not found", r_missing.stderr)
        hb_fail = json.loads((root / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_fail["status"], "failed")

        # Failed heartbeat must NOT activate throttle on the next run.
        always_err = write_executable(
            self.tmp / "err-claude",
            "#!/usr/bin/env python3\nprint('API Error: 529 overloaded')\n",
        )
        r_err = self._run_paf_dream(
            "--dir",
            str(root),
            "--claude-bin",
            str(always_err),
            "--max-attempts",
            "2",
            "--retry-delay-sec",
            "0",
        )
        self.assertEqual(r_err.returncode, 1)
        self.assertIn("FAILED after 2 attempt", r_err.stderr)
        hb_err = json.loads((root / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_err["status"], "failed")
        self.assertEqual(hb_err["attempts"], 2)

    def test_custom_dream_log_preserved_nonzero_reconcile_continues_and_legacy_throttle(self) -> None:
        # 1. Non-zero reconcile_cmd (e.g. missing .env credentials) is passed to prompt and does not abort dream,
        #    and a custom dream log written by the model turn is preserved verbatim.
        today = dt.date.today().isoformat()
        bad_reconcile = self.tmp / "bad_reconcile.py"
        bad_reconcile.write_text("import sys\nsys.stderr.write('.env not found\\n')\nsys.exit(2)\n", encoding="utf-8")
        custom_claude = write_executable(
            self.tmp / "custom-claude",
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            "import sys\n"
            "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
            "assert '.env not found' in prompt, prompt\n"
            f"log = Path('logs/dream-{today}.md')\n"
            "log.parent.mkdir(parents=True, exist_ok=True)\n"
            "log.write_text('# Custom Model Dream Log\\nKept intact.\\n', encoding='utf-8')\n"
            "print('OK')\n",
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
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        hb = json.loads(res.stdout)
        self.assertEqual(hb["reconcile_rc"], 2)
        self.assertEqual(
            (root / "logs" / f"dream-{today}.md").read_text(encoding="utf-8"),
            "# Custom Model Dream Log\nKept intact.\n",
        )

        # 2. Legacy instance with recent dream log and no heartbeat file yet still respects throttle_hours.
        (root / "logs" / ".dream-heartbeat.json").unlink()
        r_legacy = self._run_paf_dream(
            "--dir", str(root),
            "--claude-bin", str(custom_claude),
            "--json",
        )
        self.assertEqual(r_legacy.returncode, 0, r_legacy.stdout + r_legacy.stderr)
        skip_data = json.loads(r_legacy.stdout)
        self.assertEqual(skip_data["status"], "skipped_throttled")
        self.assertIn("legacy dream log", skip_data["reason"])


if __name__ == "__main__":
    unittest.main()
