#!/usr/bin/env python3
"""Behavioral tests for framework/checks/validate_manifests.py."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "validate_manifests.py"
FACTORY_ROOT = CHECK.parent.parent.parent

GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_COMMON_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)


def clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    return env


def valid_tool_manifest(name: str = "demo-tool") -> str:
    return (
        f"name: {name}\n"
        "description: Demo tool description.\n"
        "version: 1.0.0\n"
        "owner: project-agent-factory\n"
        "trigger: manual CLI run\n"
        f"entrypoint: tools/{name}/run.py\n"
        "tests:\n"
        f"  - tools/{name}/test_run.py\n"
        "inputs:\n"
        "  - sample input\n"
        "outputs:\n"
        "  - sample output\n"
        "used_by:\n"
        "  - paf verify\n"
        "reversibility: reversible\n"
        "limitations: Demo only.\n"
    )


def valid_skill_md(name: str = "demo-skill") -> str:
    return (
        "---\n"
        f"name: {name}\n"
        "description: Demo skill description.\n"
        "version: 1.0.0\n"
        "owner: project-agent-factory\n"
        "trigger: manual skill call\n"
        "inputs:\n"
        "  - task prompt\n"
        "outputs:\n"
        "  - structured result\n"
        "used_by:\n"
        "  - engineering agents\n"
        "reversibility: reversible\n"
        "limitations: Advisory skill only.\n"
        "---\n\n"
        "# Demo Skill\n"
    )


class TestValidateManifests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="manifest-val-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _init_sample_repo(self) -> Path:
        repo = self.tmp / "repo"
        (repo / "tools" / "demo-tool").mkdir(parents=True)
        (repo / "skills" / "demo-skill").mkdir(parents=True)
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(valid_tool_manifest(), encoding="utf-8")
        (repo / "tools" / "demo-tool" / "run.py").write_text("print('ok')\n", encoding="utf-8")
        (repo / "tools" / "demo-tool" / "test_run.py").write_text("assert True\n", encoding="utf-8")
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(valid_skill_md(), encoding="utf-8")
        env = clean_env()
        subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
        subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
        return repo

    def _run(self, repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECK), "--repo", str(repo), *extra],
            capture_output=True,
            text=True,
            env=clean_env(),
        )

    def test_valid_repo_write_and_check_catalog(self) -> None:
        repo = self._init_sample_repo()
        # Missing catalog fails --check-catalog.
        r_miss = self._run(repo, "--check-catalog")
        self.assertEqual(r_miss.returncode, 1)
        self.assertIn("_catalog.md is missing", r_miss.stdout)

        # --write-catalog generates catalog and --check-catalog then passes.
        r_write = self._run(repo, "--write-catalog")
        self.assertEqual(r_write.returncode, 0, r_write.stdout + r_write.stderr)
        r_ok = self._run(repo, "--check-catalog")
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

        # Manual drift in catalog is caught.
        (repo / "framework" / "_catalog.md").write_text("# stale\n", encoding="utf-8")
        r_drift = self._run(repo, "--check-catalog")
        self.assertEqual(r_drift.returncode, 1)
        self.assertIn("out of sync", r_drift.stdout)

    def test_rejects_broken_indented_scalar_and_duplicate_keys(self) -> None:
        repo = self._init_sample_repo()
        broken = valid_tool_manifest().replace(
            "limitations: Demo only.\n",
            "limitations: Demo only.\n  nested_key: illegal\n",
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(broken, encoding="utf-8")
        r_bad = self._run(repo)
        self.assertEqual(r_bad.returncode, 1)
        self.assertIn("unexpected indented content after scalar value", r_bad.stdout)

        dup = valid_tool_manifest() + "version: 2.0.0\n"
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(dup, encoding="utf-8")
        r_dup = self._run(repo)
        self.assertEqual(r_dup.returncode, 1)
        self.assertIn("duplicate key 'version'", r_dup.stdout)

    def test_rejects_bad_enum_name_mismatch_and_untracked_entrypoint(self) -> None:
        repo = self._init_sample_repo()
        bad_rev = valid_tool_manifest().replace("reversibility: reversible", "reversibility: yolo")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_rev, encoding="utf-8")
        r_rev = self._run(repo)
        self.assertEqual(r_rev.returncode, 1)
        self.assertIn("reversibility 'yolo'", r_rev.stdout)

        bad_name = valid_skill_md("wrong-name")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(valid_tool_manifest(), encoding="utf-8")
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(bad_name, encoding="utf-8")
        r_name = self._run(repo)
        self.assertEqual(r_name.returncode, 1)
        self.assertIn("must match directory name", r_name.stdout)

        # Untracked entrypoint fails git-tracked check.
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(valid_skill_md(), encoding="utf-8")
        (repo / "tools" / "demo-tool" / "untracked.py").write_text("print(1)\n", encoding="utf-8")
        bad_ep = valid_tool_manifest().replace("tools/demo-tool/run.py", "tools/demo-tool/untracked.py")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_ep, encoding="utf-8")
        r_ep = self._run(repo)
        self.assertEqual(r_ep.returncode, 1)
        self.assertIn("not git-tracked", r_ep.stdout)

    def test_real_factory_repository_passes(self) -> None:
        r_real = self._run(FACTORY_ROOT, "--check-catalog")
        self.assertEqual(r_real.returncode, 0, r_real.stdout + r_real.stderr)
        self.assertIn("OK", r_real.stdout)


if __name__ == "__main__":
    unittest.main()
