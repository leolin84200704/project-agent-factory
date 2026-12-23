#!/usr/bin/env python3
"""Behavioral tests for tools/dream/compression_gate.py and dream_engine.py verification retries."""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOL_DIR = Path(__file__).resolve().parent
COMPRESSION_GATE_PY = TOOL_DIR / "compression_gate.py"
DREAM_ENGINE_PY = TOOL_DIR / "dream_engine.py"


def _load_mod(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cg = _load_mod("paf_test_compression_gate", COMPRESSION_GATE_PY)
dream_engine = _load_mod("paf_test_dream_engine_cg", DREAM_ENGINE_PY)


def write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


SAMPLE_JOURNAL = (
    "---\n"
    "date: 2026-12-01\n"
    "slug: billing-cutover\n"
    "topics: [billing, latency]\n"
    "related_tasks: [VP-19145]\n"
    "distilled: false\n"
    "---\n\n"
    "## Facts\n"
    "- Ticket VP-19145 shipped via PR #42 on 2026-12-01 saving $12,500 and cutting p99 by -18.5%.\n"
    "- Spec lives at https://docs.example.com/billing/cutover.\n"
    "- Background context padding: " + ("verbose operational narrative details " * 45) + "\n\n"
    "## Decisions\n"
    "- Keep `max_retry_budget` pinned in `RetryPolicy`.\n"
    "- Enable **shadow billing** before cutover.\n\n"
    "## Next\n"
    "- Watch canary metrics.\n\n"
    "## Refs\n"
    "- PR #42\n"
)


class TestCompressionGate(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dream-cg-test-"))
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("PAF_AGY_LOCK", "PAF_ENV_FILE", "PAF_GEMINI_KEY_FILE")
        }
        os.environ["PAF_AGY_LOCK"] = str(self.tmp / "agy.lock")
        os.environ["PAF_ENV_FILE"] = str(self.tmp / "nonexistent-paf-env")
        os.environ["PAF_GEMINI_KEY_FILE"] = str(self.tmp / "nonexistent-gemini.key")
        self._zsh_patcher = mock.patch.object(cg, "_lookup_env_key_from_zsh", return_value="")
        self._zsh_patcher.start()
        self._zsh_patch_active = True

    def _disable_zsh_isolation(self) -> None:
        if self._zsh_patch_active:
            self._zsh_patcher.stop()
            self._zsh_patch_active = False

    def tearDown(self) -> None:
        self._disable_zsh_isolation()
        for k, prev in self._saved_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_instance(self, *, dream_cfg: dict | None = None) -> Path:
        root = self.tmp / "agent"
        if root.exists():
            shutil.rmtree(root)
        (root / ".agent-factory").mkdir(parents=True)
        cfg: dict = {
            "instance": "demo-dream",
            "profile": "engineering",
            "index_style": "code",
            "build_journal_index": True,
        }
        if dream_cfg is not None:
            cfg["dream"] = dream_cfg
        (root / ".agent-factory" / "instance.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        (root / "storage" / "short_term_memory").mkdir(parents=True)
        (root / "long-term-memory").mkdir(parents=True)
        (root / "archive").mkdir(parents=True)
        (root / "journal").mkdir(parents=True)
        (root / "long-term-memory" / "rules.md").write_text(
            "---\nid: rules\ntype: ltm\nupdated: 2026-12-01\nsummary: Core rules\n---\n\n# Rules\n",
            encoding="utf-8",
        )
        (root / "journal" / "2026-12-01-billing-cutover.md").write_text(SAMPLE_JOURNAL, encoding="utf-8")
        return root

    def test_extract_hard_entities_and_selection(self) -> None:
        entities = cg.extract_hard_entities(SAMPLE_JOURNAL)
        expected = {
            "VP-19145",
            "PR #42",
            "2026-12-01",
            "$12,500",
            "-18.5%",
            "https://docs.example.com/billing/cutover",
            "max_retry_budget",
            "RetryPolicy",
            "shadow billing",
        }
        self.assertTrue(expected.issubset(entities), f"missing {expected - entities}")

        root = self._make_instance()
        # Add a fresh isolated journal (not selected) and two fresh journals sharing a task (both selected).
        (root / "journal" / "2026-12-20-fresh-solo.md").write_text(
            "---\ndate: 2026-12-20\nslug: fresh-solo\nrelated_tasks: [VP-1]\ndistilled: false\n---\n",
            encoding="utf-8",
        )
        (root / "journal" / "2026-12-19-shared-a.md").write_text(
            "---\ndate: 2026-12-19\nslug: shared-a\nrelated_tasks: [VP-2]\ndistilled: false\n---\n",
            encoding="utf-8",
        )
        (root / "journal" / "2026-12-20-shared-b.md").write_text(
            "---\ndate: 2026-12-20\nslug: shared-b\nrelated_tasks: [VP-2]\ndistilled: false\n---\n",
            encoding="utf-8",
        )
        (root / "journal" / "2026-11-01-already-done.md").write_text(
            "---\ndate: 2026-11-01\nslug: already-done\nrelated_tasks: [VP-3]\ndistilled: true\n---\n",
            encoding="utf-8",
        )
        selected = [p.name for p in cg.select_journals_for_distillation(root, today=dt.date(2026, 12, 21))]
        self.assertEqual(
            selected,
            [
                "2026-12-01-billing-cutover.md",
                "2026-12-19-shared-a.md",
                "2026-12-20-shared-b.md",
            ],
        )

    def test_gate_ratio_entity_recall_git_pointer_and_bitemporal_validation(self) -> None:
        j_rel = "journal/2026-12-01-billing-cutover.md"
        base_ltm = "---\nid: rules\ntype: ltm\nupdated: 2026-12-01\nsummary: Core\n---\n\n# Rules\n"
        before = {j_rel: SAMPLE_JOURNAL, "long-term-memory/rules.md": base_ltm}

        # 1. Concise lossless distillation using active LTM + archive/_index.md git-pointer passes <= 25%.
        after_good = {
            "long-term-memory/rules.md": base_ltm
            + "- VP-19145 (PR #42, 2026-12-01): `max_retry_budget` in `RetryPolicy`, **shadow billing** ($12,500, -18.5%).\n",
            "archive/_index.md": (
                "| Date | Entry | Refs | Git Pointer |\n"
                "| 2026-12-01 | billing-cutover | https://docs.example.com/billing/cutover | "
                "git show a1b2c3d:journal/2026-12-01-billing-cutover.md |\n"
            ),
        }
        res_ok = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before, after_good, max_retention_ratio=0.25)
        self.assertTrue(res_ok.passed, res_ok.reasons)
        self.assertLessEqual(res_ok.retention_ratio, 0.25)
        self.assertEqual(res_ok.missing_entities, [])

        # 2. Archive entry without valid `git show <sha>:journal/...` pointer cannot satisfy recall.
        after_no_ptr = {
            "long-term-memory/rules.md": after_good["long-term-memory/rules.md"],
            "archive/_index.md": "| 2026-12-01 | billing-cutover | https://docs.example.com/billing/cutover | none |\n",
        }
        res_no_ptr = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before, after_no_ptr)
        self.assertFalse(res_no_ptr.passed)
        self.assertIn("https://docs.example.com/billing/cutover", res_no_ptr.missing_entities)

        # 3. Missing hard entity rejected — even when that entity exists in an unrelated untouched file.
        before_with_unrelated = {
            **before,
            "long-term-memory/unrelated-old.md": "# Unrelated\n- Mentions $12,500 from an old budget.\n",
        }
        after_missing = {
            "long-term-memory/unrelated-old.md": before_with_unrelated["long-term-memory/unrelated-old.md"],
            "long-term-memory/rules.md": base_ltm
            + "- VP-19145 (PR #42, 2026-12-01): `max_retry_budget` in `RetryPolicy`, **shadow billing** (-18.5%).\n",
            "archive/_index.md": (
                "| 2026-12-01 | billing-cutover | https://docs.example.com/billing/cutover | "
                "git show a1b2c3d:journal/2026-12-01-billing-cutover.md |\n"
            ),
        }
        res_miss = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before_with_unrelated, after_missing)
        self.assertFalse(res_miss.passed)
        self.assertIn("$12,500", res_miss.missing_entities)

        # 3b. Archive git pointer referencing a different unrelated journal cannot satisfy recall.
        after_wrong_ptr = {
            "long-term-memory/rules.md": after_good["long-term-memory/rules.md"],
            "archive/_index.md": (
                "| 2026-10-01 | other | https://docs.example.com/billing/cutover | "
                "git show deadbee:journal/2026-10-01-other.md |\n"
            ),
        }
        res_wrong_ptr = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before, after_wrong_ptr)
        self.assertFalse(res_wrong_ptr.passed)
        self.assertIn("https://docs.example.com/billing/cutover", res_wrong_ptr.missing_entities)

        # 4. Bloated distillation > 25% ratio rejected even with 100% recall.
        after_bloat = {
            "long-term-memory/rules.md": after_good["long-term-memory/rules.md"] + ("extra bloat line\n" * 40),
            "archive/_index.md": after_good["archive/_index.md"],
        }
        res_bloat = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before, after_bloat, max_retention_ratio=0.25)
        self.assertFalse(res_bloat.passed)
        self.assertGreater(res_bloat.retention_ratio, 0.25)
        self.assertTrue(any("retention ratio" in r for r in res_bloat.reasons))

        # 5. Bi-temporal inversion (`valid_until < valid_from`) in modified frontmatter rejected.
        after_bad_dates = {
            "long-term-memory/rules.md": (
                "---\nid: rules\ntype: ltm\nupdated: 2026-12-01\nvalid_from: 2026-12-20\nvalid_until: 2026-12-01\n"
                "summary: Core\n---\n\n# Rules\n"
                "- VP-19145 (PR #42, 2026-12-01): `max_retry_budget` in `RetryPolicy`, **shadow billing** ($12,500, -18.5%).\n"
            ),
            "archive/_index.md": after_good["archive/_index.md"],
        }
        res_bt = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before, after_bad_dates)
        self.assertFalse(res_bt.passed)
        self.assertTrue(res_bt.bitemporal_errors)

    def test_peer_model_env_sanitization_opposite_family_and_fail_closed(self) -> None:
        root = self._make_instance()
        dummy_gate = cg.GateResult(True, 2000, 300, 0.15, 0.25, ["VP-19145"], [], [], [])
        env_capture = self.tmp / "peer-env.json"

        # 1. Dream ran on claude -> peer verifier selects gemini (agy) and scrubs conversation env vars.
        fake_agy = write_executable(
            self.tmp / "fake-agy",
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            f"Path({str(env_capture)!r}).write_text(json.dumps({{\n"
            "    'agy_cid': os.environ.get('AGY_CONVERSATION_ID'),\n"
            "    'anti_cid': os.environ.get('ANTIGRAVITY_CONVERSATION_ID'),\n"
            "    'anti_ls': os.environ.get('ANTIGRAVITY_LS_ADDRESS'),\n"
            "    'argv': sys.argv[1:],\n"
            "    'cwd': os.getcwd(),\n"
            "}), encoding='utf-8')\n"
            "print(json.dumps({'structured_output': {\n"
            "    'verdict': 'approve', 'missing_invariants': [], 'distortions': [], 'reason': 'Lossless and concise.'\n"
            "}}))\n",
        )
        with mock.patch.dict(
            os.environ,
            {
                "AGY_CONVERSATION_ID": "leak-1",
                "ANTIGRAVITY_CONVERSATION_ID": "leak-2",
                "ANTIGRAVITY_LS_ADDRESS": "localhost:50705",
            },
        ):
            v_ok = cg.verify_dream_with_peer_model(
                root,
                diff_text="+VP-19145",
                hard_entities=["VP-19145"],
                gate_result=dummy_gate,
                dream_runner="claude",
                peer_bin=str(fake_agy),
            )
        self.assertTrue(v_ok.approved)
        self.assertEqual(v_ok.peer_family, "gemini")
        cap = json.loads(env_capture.read_text(encoding="utf-8"))
        self.assertIsNone(cap["agy_cid"])
        self.assertIsNone(cap["anti_cid"])
        self.assertIsNone(cap["anti_ls"])
        agy_argv = cap["argv"]
        self.assertIn("--sandbox", agy_argv)
        self.assertIn("--disable-slash-commands", agy_argv)
        self.assertIn("--settings", agy_argv)
        agy_settings = json.loads(agy_argv[agy_argv.index("--settings") + 1])
        deny_list = agy_settings.get("permissions", {}).get("deny", [])
        self.assertTrue(any("consensus.key)" in r for r in deny_list), deny_list)
        self.assertTrue(any(".consensus.key.lock)" in r for r in deny_list), deny_list)
        self.assertNotEqual(Path(cap["cwd"]).resolve(), root.resolve())

        # 2. Dream ran on agy -> peer verifier selects claude with strict toolless confinement flags.
        claude_argv_capture = self.tmp / "claude-peer-argv.json"
        fake_claude_peer = write_executable(
            self.tmp / "fake-claude-peer",
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            f"Path({str(claude_argv_capture)!r}).write_text(json.dumps({{\n"
            "    'argv': sys.argv[1:],\n"
            "    'cwd': os.getcwd(),\n"
            "}), encoding='utf-8')\n"
            "print(json.dumps({'result': json.dumps({\n"
            "    'verdict': 'reject', 'missing_invariants': ['VP-19145'], 'distortions': [], 'reason': 'Dropped ticket.'\n"
            "})}))\n",
        )
        v_rej = cg.verify_dream_with_peer_model(
            root,
            diff_text="-VP-19145",
            hard_entities=["VP-19145"],
            gate_result=dummy_gate,
            dream_runner="agy",
            peer_bin=str(fake_claude_peer),
            peer_model="haiku",
            peer_effort="low",
        )
        self.assertFalse(v_rej.approved)
        self.assertEqual(v_rej.peer_family, "claude")
        self.assertEqual(v_rej.missing_invariants, ["VP-19145"])
        claude_cap = json.loads(claude_argv_capture.read_text(encoding="utf-8"))
        c_argv = claude_cap["argv"]
        self.assertEqual(c_argv[c_argv.index("--tools") + 1], "")
        self.assertEqual(c_argv[c_argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(c_argv[c_argv.index("--setting-sources") + 1], "user")
        self.assertIn("--disable-slash-commands", c_argv)
        self.assertIn("--strict-mcp-config", c_argv)
        self.assertEqual(c_argv[c_argv.index("--max-turns") + 1], "4")
        self.assertEqual(c_argv[c_argv.index("--model") + 1], "haiku")
        self.assertEqual(c_argv[c_argv.index("--effort") + 1], "low")
        self.assertNotEqual(Path(claude_cap["cwd"]).resolve(), root.resolve())

        # 3. Malformed JSON or contradictory approve-with-distortions fails closed.
        bad_json_peer = write_executable(self.tmp / "bad-peer", "#!/usr/bin/env python3\nprint('not-json')\n")
        v_bad = cg.verify_dream_with_peer_model(
            root, diff_text="x", hard_entities=[], gate_result=dummy_gate, peer_bin=str(bad_json_peer)
        )
        self.assertFalse(v_bad.approved)

        contra_peer = write_executable(
            self.tmp / "contra-peer",
            "#!/usr/bin/env python3\nimport json\n"
            "print(json.dumps({'verdict': 'approve', 'missing_invariants': [], 'distortions': ['shifted date'], 'reason': 'ok'}))\n",
        )
        v_contra = cg.verify_dream_with_peer_model(
            root, diff_text="x", hard_entities=[], gate_result=dummy_gate, peer_bin=str(contra_peer)
        )
        self.assertFalse(v_contra.approved)

    def test_dream_engine_retry_recovers_and_exhausted_retries_fail_closed(self) -> None:
        # 1. Retry loop recovers on attempt 2 after receiving exact failure reasons in prompt.
        root = self._make_instance(dream_cfg={"max_retention_ratio": 0.25, "max_compress_retries": 2})
        turn_file = self.tmp / "turns.txt"
        prompts_file = self.tmp / "prompts.json"
        recovering_claude = write_executable(
            self.tmp / "recovering-claude",
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            f"tf = Path({str(turn_file)!r})\n"
            f"pf = Path({str(prompts_file)!r})\n"
            "n = int(tf.read_text()) + 1 if tf.exists() else 1\n"
            "tf.write_text(str(n))\n"
            "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
            "seen = json.loads(pf.read_text()) if pf.exists() else []\n"
            "seen.append(prompt)\n"
            "pf.write_text(json.dumps(seen))\n"
            "j = Path('journal/2026-12-01-billing-cutover.md')\n"
            "if j.exists():\n"
            "    j.unlink()\n"
            "if n == 1:\n"
            "    Path('long-term-memory/rules.md').write_text(\n"
            "        '---\\nid: rules\\ntype: ltm\\nupdated: 2026-12-01\\nsummary: Core\\n---\\n\\n# Rules\\n- VP-19145 only\\n'\n"
            "    )\n"
            "else:\n"
            "    Path('long-term-memory/rules.md').write_text(\n"
            "        '---\\nid: rules\\ntype: ltm\\nupdated: 2026-12-01\\nsummary: Core\\n---\\n\\n# Rules\\n'\n"
            "        '- VP-19145 (PR #42, 2026-12-01): `max_retry_budget` in `RetryPolicy`, **shadow billing** ($12,500, -18.5%).\\n'\n"
            "    )\n"
            "    Path('archive/_index.md').write_text(\n"
            "        '| 2026-12-01 | billing-cutover | https://docs.example.com/billing/cutover | '\n"
            "        'git show a1b2c3d:journal/2026-12-01-billing-cutover.md |\\n'\n"
            "    )\n"
            "print(json.dumps({'is_error': False, 'api_error_status': None, 'result': 'ok'}))\n",
        )
        approving_peer = write_executable(
            self.tmp / "approving-peer",
            "#!/usr/bin/env python3\nimport json\n"
            "print(json.dumps({'structured_output': {\n"
            "    'verdict': 'approve', 'missing_invariants': [], 'distortions': [], 'reason': 'Verified lossless.'\n"
            "}}))\n",
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = dream_engine.run_dream(
                root,
                claude_bin=str(recovering_claude),
                peer_bin=str(approving_peer),
                max_attempts=1,
                retry_delay_sec=0,
                skip_network_check=True,
                notify=False,
                as_json=True,
            )
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual(int(turn_file.read_text()), 2)
        seen_prompts = json.loads(prompts_file.read_text())
        self.assertIn("hard-entity recall < 100%", seen_prompts[1])
        hb_ok = json.loads(buf.getvalue())
        self.assertEqual(hb_ok["status"], "ok")
        self.assertTrue(hb_ok["compression_gate"]["passed"])
        self.assertTrue(hb_ok["peer_verdict"]["approved"])

        # 2. Persistent peer rejection exhausts max_compress_retries=2, logs failure, and notifies.
        root2 = self._make_instance(dream_cfg={"max_retention_ratio": 0.25, "max_compress_retries": 2})
        turn_file2 = self.tmp / "turns2.txt"
        good_writer = write_executable(
            self.tmp / "good-writer",
            "#!/usr/bin/env python3\n"
            "import json\n"
            "from pathlib import Path\n"
            f"tf = Path({str(turn_file2)!r})\n"
            "n = int(tf.read_text()) + 1 if tf.exists() else 1\n"
            "tf.write_text(str(n))\n"
            "j = Path('journal/2026-12-01-billing-cutover.md')\n"
            "if j.exists():\n"
            "    j.unlink()\n"
            "Path('long-term-memory/rules.md').write_text(\n"
            "    '---\\nid: rules\\ntype: ltm\\nupdated: 2026-12-01\\nsummary: Core\\n---\\n\\n# Rules\\n'\n"
            "    '- VP-19145 (PR #42, 2026-12-01): `max_retry_budget` in `RetryPolicy`, **shadow billing** ($12,500, -18.5%).\\n'\n"
            ")\n"
            "Path('archive/_index.md').write_text(\n"
            "    '| 2026-12-01 | billing-cutover | https://docs.example.com/billing/cutover | '\n"
            "    'git show a1b2c3d:journal/2026-12-01-billing-cutover.md |\\n'\n"
            ")\n"
            "print(json.dumps({'is_error': False, 'api_error_status': None, 'result': 'ok'}))\n",
        )
        rejecting_peer = write_executable(
            self.tmp / "rejecting-peer",
            "#!/usr/bin/env python3\nimport json\n"
            "print(json.dumps({'structured_output': {\n"
            "    'verdict': 'reject', 'missing_invariants': [], 'distortions': ['misstated canary'], 'reason': 'Distorted fact.'\n"
            "}}))\n",
        )
        with (
            mock.patch.object(dream_engine, "_notify_failure") as mock_notify,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc2 = dream_engine.run_dream(
                root2,
                claude_bin=str(good_writer),
                peer_bin=str(rejecting_peer),
                max_attempts=1,
                retry_delay_sec=0,
                skip_network_check=True,
                notify=True,
            )
        self.assertEqual(rc2, 1)
        # Initial attempt + 2 retries = 3 turns total.
        self.assertEqual(int(turn_file2.read_text()), 3)
        today_log = root2 / "logs" / f"dream-{dt.date.today().isoformat()}.md"
        self.assertTrue(today_log.is_file())
        self.assertIn("Compression / Dual-Model Verification Failure", today_log.read_text(encoding="utf-8"))
        self.assertIn("Distorted fact.", today_log.read_text(encoding="utf-8"))
        hb_fail = json.loads((root2 / "logs" / ".dream-heartbeat.json").read_text(encoding="utf-8"))
        self.assertEqual(hb_fail["status"], "failed")
        mock_notify.assert_called_once()

    def test_agy_peer_slot_serialization_and_timeout_fail_closed(self) -> None:
        root = self._make_instance()
        dummy_gate = cg.GateResult(True, 2000, 300, 0.15, 0.25, ["VP-19145"], [], [], [])
        lock_path = self.tmp / "slot-test.lock"
        event_log = self.tmp / "slot-events.log"
        invoked_marker = self.tmp / "should-not-run.flag"

        fake_agy = write_executable(
            self.tmp / "slot-fake-agy",
            "#!/usr/bin/env python3\n"
            "import json\n"
            "from pathlib import Path\n"
            f"with open({str(event_log)!r}, 'a', encoding='utf-8') as fh:\n"
            "    fh.write('peer_start\\n')\n"
            "print(json.dumps({'structured_output': {\n"
            "    'verdict': 'approve', 'missing_invariants': [], 'distortions': [], 'reason': 'ok'\n"
            "}}))\n",
        )
        marker_agy = write_executable(
            self.tmp / "marker-fake-agy",
            "#!/usr/bin/env python3\n"
            "import json\n"
            "from pathlib import Path\n"
            f"Path({str(invoked_marker)!r}).write_text('ran', encoding='utf-8')\n"
            "print(json.dumps({'structured_output': {\n"
            "    'verdict': 'approve', 'missing_invariants': [], 'distortions': [], 'reason': 'ok'\n"
            "}}))\n",
        )

        pw = cg._watcher()
        with (
            mock.patch.dict(os.environ, {"PAF_AGY_LOCK": str(lock_path)}),
            mock.patch.object(pw, "AGY_QUEUE_POLL_SEC", 0.05),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            acquired = threading.Event()

            def hold_lock(duration: float, record: bool) -> None:
                with open(lock_path, "a+", encoding="utf-8") as fh:
                    fcntl.flock(fh, fcntl.LOCK_EX)
                    try:
                        if record:
                            with open(event_log, "a", encoding="utf-8") as ef:
                                ef.write("holder_start\n")
                        acquired.set()
                        time.sleep(duration)
                        if record:
                            with open(event_log, "a", encoding="utf-8") as ef:
                                ef.write("holder_end\n")
                    finally:
                        fcntl.flock(fh, fcntl.LOCK_UN)

            t1 = threading.Thread(target=hold_lock, args=(0.5, True))
            t1.start()
            self.assertTrue(acquired.wait(timeout=2.0))
            v_wait = cg.verify_dream_with_peer_model(
                root,
                diff_text="+VP-19145",
                hard_entities=["VP-19145"],
                gate_result=dummy_gate,
                dream_runner="claude",
                peer_bin=str(fake_agy),
                slot_max_wait_sec=5.0,
            )
            t1.join(timeout=3.0)
            self.assertTrue(v_wait.approved, v_wait.reason)
            self.assertEqual(
                event_log.read_text(encoding="utf-8").splitlines(),
                ["holder_start", "holder_end", "peer_start"],
            )

            acquired.clear()
            t2 = threading.Thread(target=hold_lock, args=(0.8, False))
            t2.start()
            self.assertTrue(acquired.wait(timeout=2.0))
            v_timeout = cg.verify_dream_with_peer_model(
                root,
                diff_text="+VP-19145",
                hard_entities=["VP-19145"],
                gate_result=dummy_gate,
                dream_runner="claude",
                peer_bin=str(marker_agy),
                slot_max_wait_sec=0.2,
            )
            self.assertFalse(v_timeout.approved)
            self.assertEqual(v_timeout.verdict, "reject")
            self.assertIn("slot unavailable", v_timeout.reason)
            self.assertIn("agy queue", v_timeout.reason)
            self.assertFalse(invoked_marker.exists())
            t2.join(timeout=3.0)

            v_after = cg.verify_dream_with_peer_model(
                root,
                diff_text="+VP-19145",
                hard_entities=["VP-19145"],
                gate_result=dummy_gate,
                dream_runner="claude",
                peer_bin=str(marker_agy),
                slot_max_wait_sec=1.0,
            )
            self.assertTrue(v_after.approved, v_after.reason)
            self.assertTrue(invoked_marker.exists())

            observed_waits: list[float | None] = []
            real_slot = pw._agy_slot

            @contextlib.contextmanager
            def spy_slot(max_wait_sec: float | None = None):
                observed_waits.append(max_wait_sec)
                with real_slot(max_wait_sec=max_wait_sec):
                    yield

            with mock.patch.object(pw, "_agy_slot", side_effect=spy_slot):
                v_default = cg.verify_dream_with_peer_model(
                    root,
                    diff_text="+VP-19145",
                    hard_entities=["VP-19145"],
                    gate_result=dummy_gate,
                    dream_runner="claude",
                    peer_bin=str(marker_agy),
                    timeout_sec=300,
                )
            self.assertTrue(v_default.approved, v_default.reason)
            self.assertEqual(observed_waits, [cg.DEFAULT_PEER_SLOT_MAX_WAIT_SEC])
            self.assertGreaterEqual(observed_waits[0], 1400)

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_bad = dream_engine.run_dream(root, dream_runner="agy", notify=False)
        self.assertEqual(rc_bad, 1)
        self.assertIn("conflicts with default claude runner binary", err_buf.getvalue())

    def test_base_prompt_reconciles_archive_index_active_bytes_vs_archive_journal(self) -> None:
        root = self._make_instance()
        cfg = dream_engine.load_dream_config(root)
        prompt = dream_engine.compose_prompt(
            root,
            cfg,
            today=dt.date(2026, 12, 22),
            last_dream_date="2026-12-19",
            phase0_summary="ok",
            distillation_candidates=["journal/2026-12-01-billing-cutover.md"],
        )
        self.assertIn("archive/_index.md", prompt)
        self.assertIn("archive/journal/*.md", prompt)
        self.assertIn("count toward active net bytes", prompt)

        j_rel = "journal/2026-12-01-billing-cutover.md"
        base_ltm = "---\nid: rules\ntype: ltm\nupdated: 2026-12-01\nsummary: Core\n---\n\n# Rules\n"
        before = {j_rel: SAMPLE_JOURNAL, "long-term-memory/rules.md": base_ltm}

        # Moving raw journal body into archive/journal/ adds 0 active bytes, while archive/_index.md counts.
        after_with_archived_journal = {
            "archive/journal/2026-12-01-billing-cutover.md": SAMPLE_JOURNAL,
            "long-term-memory/rules.md": base_ltm
            + "- VP-19145 (PR #42, 2026-12-01): `max_retry_budget` in `RetryPolicy`, **shadow billing** ($12,500, -18.5%).\n",
            "archive/_index.md": (
                "| 2026-12-01 | billing-cutover | https://docs.example.com/billing/cutover | "
                "git show a1b2c3d:journal/2026-12-01-billing-cutover.md |\n"
            ),
        }
        res_clean = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before, after_with_archived_journal)
        self.assertTrue(res_clean.passed, res_clean.reasons)

        # Bloating archive/_index.md itself exceeds active_net_bytes retention ceiling.
        after_bloated_archive_index = {
            **after_with_archived_journal,
            "archive/_index.md": after_with_archived_journal["archive/_index.md"] + ("| padding row |\n" * 60),
        }
        res_bloated = cg.evaluate_compression_gate({j_rel: SAMPLE_JOURNAL}, before, after_bloated_archive_index)
        self.assertFalse(res_bloated.passed)
        self.assertTrue(any("retention ratio" in r for r in res_bloated.reasons))

    def test_sanitized_peer_env_hydrates_gemini_api_key_without_leaking(self) -> None:
        self._disable_zsh_isolation()
        root = self._make_instance()
        dummy_gate = cg.GateResult(True, 2000, 300, 0.15, 0.25, ["VP-19145"], [], [], [])
        fake_home = self.tmp / "fake-home"
        paf_cfg_dir = fake_home / ".config" / "paf"
        paf_cfg_dir.mkdir(parents=True)
        env_file = paf_cfg_dir / "env"
        pwn_marker = self.tmp / "should-not-execute.flag"
        env_file.write_text(
            "# comment line\n"
            f"UNRELATED=$(touch {pwn_marker})\n"
            'export GEMINI_API_KEY="test-env-file-gemini-token"\n',
            encoding="utf-8",
        )
        absent_key = self.tmp / "absent-gemini.key"

        # (a) When GEMINI_API_KEY is already in env, neither env file nor zsh lookup runs.
        with (
            mock.patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "already-in-env-token", "PAF_GEMINI_KEY_FILE": str(absent_key)},
                clear=False,
            ),
            mock.patch.object(cg, "_parse_env_file_key") as m_file,
            mock.patch.object(cg, "_lookup_env_key_from_zsh") as m_zsh,
        ):
            env_present = cg._sanitized_peer_env("gemini")
            self.assertEqual(env_present.get("GEMINI_API_KEY"), "already-in-env-token")
            m_file.assert_not_called()
            m_zsh.assert_not_called()

        # (b) When missing from env, ~/.config/paf/env hydrates it without executing shell syntax or zsh.
        clean_base = {
            k: v for k, v in os.environ.items()
            if k not in ("GEMINI_API_KEY", "PAF_ENV_FILE", "PAF_GEMINI_KEY_FILE")
        }
        clean_base["PAF_GEMINI_KEY_FILE"] = str(absent_key)
        with (
            mock.patch.dict(os.environ, clean_base, clear=True),
            mock.patch.object(cg.Path, "home", return_value=fake_home),
            mock.patch.object(cg, "_lookup_env_key_from_zsh") as m_zsh,
        ):
            env_from_file = cg._sanitized_peer_env("gemini")
            self.assertEqual(env_from_file.get("GEMINI_API_KEY"), "test-env-file-gemini-token")
            self.assertFalse(pwn_marker.exists())
            m_zsh.assert_not_called()

            # Claude peer never hydrates or retains GEMINI_API_KEY.
            env_for_claude = cg._sanitized_peer_env("claude")
            self.assertIsNone(env_for_claude.get("GEMINI_API_KEY"))

        # (c) When absent from env and env file, bounded zsh lookup hydrates via sentinel markers only.
        env_file.unlink()
        zsh_secret = "test-zsh-hydrated-gemini-token"

        def _fake_zsh_run(cmd, **kwargs):
            self.assertEqual(cmd[0], "/bin/zsh")
            self.assertEqual(cmd[1], "-ic")
            self.assertEqual(kwargs.get("timeout"), cg.DEFAULT_ENV_LOOKUP_TIMEOUT_SEC)
            self.assertEqual(kwargs.get("stdin"), cg.subprocess.DEVNULL)
            self.assertIs(kwargs.get("text"), False)
            marker = cmd[2].split("__PAF_ENV_")[1].split("__")[0]
            full_marker = f"__PAF_ENV_{marker}__"
            noisy_stdout = b"\xff\xfezshrc banner noise\n" + f"{full_marker}{zsh_secret}{full_marker}\n".encode("utf-8")
            return cg.subprocess.CompletedProcess(cmd, 0, stdout=noisy_stdout, stderr=b"")

        with (
            mock.patch.dict(os.environ, clean_base, clear=True),
            mock.patch.object(cg.Path, "home", return_value=fake_home),
            mock.patch.object(cg.os.path, "isfile", return_value=True),
            mock.patch.object(cg.os, "access", return_value=True),
            mock.patch.object(cg.subprocess, "run", side_effect=_fake_zsh_run),
        ):
            env_from_zsh = cg._sanitized_peer_env("gemini")
            self.assertEqual(env_from_zsh.get("GEMINI_API_KEY"), zsh_secret)

        # Single banner line without marker and non-UTF-8 stdout without marker both fail closed to "".
        for raw_out in (b"Welcome to zsh banner\n", b"\xff\xfe\x80invalid-utf8\n"):
            with (
                mock.patch.object(cg.os.path, "isfile", return_value=True),
                mock.patch.object(cg.os, "access", return_value=True),
                mock.patch.object(
                    cg.subprocess,
                    "run",
                    return_value=cg.subprocess.CompletedProcess(["/bin/zsh"], 0, stdout=raw_out, stderr=b""),
                ),
            ):
                self.assertEqual(cg._lookup_env_key_from_zsh("GEMINI_API_KEY"), "")

        # Timeout or invalid key name during zsh fallback degrades safely to unset without raising.
        with (
            mock.patch.dict(os.environ, clean_base, clear=True),
            mock.patch.object(cg.Path, "home", return_value=fake_home),
            mock.patch.object(cg.os.path, "isfile", return_value=True),
            mock.patch.object(cg.os, "access", return_value=True),
            mock.patch.object(
                cg.subprocess, "run", side_effect=cg.subprocess.TimeoutExpired("/bin/zsh", 5)
            ),
        ):
            env_timeout = cg._sanitized_peer_env("gemini")
            self.assertNotIn("GEMINI_API_KEY", env_timeout)
        self.assertEqual(cg._lookup_env_key_from_zsh("BAD;NAME"), "")

        # Verify crashing peer subprocess receives hydrated key in memory and error reason redacts it.
        leaking_agy = write_executable(
            self.tmp / "leaking-agy",
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "k = os.environ.get('GEMINI_API_KEY', '')\n"
            "sys.stderr.write(f'auth error while using key={k}\\n')\n"
            "sys.exit(1)\n",
        )
        with (
            mock.patch.dict(os.environ, clean_base, clear=True),
            mock.patch.object(cg.Path, "home", return_value=fake_home),
            mock.patch.object(cg, "_lookup_env_key_from_zsh", return_value=zsh_secret),
        ):
            verdict = cg.verify_dream_with_peer_model(
                root,
                diff_text="+VP-19145",
                hard_entities=["VP-19145"],
                gate_result=dummy_gate,
                dream_runner="claude",
                peer_bin=str(leaking_agy),
            )
        self.assertFalse(verdict.approved)
        self.assertNotIn(zsh_secret, verdict.reason)
        self.assertIn("[REDACTED]", verdict.reason)

        # Verify exit-0 JSON verdict redacts hydrated key from reason, missing_invariants, and distortions.
        for raw_verdict in ("reject", "approve"):
            json_leaking_agy = write_executable(
                self.tmp / f"json-leaking-agy-{raw_verdict}",
                "#!/usr/bin/env python3\n"
                "import json, os\n"
                "k = os.environ.get('GEMINI_API_KEY', '')\n"
                f"print(json.dumps({{'structured_output': {{"
                f"'verdict': {raw_verdict!r}, "
                "'missing_invariants': [f'dropped token {k}'], "
                "'distortions': [f'distorted {k}'], "
                "'reason': f'saw {k} in diff'"
                "}}))\n",
            )
            with (
                mock.patch.dict(os.environ, clean_base, clear=True),
                mock.patch.object(cg.Path, "home", return_value=fake_home),
                mock.patch.object(cg, "_lookup_env_key_from_zsh", return_value=zsh_secret),
            ):
                v_json = cg.verify_dream_with_peer_model(
                    root,
                    diff_text="+VP-19145",
                    hard_entities=["VP-19145"],
                    gate_result=dummy_gate,
                    dream_runner="claude",
                    peer_bin=str(json_leaking_agy),
                )
            self.assertFalse(v_json.approved)
            serialized = json.dumps(v_json.to_dict())
            self.assertNotIn(zsh_secret, serialized)
            self.assertIn("[REDACTED]", v_json.reason)
            self.assertEqual(v_json.missing_invariants, ["dropped token [REDACTED]"])
            self.assertEqual(v_json.distortions, ["distorted [REDACTED]"])

    def test_real_zsh_zdotdir_hydration(self) -> None:
        self._disable_zsh_isolation()
        if not (os.path.isfile("/bin/zsh") and os.access("/bin/zsh", os.X_OK)):
            self.skipTest("/bin/zsh not available on this host")

        zdotdir = self.tmp / "zdotdir"
        zdotdir.mkdir()
        (zdotdir / ".zshrc").write_text(
            "echo 'noisy startup banner line 1'\n"
            "printf '\\377\\376non-utf8-banner\\n'\n"
            'export GEMINI_API_KEY="real-zsh-zdotdir-token-99"\n',
            encoding="utf-8",
        )
        base_env = {
            "HOME": str(zdotdir),
            "ZDOTDIR": str(zdotdir),
            "PATH": "/usr/bin:/bin",
            "PAF_ENV_FILE": str(self.tmp / "nonexistent-env"),
            "PAF_GEMINI_KEY_FILE": str(self.tmp / "nonexistent-key"),
        }
        with mock.patch.dict(os.environ, base_env, clear=True):
            env_hydrated = cg._sanitized_peer_env("gemini")
            self.assertEqual(env_hydrated.get("GEMINI_API_KEY"), "real-zsh-zdotdir-token-99")
            env_claude = cg._sanitized_peer_env("claude")
            self.assertNotIn("GEMINI_API_KEY", env_claude)

        # Real zsh with banner-only .zshrc (no GEMINI_API_KEY exported) must remain unset.
        (zdotdir / ".zshrc").write_text("echo 'only banner no key'\n", encoding="utf-8")
        with mock.patch.dict(os.environ, base_env, clear=True):
            env_unset = cg._sanitized_peer_env("gemini")
            self.assertNotIn("GEMINI_API_KEY", env_unset)


if __name__ == "__main__":
    unittest.main()
