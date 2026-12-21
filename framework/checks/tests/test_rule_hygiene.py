#!/usr/bin/env python3
"""Behavioral tests for framework/checks/rule_hygiene.py."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "rule_hygiene.py"
GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)


def clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    return env


class TestRuleHygiene(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rule-hygiene-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _init_repo(self, contract: dict, files: dict[str, str]) -> Path:
        repo = self.tmp / "repo"
        if repo.exists():
            shutil.rmtree(repo)
        repo.mkdir(parents=True)
        (repo / ".agent-verify.json").write_text(json.dumps(contract), encoding="utf-8")
        for rel, body in files.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=repo, env=clean_env(), check=True)
        subprocess.run(["git", "add", "-A"], cwd=repo, env=clean_env(), check=True)
        return repo

    def _run(self, repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECK), "--repo", str(repo), *extra],
            capture_output=True,
            text=True,
            env=clean_env(),
            check=False,
        )

    def test_enforces_ceilings_bullets_enforced_by_narratives_and_forbidden_paths(self) -> None:
        base_contract = {
            "zone": "autonomous",
            "rule_hygiene": {
                "max_total_md_bytes": 500,
                "forbidden_paths": ["legacy/old.md"],
                "file_limits": {
                    "RULES.md": {
                        "max_bytes": 300,
                        "max_bullet_chars": 80,
                        "enforced_by_max_chars": 50,
                        "forbid_incident_narratives": True,
                        "max_section_bytes": 200,
                    }
                },
            },
        }
        good_rules = (
            "---\ntitle: rules\n---\n"
            "# Rules\n\n## Core\n"
            "- **Check live state** - Verify L4 before answering.\n"
            "- **No secrets** - enforced-by: `dune_lint`\n"
        )
        repo = self._init_repo(base_contract, {"RULES.md": good_rules})
        r_ok = self._run(repo)
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

        # Forbidden legacy file rejected.
        (repo / "legacy").mkdir()
        (repo / "legacy" / "old.md").write_text("stale\n", encoding="utf-8")
        r_forb = self._run(repo)
        self.assertEqual(r_forb.returncode, 1)
        self.assertIn("forbidden legacy/duplicate file", r_forb.stdout)
        shutil.rmtree(repo / "legacy")

        # Over-long bullet rejected across `- `, `* `, and numbered list forms.
        for bad_item in ("- " + ("a" * 85), "* " + ("a" * 85), "1. " + ("a" * 85)):
            (repo / "RULES.md").write_text("## Core\n" + bad_item + "\n", encoding="utf-8")
            r_bul = self._run(repo)
            self.assertEqual(r_bul.returncode, 1, f"expected reject for {bad_item[:10]!r}")
            self.assertIn("exceeds 80 chars", r_bul.stdout)

        # Verbose enforced-by bullet rejected.
        (repo / "RULES.md").write_text(
            "## Core\n- **Rule** - long lecture prose here enforced-by: `hook`\n",
            encoding="utf-8",
        )
        r_enf = self._run(repo)
        self.assertEqual(r_enf.returncode, 1)
        self.assertIn("enforced-by bullet length", r_enf.stdout)

        # Incident narrative / date rejected across ASCII, CJK-adjacent, prose, and Deprecated headings.
        for bad_line in (
            "- **Rule** - happened on 2026-11-19 in prod.\n",
            "- **Rule** - see VP-19145 for story.\n",
            "- **Rule** - \u771f\u5be6\u6848\u4f8b: service failed.\n",
            "- **Rule** - \u4e8b\u65452026-11-19\u767c\u751f.\n",
            "- **Rule** - \u898bVP-19871.\n",
            "Plain prose referencing PR #123 incident.\n",
            "## Deprecated\n- Old item retired 2026-01-01.\n",
            "## 2026-11-19 \u4e8b\u6545\u56de\u9867\n- ok\n",
        ):
            (repo / "RULES.md").write_text("## Core\n- ok\n" + bad_line, encoding="utf-8")
            r_inc = self._run(repo)
            self.assertEqual(r_inc.returncode, 1, f"expected reject for {bad_line!r}")
            self.assertIn("incident narrative or date marker", r_inc.stdout)

        # Misconfigured non-int limit fails loudly instead of silently disabling guard.
        bad_cfg = json.loads(json.dumps(base_contract))
        bad_cfg["rule_hygiene"]["file_limits"]["RULES.md"]["max_bullet_chars"] = "80"
        bad_cfg["rule_hygiene"]["file_limits"]["RULES.md"]["max_section_bytes"] = "200"
        (repo / "RULES.md").write_text(good_rules, encoding="utf-8")
        (repo / ".agent-verify.json").write_text(json.dumps(bad_cfg), encoding="utf-8")
        r_cfg = self._run(repo)
        self.assertEqual(r_cfg.returncode, 1)
        self.assertIn("`max_bullet_chars` must be a positive integer", r_cfg.stdout)
        self.assertIn("`max_section_bytes` must be a positive integer", r_cfg.stdout)
        (repo / ".agent-verify.json").write_text(json.dumps(base_contract), encoding="utf-8")

        # Unclosed frontmatter fails closed loudly instead of skipping checks.
        (repo / "RULES.md").write_text("---\ntitle: broken\n- 2026-11-19\n", encoding="utf-8")
        r_fm = self._run(repo)
        self.assertEqual(r_fm.returncode, 1)
        self.assertIn("unclosed YAML frontmatter", r_fm.stdout)

        # Invalid UTF-8 file produces a finding rather than an unhandled traceback.
        (repo / "RULES.md").write_bytes(b"\xff\xfe\x00\x00")
        r_utf = self._run(repo)
        self.assertEqual(r_utf.returncode, 1)
        self.assertIn("unreadable UTF-8", r_utf.stdout)

        # Missing configured file rejected loudly.
        (repo / "RULES.md").unlink()
        r_miss = self._run(repo)
        self.assertEqual(r_miss.returncode, 1)
        self.assertIn("configured rule file missing", r_miss.stdout)

        # Bullet-free file under enforced_by_max_chars (even without max_bullet_chars) fails loudly.
        enf_only_cfg = json.loads(json.dumps(base_contract))
        enf_only_cfg["rule_hygiene"]["file_limits"]["RULES.md"].pop("max_bullet_chars")
        (repo / ".agent-verify.json").write_text(json.dumps(enf_only_cfg), encoding="utf-8")
        (repo / "RULES.md").write_text("# Rules\n\nPlain table without bullet lines.\n", encoding="utf-8")
        r_nobul = self._run(repo)
        self.assertEqual(r_nobul.returncode, 1)
        self.assertIn("guard inspected 0 bullets", r_nobul.stdout)

        # Completely empty file under forbid_incident_narratives fails loudly.
        (repo / "RULES.md").write_text("\n", encoding="utf-8")
        r_empty = self._run(repo)
        self.assertEqual(r_empty.returncode, 1)
        self.assertIn("guard inspected 0 content lines", r_empty.stdout)
        (repo / ".agent-verify.json").write_text(json.dumps(base_contract), encoding="utf-8")

        # Oversized section rejected.
        (repo / "RULES.md").write_text(
            "## Big\n" + "".join(f"- item {i} padding text\n" for i in range(12)),
            encoding="utf-8",
        )
        r_sec = self._run(repo)
        self.assertEqual(r_sec.returncode, 1)
        self.assertIn("section size", r_sec.stdout)

        # File byte ceiling rejected.
        (repo / "RULES.md").write_text(
            "## A\n" + ("- a\n" * 40) + "## B\n" + ("- b\n" * 40),
            encoding="utf-8",
        )
        r_file = self._run(repo)
        self.assertEqual(r_file.returncode, 1)
        self.assertIn("RULES.md is", r_file.stdout)

        # Repo-wide total markdown byte cap enforced.
        (repo / "RULES.md").write_text(good_rules, encoding="utf-8")
        (repo / "EXTRA.md").write_text("x" * 400, encoding="utf-8")
        subprocess.run(["git", "add", "EXTRA.md"], cwd=repo, env=clean_env(), check=True)
        r_tot = self._run(repo)
        self.assertEqual(r_tot.returncode, 1)
        self.assertIn("total markdown is", r_tot.stdout)

    def test_rule_hygiene_enforcer_is_protected_as_verification_and_governance_asset(self) -> None:
        factory = CHECK.parents[2]
        hook = factory / "framework" / "hooks" / "protect-verification-assets.sh"
        payload = json.dumps(
            {
                "session_id": "test-rule-hygiene-protect",
                "cwd": str(factory),
                "tool_input": {"file_path": str(CHECK)},
            }
        )
        env = clean_env()
        env["PAF_AUTONOMOUS"] = "1"
        res = subprocess.run(
            ["bash", str(hook)],
            input=payload,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("PAF_AUTONOMOUS=1", res.stderr)

        # Autonomous loops are also blocked from weakening tests under framework/checks/tests/.
        test_payload = json.dumps(
            {
                "session_id": "test-rule-hygiene-protect-tests",
                "cwd": str(factory),
                "tool_input": {"file_path": str(Path(__file__).resolve())},
            }
        )
        res_t = subprocess.run(
            ["bash", str(hook)],
            input=test_payload,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(res_t.returncode, 2, res_t.stdout + res_t.stderr)
        self.assertIn("PAF_AUTONOMOUS=1", res_t.stderr)

        import importlib.machinery
        import importlib.util

        paf_loader = importlib.machinery.SourceFileLoader("paf_cli_mod", str(factory / "bin" / "paf"))
        paf_spec = importlib.util.spec_from_loader("paf_cli_mod", paf_loader)
        assert paf_spec is not None and paf_spec.loader is not None
        paf_mod = importlib.util.module_from_spec(paf_spec)
        paf_spec.loader.exec_module(paf_mod)
        self.assertIsNotNone(paf_mod.GOVERNANCE_FILE_RE.search("framework/checks/rule_hygiene.py"))

        tfb_spec = importlib.util.spec_from_file_location(
            "tfb_mod", factory / "framework" / "scripts" / "tests_fail_on_base.py"
        )
        assert tfb_spec is not None and tfb_spec.loader is not None
        tfb_mod = importlib.util.module_from_spec(tfb_spec)
        tfb_spec.loader.exec_module(tfb_mod)
        self.assertIsNotNone(tfb_mod.GOVERNANCE_PATH_RE.search("framework/checks/rule_hygiene.py"))

        mr_spec = importlib.util.spec_from_file_location(
            "mr_mod", factory / "framework" / "scripts" / "model_router.py"
        )
        assert mr_spec is not None and mr_spec.loader is not None
        mr_mod = importlib.util.module_from_spec(mr_spec)
        sys.modules["mr_mod"] = mr_mod
        mr_spec.loader.exec_module(mr_mod)
        self.assertIsNotNone(mr_mod.COMPLEX_GOVERNANCE_PATH_RE.search("framework/checks/rule_hygiene.py"))

        pw_spec = importlib.util.spec_from_file_location(
            "pw_mod", factory / "framework" / "scripts" / "paf_watcher.py"
        )
        assert pw_spec is not None and pw_spec.loader is not None
        pw_mod = importlib.util.module_from_spec(pw_spec)
        sys.modules["pw_mod"] = pw_mod
        pw_spec.loader.exec_module(pw_mod)
        self.assertIsNotNone(pw_mod.FORBIDDEN_AUTO_EDIT_RE.search("framework/checks/rule_hygiene.py"))
        self.assertIsNotNone(pw_mod.FORBIDDEN_AUTO_EDIT_RE.search("framework/checks/tests/test_rule_hygiene.py"))

    def test_gadget_lifecycle_json_manifest_expiry_registration_and_dedup(self) -> None:
        contract = {
            "zone": "autonomous",
            "rule_hygiene": {
                "gadget_lifecycle": {
                    "manifest": "scripts/gadgets.json",
                    "watched_dirs": ["scripts"],
                    "shared_tool_names": ["dream", "memory-scoring", "bootstrap-budget"],
                    "max_shim_lines": 10,
                }
            },
        }
        gadgets = {
            "gadgets": [
                {
                    "path": "scripts/local_audit.py",
                    "purpose": "Verify repo-local schedule integrity.",
                    "run_when": "CI and manual pre-deploy checks.",
                    "retire_when": "Replaced by factory audit check.",
                },
                {
                    "path": "scripts/one_off_mig.py",
                    "purpose": "Backfill legacy frontmatter tags.",
                    "run_when": "Manual one-time migration.",
                    "retire_when": "After migration completes across all STM files.",
                    "expires_on": "2026-12-25",
                },
                {
                    "path": "scripts/run-dream.sh",
                    "purpose": "Invoke paf dream with local launchd PATH.",
                    "run_when": "Nightly launchd plist.",
                    "retire_when": "Launchd invokes paf dream directly.",
                    "thin_shim": True,
                },
            ]
        }
        files = {
            "scripts/gadgets.json": json.dumps(gadgets, indent=2),
            "scripts/local_audit.py": "print('ok')\n",
            "scripts/test_local_audit.py": "assert True\n",
            "scripts/one_off_mig.py": "print('mig')\n",
            "scripts/run-dream.sh": "#!/usr/bin/env bash\nexec paf dream --dir .\n",
        }
        repo = self._init_repo(contract, files)

        # Passes before and on expires_on; fails once today > expires_on.
        r_ok = self._run(repo, "--today", "2026-12-25")
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        r_exp = self._run(repo, "--today", "2026-12-26")
        self.assertEqual(r_exp.returncode, 1)
        self.assertIn("expired zombie gadget 'scripts/one_off_mig.py'", r_exp.stdout)

        # Unregistered script in watched_dirs fails (both tracked and untracked).
        (repo / "scripts" / "untracked_zombie.py").write_text("print('untracked')\n", encoding="utf-8")
        r_untracked = self._run(repo, "--today", "2026-12-25")
        self.assertEqual(r_untracked.returncode, 1)
        self.assertIn("unregistered zombie script in watched_dirs: scripts/untracked_zombie.py", r_untracked.stdout)
        (repo / "scripts" / "untracked_zombie.py").unlink()

        (repo / "scripts" / "orphan.py").write_text("print('zombie')\n", encoding="utf-8")
        subprocess.run(["git", "add", "scripts/orphan.py"], cwd=repo, env=clean_env(), check=True)
        r_unreg = self._run(repo, "--today", "2026-12-25")
        self.assertEqual(r_unreg.returncode, 1)
        self.assertIn("unregistered zombie script in watched_dirs: scripts/orphan.py", r_unreg.stdout)
        subprocess.run(["git", "rm", "-qf", "scripts/orphan.py"], cwd=repo, env=clean_env(), check=True)

        # Duplicate of shared factory tool without thin_shim fails.
        (repo / "scripts" / "memory_scoring.py").write_text("print('dup')\n", encoding="utf-8")
        dup_gadgets = json.loads(json.dumps(gadgets))
        dup_gadgets["gadgets"].append({
            "path": "scripts/memory_scoring.py",
            "purpose": "Local copy of scoring.",
            "run_when": "Manual run.",
            "retire_when": "Never.",
        })
        (repo / "scripts" / "gadgets.json").write_text(json.dumps(dup_gadgets), encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=repo, env=clean_env(), check=True)
        r_dup = self._run(repo, "--today", "2026-12-25")
        self.assertEqual(r_dup.returncode, 1)
        self.assertIn("duplicates shared factory tool 'memory-scoring'", r_dup.stdout)
        subprocess.run(["git", "rm", "-qf", "scripts/memory_scoring.py"], cwd=repo, env=clean_env(), check=True)

        # Bloated file disguised as thin_shim fails max_shim_lines check.
        (repo / "scripts" / "gadgets.json").write_text(json.dumps(gadgets), encoding="utf-8")
        (repo / "scripts" / "run-dream.sh").write_text(
            "#!/usr/bin/env bash\n" + "".join(f"echo line_{i}\n" for i in range(15)),
            encoding="utf-8",
        )
        r_bloat = self._run(repo, "--today", "2026-12-25")
        self.assertEqual(r_bloat.returncode, 1)
        self.assertIn("thin shim 'scripts/run-dream.sh' has 15 code lines (> 10 limit)", r_bloat.stdout)
        (repo / "scripts" / "run-dream.sh").write_text("#!/usr/bin/env bash\nexec paf dream --dir .\n", encoding="utf-8")

        # Placeholder retire_when, unknown key, and dead manifest path all fail.
        bad_gadgets = json.loads(json.dumps(gadgets))
        bad_gadgets["gadgets"][0]["retire_when"] = "TBD"
        bad_gadgets["gadgets"][1]["expire_on"] = "2026-12-25"
        bad_gadgets["gadgets"].append({
            "path": "scripts/deleted_ghost.py",
            "purpose": "Old tool.",
            "run_when": "Never.",
            "retire_when": "Already deleted.",
        })
        (repo / "scripts" / "gadgets.json").write_text(json.dumps(bad_gadgets), encoding="utf-8")
        r_bad = self._run(repo, "--today", "2026-12-25")
        self.assertEqual(r_bad.returncode, 1)
        self.assertIn("cannot be placeholder 'TBD'", r_bad.stdout)
        self.assertIn("unknown field(s): expire_on", r_bad.stdout)
        self.assertIn("declared gadget 'scripts/deleted_ghost.py' does not exist", r_bad.stdout)

    def test_gadget_lifecycle_feature_map_markdown_table(self) -> None:
        contract = {
            "zone": "autonomous",
            "rule_hygiene": {
                "gadget_lifecycle": {
                    "feature_map_tables": ["FEATURE_MAP.md"],
                    "watched_dirs": ["scripts"],
                    "shared_tool_names": ["dune-lint"],
                }
            },
        }
        feature_map = (
            "# Feature Map\n\n"
            "| Script | Purpose | Run When | Retire When | Expires On |\n"
            "|---|---|---|---|---|\n"
            "| `scripts/sync_board.py` | Sync local board snapshot. | Daily cron | Native webhook replaces poll | \u2014 |\n"
            "| `scripts/temp_fix.sh` | Temporary patch for migration. | Manual run | Migration sign-off | 2026-12-30 |\n"
        )
        files = {
            "FEATURE_MAP.md": feature_map,
            "scripts/sync_board.py": "print('sync')\n",
            "scripts/temp_fix.sh": "#!/usr/bin/env bash\necho ok\n",
        }
        repo = self._init_repo(contract, files)
        r_ok = self._run(repo, "--today", "2026-12-30")
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

        r_exp = self._run(repo, "--today", "2026-12-31")
        self.assertEqual(r_exp.returncode, 1)
        self.assertIn("expired zombie gadget 'scripts/temp_fix.sh'", r_exp.stdout)

        # Missing lifecycle table fails closed loudly.
        (repo / "FEATURE_MAP.md").write_text("# Feature Map\n\nNo tables here.\n", encoding="utf-8")
        r_notbl = self._run(repo, "--today", "2026-12-30")
        self.assertEqual(r_notbl.returncode, 1)
        self.assertIn("has no lifecycle table", r_notbl.stdout)

        # Misspelled expiry header fails closed, and 2-dash separators parse cleanly.
        typo_map = (
            "# Feature Map\n\n"
            "| Script | Purpose | Run When | Retire When | Expires |\n"
            "|--|--|--|--|--|\n"
            "| `scripts/sync_board.py` | Sync board. | Daily | Replaced | \u2014 |\n"
            "| `scripts/temp_fix.sh` | Temp fix. | Manual | Done | 2026-12-01 |\n"
        )
        (repo / "FEATURE_MAP.md").write_text(typo_map, encoding="utf-8")
        r_typo = self._run(repo, "--today", "2026-12-30")
        self.assertEqual(r_typo.returncode, 1)
        self.assertIn("misspelled expiry column header 'Expires'", r_typo.stdout)


if __name__ == "__main__":
    unittest.main()
