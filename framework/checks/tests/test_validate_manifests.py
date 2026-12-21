#!/usr/bin/env python3
"""Behavioral tests for framework/checks/validate_manifests.py."""

from __future__ import annotations

import importlib.util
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
        (
            "lifecycle",
            "lifecycle:\n"
            "  purpose: Enforce demo contract.\n"
            "  run_when: Manual CLI run.\n"
            "  retire_when: Replaced by native platform check.",
        ),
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

    def test_description_length_boundaries(self) -> None:
        # Tool description passes at exact 360-char boundary and fails at 361.
        repo = self._init_sample_repo()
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
        repo = self._init_sample_repo()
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

    def test_field_type_enforcement(self) -> None:
        repo = self._init_sample_repo()
        scalar_inputs = render_tool_manifest().replace(
            "inputs:\n  - sample input",
            "inputs: single scalar string",
        )
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(scalar_inputs, encoding="utf-8")
        r_scalar_list = self._run(repo)
        self.assertEqual(r_scalar_list.returncode, 1)
        self.assertIn("'inputs' must be a non-empty list", r_scalar_list.stdout)

        repo = self._init_sample_repo()
        empty_trigger = render_tool_manifest().replace("trigger: manual CLI run", "trigger: []")
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(empty_trigger, encoding="utf-8")
        r_empty_trig = self._run(repo)
        self.assertEqual(r_empty_trig.returncode, 1)
        self.assertIn("'trigger' must be a non-empty string or list", r_empty_trig.stdout)

    def test_scalar_quoting_unterminated_and_yaml_indicators(self) -> None:
        bad_scalars = (
            ('"a" or "b"', "unterminated or malformed quoted scalar"),
            ('"work loop {ticket_id}" or "run {ticket_id}"', "unterminated or malformed quoted scalar"),
            ("'a' or 'b'", "unterminated or malformed quoted scalar"),
            ('"unterminated', "unterminated or malformed quoted scalar"),
            ("'unterminated", "unterminated or malformed quoted scalar"),
            ('"escaped_end\\"', "unterminated or malformed quoted scalar"),
            ("foo (bar): baz", "contains ': ' or trailing ':'"),
            ("trailing colon:", "contains ': ' or trailing ':'"),
            ("value with # trailing comment", "YAML comment marker '#'"),
            ("{inline: map}", "starts with YAML indicator"),
            ("*alias_ref", "starts with YAML indicator"),
            ("|foo", "starts with YAML indicator"),
            (">bar", "starts with YAML indicator"),
            ("]leading", "starts with YAML indicator"),
            ("- item", "starts with YAML indicator"),
            ("-", "starts with YAML indicator"),
        )
        for bad_val, expected_err in bad_scalars:
            with self.subTest(bad_scalar=bad_val):
                repo = self._init_sample_repo()
                bad_yaml = render_tool_manifest().replace(
                    "description: Demo tool description.",
                    f"description: {bad_val}",
                )
                (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_yaml, encoding="utf-8")
                res = self._run(repo)
                self.assertEqual(res.returncode, 1, f"expected reject for {bad_val!r}")
                self.assertIn(expected_err, res.stdout)

        bad_inline_lists = (
            ('["a" or "b", "c"]', "unterminated or malformed quoted scalar"),
            ("['a' or 'b']", "unterminated or malformed quoted scalar"),
            ('["unterminated]', "unterminated quote in inline list"),
            ("['unterminated]", "unterminated quote in inline list"),
            ("[foo: bar]", "contains ': ' or trailing ':'"),
        )
        for bad_list, expected_err in bad_inline_lists:
            with self.subTest(bad_inline_list=bad_list):
                repo = self._init_sample_repo()
                bad_yaml = render_tool_manifest().replace(
                    "trigger: manual CLI run",
                    f"trigger: {bad_list}",
                )
                (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_yaml, encoding="utf-8")
                res = self._run(repo)
                self.assertEqual(res.returncode, 1, f"expected reject for {bad_list!r}")
                self.assertIn(expected_err, res.stdout)

        valid_overrides = (
            ("description: Demo tool description.", 'description: "foo (bar): baz # ok when quoted"'),
            ("description: Demo tool description.", 'description: "escaped \\"quote\\" ok"'),
            ("description: Demo tool description.", "description: 'it''s ok'"),
            (
                "description: Demo tool description.",
                "description: >-\n  foo (bar): baz # ok in folded block scalar",
            ),
            ("trigger: manual CLI run", 'trigger: ["a: b", \'it\'\'s, ok\']'),
        )
        for old_line, new_line in valid_overrides:
            with self.subTest(valid_override=new_line):
                repo = self._init_sample_repo()
                ok_yaml = render_tool_manifest().replace(old_line, new_line)
                (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(ok_yaml, encoding="utf-8")
                res = self._run(repo)
                self.assertEqual(res.returncode, 0, res.stdout)

    def test_path_traversal_and_absolute_paths_rejected_in_git_and_non_git(self) -> None:
        outside = self.tmp / "outside.py"
        outside.write_text("print('escape')\n", encoding="utf-8")

        for mode in ("git", "non-git"):
            for bad_ep in ("../outside.py", str(outside)):
                with self.subTest(mode=mode, entrypoint=bad_ep):
                    repo = self._init_sample_repo()
                    target = repo
                    if mode == "non-git":
                        target = self.tmp / f"non-git-{abs(hash(bad_ep))}"
                        if target.exists():
                            shutil.rmtree(target)
                        shutil.copytree(repo, target, ignore=shutil.ignore_patterns(".git"))
                    bad_manifest = render_tool_manifest().replace(
                        "entrypoint: tools/demo-tool/run.py",
                        f"entrypoint: {bad_ep}",
                    )
                    (target / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_manifest, encoding="utf-8")
                    res = self._run(target)
                    self.assertEqual(res.returncode, 1)
                    self.assertIn("relative path inside the repository", res.stdout)

    def test_semver_orphan_dir_fences_and_non_utf8(self) -> None:
        with self.subTest(case="malformed_semver"):
            repo = self._init_sample_repo()
            bad_ver = render_tool_manifest().replace("version: 1.0.0", "version: v1")
            (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(bad_ver, encoding="utf-8")
            r_ver = self._run(repo)
            self.assertEqual(r_ver.returncode, 1)
            self.assertIn("must match X.Y or X.Y.Z", r_ver.stdout)

        with self.subTest(case="orphan_tool_dir"):
            repo = self._init_sample_repo()
            (repo / "tools" / "orphan-tool").mkdir()
            r_orphan = self._run(repo)
            self.assertEqual(r_orphan.returncode, 1)
            self.assertIn("tools/orphan-tool: missing manifest.yaml", r_orphan.stdout)

        with self.subTest(case="missing_line1_fence"):
            repo = self._init_sample_repo()
            (repo / "skills" / "demo-skill" / "SKILL.md").write_text(
                "# Heading first\n---\nname: demo-skill\n---\n", encoding="utf-8"
            )
            r_fence = self._run(repo)
            self.assertEqual(r_fence.returncode, 1)
            self.assertIn("line 1", r_fence.stdout)

        with self.subTest(case="non_utf8_bytes"):
            repo = self._init_sample_repo()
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

    def test_lifecycle_contract_required_and_expiry_enforced(self) -> None:
        # Missing lifecycle mapping fails.
        repo = self._init_sample_repo()
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(
            render_tool_manifest(drop="lifecycle"), encoding="utf-8"
        )
        r_miss = self._run(repo)
        self.assertEqual(r_miss.returncode, 1)
        self.assertIn("requires mapping 'lifecycle'", r_miss.stdout)

        # Scalar or list lifecycle fails.
        for bad_lc in ("lifecycle: forever\n", "lifecycle:\n  - forever\n"):
            with self.subTest(bad_lifecycle=bad_lc.strip()):
                (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(
                    render_tool_manifest(drop="lifecycle") + bad_lc, encoding="utf-8"
                )
                res = self._run(repo)
                self.assertEqual(res.returncode, 1)
                self.assertIn("requires mapping 'lifecycle'", res.stdout)

        # Missing or placeholder subfields fail.
        bad_subcases = (
            ("purpose", 'purpose: ""', "missing or empty string field 'lifecycle.purpose'"),
            ("run_when", "run_when:", "missing or empty string field 'lifecycle.run_when'"),
            ("retire_when", "retire_when: TBD", "cannot be placeholder"),
            ("unknown_key", 'retire_when: Never.\n  expire_on: "2026-12-31"', "unknown field 'lifecycle.expire_on'"),
            ("bad_date_fmt", 'retire_when: Never.\n  expires_on: "2026/12/31"', "ISO YYYY-MM-DD"),
            ("bad_calendar", 'retire_when: Never.\n  expires_on: "2026-02-30"', "invalid calendar date"),
        )
        for label, repl, expected_msg in bad_subcases:
            with self.subTest(lifecycle_case=label):
                base = render_tool_manifest()
                if label == "purpose":
                    txt = base.replace("purpose: Enforce demo contract.", repl)
                elif label == "run_when":
                    txt = base.replace("run_when: Manual CLI run.", repl)
                else:
                    txt = base.replace("retire_when: Replaced by native platform check.", repl)
                (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(txt, encoding="utf-8")
                res = self._run(repo)
                self.assertEqual(res.returncode, 1, f"expected failure for {label}")
                self.assertIn(expected_msg, res.stdout)

        # Time-advance expiry check: expires_on < today fails; >= today passes.
        expiring = render_tool_manifest() + '  expires_on: "2026-12-21"\n'
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(expiring, encoding="utf-8")
        r_before = self._run(repo, "--today", "2026-12-20")
        self.assertEqual(r_before.returncode, 0, r_before.stdout)
        r_same = self._run(repo, "--today", "2026-12-21")
        self.assertEqual(r_same.returncode, 0, r_same.stdout)
        r_after = self._run(repo, "--today", "2026-12-22")
        self.assertEqual(r_after.returncode, 1)
        self.assertIn("tool expired on 2026-12-21", r_after.stdout)

        # Duplicate key and mixed list/mapping inside lifecycle are rejected cleanly.
        dup_lc = render_tool_manifest() + "  purpose: duplicate\n"
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(dup_lc, encoding="utf-8")
        r_dup = self._run(repo)
        self.assertEqual(r_dup.returncode, 1)
        self.assertIn("duplicate key 'lifecycle.purpose'", r_dup.stdout)

        mixed_lc = render_tool_manifest() + "  - stray list item\n"
        (repo / "tools" / "demo-tool" / "manifest.yaml").write_text(mixed_lc, encoding="utf-8")
        r_mix = self._run(repo)
        self.assertEqual(r_mix.returncode, 1)
        self.assertIn("expected 'key: value' mapping entry", r_mix.stdout)

    def test_real_factory_repository_passes_and_preserves_catalog_entries(self) -> None:
        r_real = self._run(FACTORY_ROOT, "--check-catalog")
        self.assertEqual(r_real.returncode, 0, r_real.stdout + r_real.stderr)
        self.assertIn("OK", r_real.stdout)
        catalog_text = (FACTORY_ROOT / "framework" / "_catalog.md").read_text(encoding="utf-8")
        self.assertIn("| `manifest-validator` | `1.0.0` | `reversible` | `framework/checks/validate_manifests.py` |", catalog_text)
        self.assertIn("| `ticket-requirements-clarify` | `1.0.0` | `reversible` | `skills/ticket-requirements-clarify/SKILL.md` |", catalog_text)

    def test_real_manifests_agree_with_pyyaml(self) -> None:
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError:
            self.skipTest("PyYAML is not installed")

        spec = importlib.util.spec_from_file_location("validate_manifests_mod", CHECK)
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        vm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vm)

        tool_manifests = sorted((FACTORY_ROOT / "tools").glob("*/manifest.yaml"))
        self.assertGreater(len(tool_manifests), 0)
        for mf in tool_manifests:
            with self.subTest(manifest=mf.relative_to(FACTORY_ROOT).as_posix()):
                text = mf.read_text(encoding="utf-8")
                self.assertEqual(vm.parse_simple_yaml(text), yaml.safe_load(text))

        skill_files = sorted((FACTORY_ROOT / "skills").glob("*/SKILL.md"))
        self.assertGreater(len(skill_files), 0)
        for sk in skill_files:
            with self.subTest(skill=sk.relative_to(FACTORY_ROOT).as_posix()):
                text = sk.read_text(encoding="utf-8")
                lines = text.splitlines()
                self.assertGreaterEqual(len(lines), 3)
                self.assertEqual(lines[0].strip(), "---")
                end_idx = next(idx for idx in range(1, len(lines)) if lines[idx].strip() == "---")
                fm_text = "\n".join(lines[1:end_idx])
                self.assertEqual(vm.extract_frontmatter(text), yaml.safe_load(fm_text))


if __name__ == "__main__":
    unittest.main()
