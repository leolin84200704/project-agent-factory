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

        # Over-long bullet rejected.
        (repo / "RULES.md").write_text("## Core\n- " + ("a" * 85) + "\n", encoding="utf-8")
        r_bul = self._run(repo)
        self.assertEqual(r_bul.returncode, 1)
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


if __name__ == "__main__":
    unittest.main()
