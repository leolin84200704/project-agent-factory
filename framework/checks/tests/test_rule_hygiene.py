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

    def _run(self, repo: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECK), "--repo", str(repo)],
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


if __name__ == "__main__":
    unittest.main()
