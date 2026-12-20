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


def tool_fields(name: str = "demo-tool") -> list[tuple[str, str]]:
    return [
        ("name", f"name: {name}"),
        ("description", "description: Demo tool description."),
        ("version", "version: 1.0.0"),
        ("owner", "owner: project-agent-factory"),
        ("trigger", "trigger: manual CLI run"),
        ("entrypoint", f"entrypoint: tools/{name}/run.py"),
        ("tests", f"tests:\n  - tools/{name}/test_run.py"),
        ("inputs", "inputs:\n  - sample input"),
        ("outputs", "outputs:\n  - sample output"),
        ("used_by", "used_by:\n  - paf verify"),
        ("reversibility", "reversibility: reversible"),
        ("limitations", "limitations: Demo only."),
    ]


def skill_fields(name: str = "demo-skill", description: str = "Demo skill description.") -> list[tuple[str, str]]:
    return [
        ("name", f"name: {name}"),
        ("description", f"description: {description}"),
        ("version", "version: 1.0.0"),
        ("owner", "owner: project-agent-factory"),
        ("trigger", "trigger: manual skill call"),
        ("inputs", "inputs:\n  - task prompt"),
        ("outputs", "outputs:\n  - structured result"),
        ("used_by", "used_by:\n  - engineering agents"),
        ("reversibility", "reversibility: reversible"),
        ("limitations", "limitations: Advisory skill only."),
    ]


def render_tool_manifest(name: str = "demo-tool", drop: str | None = None) -> str:
    return "\n".join(line for key, line in tool_fields(name) if key != drop) + "\n"


def render_skill_md(
    name: str = "demo-skill",
    drop: str | None = None,
    description: str = "Demo skill description.",
) -> str:
    body = "\n".join(line for key, line in skill_fields(name, description=description) if key != drop)
    return f"---\n{body}\n---\n\n# Demo Skill\n"


class TestValidateManifests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="manifest-val-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _init_sample_repo(self, *, stage_files: bool = True) -> Path:
        repo = self.tmp / "repo"
        if repo.exists():
            shutil.rmtree(repo)
        (repo / "tools" / "demo-tool").mkdir(parents=True)
        (repo / "skills" / "demo-skill").mkdir(parents=True)
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(render_tool_manifest(), encoding="utf-8")
        (repo / "tools" / "demo-tool" / "run.py").write_text("print('ok')\n", encoding="utf-8")
        (repo / "tools" / "demo-tool" / "test_run.py").write_text("assert True\n", encoding="utf-8")
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(render_skill_md(), encoding="utf-8")
        env = clean_env()
        subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
        if stage_files:
            subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
        return repo

    def _run(self, repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECK), "--repo", str(repo), *extra],
            capture_output=True,
            text=True,
            env=clean_env(),
        )

    def test_valid_repo_write_and_exact_catalog_content(self) -> None:
        repo = self._init_sample_repo()
        # Missing catalog fails --check-catalog.
        r_miss = self._run(repo, "--check-catalog")
        self.assertEqual(r_miss.returncode, 1)
        self.assertIn("_catalog.md is missing", r_miss.stdout)

        # --write-catalog generates exact expected table rows from manifest fields.
        r_write = self._run(repo, "--write-catalog")
        self.assertEqual(r_write.returncode, 0, r_write.stdout + r_write.stderr)
        catalog_text = (repo / "framework" / "_catalog.md").read_text(encoding="utf-8")
        expected_tool_row = (
            "| `demo-tool` | `1.0.0` | `reversible` | `tools/demo-tool/run.py` "
            "| manual CLI run | paf verify |"
        )
        expected_skill_row = (
            "| `demo-skill` | `1.0.0` | `reversible` | `skills/demo-skill/SKILL.md` "
            "| manual skill call | engineering agents |"
        )
        self.assertIn(
            "| Name | Version | Reversibility | Entrypoint | Trigger | Used By |",
            catalog_text,
        )
        self.assertIn(expected_tool_row, catalog_text)
        self.assertIn(
            "| Name | Version | Reversibility | Doc | Trigger | Used By |",
            catalog_text,
        )
        self.assertIn(expected_skill_row, catalog_text)

        r_ok = self._run(repo, "--check-catalog")
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

        # Single-cell drift in catalog is caught.
        drifted = catalog_text.replace("manual CLI run", "wrong trigger")
        (repo / "framework" / "_catalog.md").write_text(drifted, encoding="utf-8")
        r_drift = self._run(repo, "--check-catalog")
        self.assertEqual(r_drift.returncode, 1)
        self.assertIn("out of sync", r_drift.stdout)

        # Passing both --write-catalog and --check-catalog is rejected cleanly.
        r_both = self._run(repo, "--write-catalog", "--check-catalog")
        self.assertNotEqual(r_both.returncode, 0)

        # --write-catalog must not overwrite existing _catalog.md when validation fails.
        (repo / "framework" / "_catalog.md").write_text(catalog_text, encoding="utf-8")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(
            render_tool_manifest(drop="owner"), encoding="utf-8"
        )
        r_fail_write = self._run(repo, "--write-catalog")
        self.assertEqual(r_fail_write.returncode, 1)
        self.assertEqual(
            (repo / "framework" / "_catalog.md").read_text(encoding="utf-8"),
            catalog_text,
        )

    def test_dropping_each_required_tool_field_fails(self) -> None:
        required_tool_fields = [key for key, _ in tool_fields()]
        for field in required_tool_fields:
            with self.subTest(missing_tool_field=field):
                repo = self._init_sample_repo()
                (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(
                    render_tool_manifest(drop=field), encoding="utf-8"
                )
                res = self._run(repo)
                self.assertEqual(res.returncode, 1, f"expected failure when dropping tool field {field}")
                self.assertIn(f"'{field}'", res.stdout)

    def test_dropping_each_required_skill_field_fails(self) -> None:
        required_skill_fields = [key for key, _ in skill_fields()]
        for field in required_skill_fields:
            with self.subTest(missing_skill_field=field):
                repo = self._init_sample_repo()
                (repo / "skills" / "demo-skill" / "SKILL.md").write_text(
                    render_skill_md(drop=field), encoding="utf-8"
                )
                res = self._run(repo)
                self.assertEqual(res.returncode, 1, f"expected failure when dropping skill field {field}")
                self.assertIn(f"'{field}'", res.stdout)

    def test_description_limits_semver_missing_files_and_fences(self) -> None:
        repo = self._init_sample_repo()

        # Tool description passes at exact 360-char boundary and fails at 361.
        at_tool_limit = render_tool_manifest().replace(
            "description: Demo tool description.",
            "description: " + ("x" * 360),
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(at_tool_limit, encoding="utf-8")
        r_tool_at = self._run(repo)
        self.assertEqual(r_tool_at.returncode, 0, r_tool_at.stdout)

        long_tool = render_tool_manifest().replace(
            "description: Demo tool description.",
            "description: " + ("x" * 361),
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(long_tool, encoding="utf-8")
        r_tool_len = self._run(repo)
        self.assertEqual(r_tool_len.returncode, 1)
        self.assertIn("exceeds 360 chars", r_tool_len.stdout)

        # Skill description preserves rich trigger phrases up to exact 1024-char boundary, fails at 1025.
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(render_tool_manifest(), encoding="utf-8")
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(
            render_skill_md(description="a" * 1024), encoding="utf-8"
        )
        r_skill_ok = self._run(repo)
        self.assertEqual(r_skill_ok.returncode, 0, r_skill_ok.stdout)

        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(
            render_skill_md(description="a" * 1025), encoding="utf-8"
        )
        r_skill_len = self._run(repo)
        self.assertEqual(r_skill_len.returncode, 1)
        self.assertIn("exceeds 1024 chars", r_skill_len.stdout)

        # Type enforcement: list fields reject scalar strings; trigger rejects empty list.
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(render_skill_md(), encoding="utf-8")
        scalar_inputs = render_tool_manifest().replace(
            "inputs:\n  - sample input",
            "inputs: single scalar string",
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(scalar_inputs, encoding="utf-8")
        r_scalar_list = self._run(repo)
        self.assertEqual(r_scalar_list.returncode, 1)
        self.assertIn("'inputs' must be a non-empty list", r_scalar_list.stdout)

        empty_trigger = render_tool_manifest().replace("trigger: manual CLI run", "trigger: []")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(empty_trigger, encoding="utf-8")
        r_empty_trig = self._run(repo)
        self.assertEqual(r_empty_trig.returncode, 1)
        self.assertIn("'trigger' must be a non-empty string or list", r_empty_trig.stdout)

        # Real-YAML incompatible unquoted scalars fail; quoted and folded block scalars pass.
        for bad_val, expected_err in (
            ("foo (bar): baz", "contains ': ' or trailing ':'"),
            ("trailing colon:", "contains ': ' or trailing ':'"),
            ("value with # trailing comment", "YAML comment marker '#'"),
            ("{inline: map}", "starts with YAML indicator"),
            ("*alias_ref", "starts with YAML indicator"),
        ):
            with self.subTest(bad_unquoted_scalar=bad_val):
                bad_yaml = render_tool_manifest().replace(
                    "description: Demo tool description.",
                    f"description: {bad_val}",
                )
                (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_yaml, encoding="utf-8")
                r_bad_yaml = self._run(repo)
                self.assertEqual(r_bad_yaml.returncode, 1, f"expected reject for {bad_val!r}")
                self.assertIn(expected_err, r_bad_yaml.stdout)

        quoted_colon = render_tool_manifest().replace(
            "description: Demo tool description.",
            'description: "foo (bar): baz # ok when quoted"',
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(quoted_colon, encoding="utf-8")
        r_quoted_ok = self._run(repo)
        self.assertEqual(r_quoted_ok.returncode, 0, r_quoted_ok.stdout)

        folded_colon = render_tool_manifest().replace(
            "description: Demo tool description.",
            "description: >-\n  foo (bar): baz # ok in folded block scalar",
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(folded_colon, encoding="utf-8")
        r_folded_ok = self._run(repo)
        self.assertEqual(r_folded_ok.returncode, 0, r_folded_ok.stdout)

        # Path traversal and absolute entrypoints are rejected even outside git.
        non_git = self.tmp / "non-git-repo"
        shutil.copytree(repo, non_git, ignore=shutil.ignore_patterns(".git"))
        outside = self.tmp / "outside.py"
        outside.write_text("print('escape')\n", encoding="utf-8")
        trav_manifest = render_tool_manifest().replace(
            "entrypoint: tools/demo-tool/run.py",
            "entrypoint: ../outside.py",
        )
        (non_git / "tools" / "demo-tool" / "manifest.yaml").write_text(trav_manifest, encoding="utf-8")
        r_trav = self._run(non_git)
        self.assertEqual(r_trav.returncode, 1)
        self.assertIn("relative path inside the repository", r_trav.stdout)

        abs_manifest = render_tool_manifest().replace(
            "entrypoint: tools/demo-tool/run.py",
            f"entrypoint: {outside}",
        )
        (non_git / "tools" / "demo-tool" / "manifest.yaml").write_text(abs_manifest, encoding="utf-8")
        r_abs = self._run(non_git)
        self.assertEqual(r_abs.returncode, 1)
        self.assertIn("relative path inside the repository", r_abs.stdout)

        # Malformed semver fails.
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(render_skill_md(), encoding="utf-8")
        bad_ver = render_tool_manifest().replace("version: 1.0.0", "version: v1")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_ver, encoding="utf-8")
        r_ver = self._run(repo)
        self.assertEqual(r_ver.returncode, 1)
        self.assertIn("must match X.Y or X.Y.Z", r_ver.stdout)

        # Missing manifest.yaml inside a tools/<name>/ directory fails.
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(render_tool_manifest(), encoding="utf-8")
        (repo / "tools" / "orphan-tool").mkdir()
        r_orphan = self._run(repo)
        self.assertEqual(r_orphan.returncode, 1)
        self.assertIn("tools/orphan-tool: missing manifest.yaml", r_orphan.stdout)
        shutil.rmtree(repo / "tools" / "orphan-tool")

        # SKILL.md without line-1 '---' fence fails.
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text("# Heading first\n---\nname: demo-skill\n---\n", encoding="utf-8")
        r_fence = self._run(repo)
        self.assertEqual(r_fence.returncode, 1)
        self.assertIn("line 1", r_fence.stdout)

        # Non-UTF-8 manifest bytes report a clean [manifest] error instead of a traceback.
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(render_skill_md(), encoding="utf-8")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_bytes(b"\xff\xfeinvalid")
        r_bin = self._run(repo)
        self.assertEqual(r_bin.returncode, 1)
        self.assertIn("[manifest] tools/demo-tool/manifest.yaml:", r_bin.stdout)
        self.assertNotIn("Traceback", r_bin.stderr)

    def test_rejects_broken_indented_scalar_and_duplicate_keys(self) -> None:
        repo = self._init_sample_repo()
        broken = render_tool_manifest().replace(
            "limitations: Demo only.\n",
            "limitations: Demo only.\n  nested_key: illegal\n",
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(broken, encoding="utf-8")
        r_bad = self._run(repo)
        self.assertEqual(r_bad.returncode, 1)
        self.assertIn("unexpected indented content after scalar value", r_bad.stdout)

        dup = render_tool_manifest() + "version: 2.0.0\n"
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(dup, encoding="utf-8")
        r_dup = self._run(repo)
        self.assertEqual(r_dup.returncode, 1)
        self.assertIn("duplicate key 'version'", r_dup.stdout)

    def test_rejects_bad_enum_name_mismatch_and_untracked_entrypoint(self) -> None:
        repo = self._init_sample_repo()
        bad_rev = render_tool_manifest().replace("reversibility: reversible", "reversibility: yolo")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_rev, encoding="utf-8")
        r_rev = self._run(repo)
        self.assertEqual(r_rev.returncode, 1)
        self.assertIn("reversibility 'yolo'", r_rev.stdout)

        bad_name = render_skill_md("wrong-name")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(render_tool_manifest(), encoding="utf-8")
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(bad_name, encoding="utf-8")
        r_name = self._run(repo)
        self.assertEqual(r_name.returncode, 1)
        self.assertIn("must match directory name", r_name.stdout)

        # Untracked entrypoint fails git-tracked check even when index is populated.
        (repo / "skills" / "demo-skill" / "SKILL.md").write_text(render_skill_md(), encoding="utf-8")
        (repo / "tools" / "demo-tool" / "untracked.py").write_text("print(1)\n", encoding="utf-8")
        bad_ep = render_tool_manifest().replace("tools/demo-tool/run.py", "tools/demo-tool/untracked.py")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_ep, encoding="utf-8")
        r_ep = self._run(repo)
        self.assertEqual(r_ep.returncode, 1)
        self.assertIn("not git-tracked", r_ep.stdout)

        # Empty git index (pre-`git add`) must NOT silently bypass git-tracked enforcement.
        untracked_repo = self._init_sample_repo(stage_files=False)
        r_empty_idx = self._run(untracked_repo)
        self.assertEqual(r_empty_idx.returncode, 1)
        self.assertIn("not git-tracked", r_empty_idx.stdout)

    def test_real_factory_repository_passes_and_preserves_catalog_entries(self) -> None:
        r_real = self._run(FACTORY_ROOT, "--check-catalog")
        self.assertEqual(r_real.returncode, 0, r_real.stdout + r_real.stderr)
        self.assertIn("OK", r_real.stdout)
        catalog_text = (FACTORY_ROOT / "framework" / "_catalog.md").read_text(encoding="utf-8")
        self.assertIn("| `manifest-validator` | `1.0.0` | `reversible` | `framework/checks/validate_manifests.py` |", catalog_text)
        self.assertIn("| `ticket-requirements-clarify` | `1.0.0` | `reversible` | `skills/ticket-requirements-clarify/SKILL.md` |", catalog_text)


if __name__ == "__main__":
    unittest.main()
