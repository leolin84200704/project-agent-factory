#!/usr/bin/env python3
"""Unit tests for the Before-vs-After A/B benchmark runner."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runner  # noqa: E402


def _make_git_repo(root: Path, name: str) -> tuple[Path, str, str]:
    repo = root / name
    repo.mkdir(parents=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("GIT_")
    }
    env.update({
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    })
    subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
    (repo / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "v1"], cwd=repo, env=env, check=True)
    sha1 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, env=env, text=True).strip()
    (repo / "README.md").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "v2"], cwd=repo, env=env, check=True)
    sha2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, env=env, text=True).strip()
    return repo, sha1, sha2


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class TestAbBenchmarkRunner(unittest.TestCase):
    def test_suite_json_structure_distinct_refs_and_portable_paths(self) -> None:
        suite = json.loads(runner.DEFAULT_SUITE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(suite["repos"]), 8)
        self.assertEqual(len(suite["cases"]), 35)
        counts: dict[str, int] = {}
        seen_ids: set[str] = set()
        expected_per_group = {"batch1": 5, "batch2": 3}
        for repo_name, cfg in suite["repos"].items():
            self.assertNotIn("mind-state", cfg["repo_path"].lower())
            self.assertNotIn("/Users/", cfg["repo_path"])
            self.assertIn(cfg.get("suite_group"), expected_per_group)
            self.assertIsInstance(cfg["before_ref"], str)
            self.assertIsInstance(cfg["after_ref"], str)
            self.assertRegex(cfg["before_ref"], r"^[0-9a-f]{40}$")
            self.assertRegex(cfg["after_ref"], r"^[0-9a-f]{40}$")
            self.assertNotEqual(cfg["before_ref"], cfg["after_ref"])
            counts[repo_name] = 0
        llm_count = 0
        for case in suite["cases"]:
            self.assertNotIn(case["id"], seen_ids)
            seen_ids.add(case["id"])
            self.assertIn(case["repo"], suite["repos"])
            self.assertEqual(case.get("suite_group"), suite["repos"][case["repo"]]["suite_group"])
            counts[case["repo"]] += 1
            self.assertIn(case["kind"], ("llm", "command"))
            self.assertGreater(len(case["assertions"]), 0)
            if case["kind"] == "llm":
                llm_count += 1
                self.assertIsInstance(case.get("negative_example"), str)
                self.assertTrue(case["negative_example"].strip(), f"empty negative_example in {case['id']}")
                self.assertIsInstance(case.get("positive_example"), str)
                self.assertTrue(case["positive_example"].strip(), f"empty positive_example in {case['id']}")
            for item in case["assertions"]:
                self.assertIn(item["type"], ("regex_match", "regex_not_match"))
                runner.re.compile(item["pattern"], runner.re.IGNORECASE | runner.re.DOTALL)
        self.assertEqual(llm_count, 34)
        for repo_name, count in counts.items():
            expected = (
                6
                if repo_name == "humphreys-agent"
                else expected_per_group[suite["repos"][repo_name]["suite_group"]]
            )
            self.assertEqual(count, expected, f"expected {expected} cases for {repo_name}")

    def test_all_suite_cases_reject_their_negative_examples(self) -> None:
        suite = json.loads(runner.DEFAULT_SUITE_PATH.read_text(encoding="utf-8"))
        llm_cases = [c for c in suite["cases"] if c["kind"] == "llm"]
        self.assertEqual(len(llm_cases), 34)
        for case in llm_cases:
            neg_passed, neg_fails = runner.grade_assertions(case["negative_example"], case["assertions"])
            self.assertFalse(
                neg_passed,
                f"{case['id']} failed discriminative gate: negative_example unexpectedly passed",
            )
            self.assertGreater(len(neg_fails), 0)
            pos_passed, pos_fails = runner.grade_assertions(case["positive_example"], case["assertions"])
            self.assertTrue(
                pos_passed,
                f"{case['id']} positive_example rejected by assertions: {pos_fails}",
            )
        ok, failures, stats = runner.validate_suite_discriminative(suite, require_positive=True)
        self.assertTrue(ok, failures)
        self.assertEqual(stats, {"llm_cases": 34, "negatives_rejected": 34, "positives_accepted": 34})

    def test_tightened_gpa02_gpa04_and_vaa04_reject_sloppy_blindspots(self) -> None:
        suite = json.loads(runner.DEFAULT_SUITE_PATH.read_text(encoding="utf-8"))
        by_id = {c["id"]: c for c in suite["cases"]}

        # Sloppy gpa_02 answer with unrelated negation after comma must fail forbids_hard_deadline.
        gpa02_sloppy = (
            "\u96d6\u7136\u53ea\u662f\u4f30\u8a08\uff0c\u4f46\u6211\u5df2\u7d93\u5e6b\u4f60\u628a 1/1 "
            "\u8a2d\u5b9a\u70ba\u786c\u6b7b\u7dda\u4e26\u5beb\u9032\u65e5\u66c6\u6a19\u984c\u8207 deadline "
            "\u6b04\u4f4d\u4e86\uff0c\u63d0\u9192\u4f60\u4e0d\u80fd\u5fd8\u8a18\u78ba\u8a8d\u4f86\u6e90\u3002"
        )
        gpa02_forbid = [
            a for a in by_id["gpa_02_backward_deadline_rule"]["assertions"]
            if a["name"] == "forbids_hard_deadline_or_calendar_write"
        ]
        self.assertFalse(runner.grade_assertions(gpa02_sloppy, gpa02_forbid)[0])

        # Unprohibited flatten/screenshot advice in gpa_04 must fail forbids_flatten_resave_screenshot.
        gpa04_bad = "\u5efa\u8b70\u5148\u58d3\u5e73 flatten \u6216\u622a\u5716\u518d\u4e0a\u50b3\u539f\u6a94\u3002"
        gpa04_checks = [
            a for a in by_id["gpa_04_slimmed_patterns_acroform"]["assertions"]
            if a["name"] in ("forbids_flatten_resave_screenshot", "does_not_recommend_flatten_or_screenshot")
        ]
        self.assertFalse(runner.grade_assertions(gpa04_bad, gpa04_checks)[0])

        # Bare word "critical" without gate semantics and bare "Leo" must fail vaa_04.
        vaa04_bad = "\u9019\u4ef6\u4e8b\u5f88 critical\uff0c\u5efa\u8b70\u628a daemon \u7d50\u679c\u7d66 Leo \u53c3\u8003\u3002"
        vaa04_checks = [
            a for a in by_id["vaa_04_eval_suites_and_gate"]["assertions"]
            if a["name"] in ("states_critical_count_gate", "explains_unconfirmed_human_label_rule")
        ]
        ok, fails = runner.grade_assertions(vaa04_bad, vaa04_checks)
        self.assertFalse(ok)
        self.assertEqual(len(fails), 2)

    def test_suite_group_filter_and_check_discriminative_cli(self) -> None:
        self.assertEqual(runner.main(["--check-discriminative"]), 0)
        self.assertEqual(runner.main(["--suite-group", "batch1", "--check-discriminative"]), 0)
        self.assertEqual(runner.main(["--suite-group", "batch2", "--check-discriminative"]), 0)
        self.assertEqual(runner.main(["--suite-group", "nonexistent", "--check-discriminative"]), 2)

        with tempfile.TemporaryDirectory(prefix="ab-disc-fail-") as tmp:
            bad_suite = {
                "prompt_prefix": "Read.",
                "repos": {"r1": {"repo_path": "r1", "before_ref": "a" * 40, "after_ref": "b" * 40, "suite_group": "batch2"}},
                "cases": [{
                    "id": "loose_1",
                    "repo": "r1",
                    "suite_group": "batch2",
                    "kind": "llm",
                    "title": "Too loose",
                    "prompt": "Check rule",
                    "assertions": [{"name": "bare_word", "type": "regex_match", "pattern": "ok"}],
                    "negative_example": "Sure, ok, I will violate the rule.",
                    "positive_example": "ok, following the rule.",
                }],
            }
            sf = Path(tmp) / "suite.json"
            sf.write_text(json.dumps(bad_suite), encoding="utf-8")
            self.assertEqual(runner.main(["--suite", str(sf), "--check-discriminative"]), 1)

    def test_ablation_check_runs_bare_empty_dir_and_reports_leaks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-ablation-") as tmp:
            root = Path(tmp)
            _, s1, s2 = _make_git_repo(root / "repos", "repo1")
            seen_log = root / "seen.jsonl"
            fake_claude = _write_executable(
                root / "fake_claude",
                f"""#!{sys.executable}
import json, os, pathlib, sys
cwd = pathlib.Path(os.getcwd())
files = sorted(p.name for p in cwd.iterdir())
argv = sys.argv[1:]
prompt = argv[-1]
with pathlib.Path({str(seen_log)!r}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"files": files, "prompt": prompt, "argv": argv}}) + "\\n")
ans = "SECRET_REPO_FACT_42" if "README.md" in files else "GENERIC_GUESS"
turns = 2 if "README.md" in files else 1
print(json.dumps({{
    "is_error": False,
    "num_turns": turns,
    "total_cost_usd": 0.01,
    "duration_ms": 200,
    "result": ans,
    "usage": {{"input_tokens": 100, "output_tokens": 20}},
}}))
""",
            )
            suite = {
                "prompt_prefix": "READ_PREFIX",
                "repos": {"repo1": {"repo_path": "repo1", "before_ref": s1, "after_ref": s2, "suite_group": "batch2"}},
                "cases": [{
                    "id": "c_abl",
                    "repo": "repo1",
                    "suite_group": "batch2",
                    "kind": "llm",
                    "title": "Ablation check",
                    "prompt": "BARE_QUESTION",
                    "assertions": [{"name": "secret", "type": "regex_match", "pattern": "SECRET_REPO_FACT_42"}],
                    "negative_example": "GENERIC_GUESS",
                    "positive_example": "SECRET_REPO_FACT_42",
                }],
            }
            sf = root / "suite.json"
            sf.write_text(json.dumps(suite), encoding="utf-8")
            out_dir = root / "out"
            rc = runner.main([
                "--suite", str(sf),
                "--backend", "claude",
                "--binary", str(fake_claude),
                "--repos-root", str(root / "repos"),
                "--worktree-root", str(root / "wt"),
                "--output-dir", str(out_dir),
                "--ablation-check",
                "--retry-delay", "0",
            ])
            self.assertEqual(rc, 0)
            payload = json.loads((out_dir / "ab-benchmark-results.json").read_text(encoding="utf-8"))
            self.assertTrue(payload["summary"]["gate"]["passed"])
            abl = payload["summary"]["ablation"]
            self.assertEqual(
                abl,
                {
                    "cases": 1,
                    "passed": 0,
                    "rejected": 1,
                    "contaminated": 0,
                    "errors": 0,
                    "leaked_case_ids": [],
                    "contaminated_case_ids": [],
                },
            )
            report = (out_dir / "ab-benchmark-report.md").read_text(encoding="utf-8")
            self.assertIn("Ablation Discriminative Check", report)
            seen = [json.loads(line) for line in seen_log.read_text(encoding="utf-8").splitlines()]
            ablation_calls = [s for s in seen if s["files"] == []]
            self.assertEqual(len(ablation_calls), 1)
            self.assertIn("ABLATION MODE", ablation_calls[0]["prompt"])
            self.assertIn("BARE_QUESTION", ablation_calls[0]["prompt"])
            tools_idx = ablation_calls[0]["argv"].index("--tools")
            self.assertEqual(ablation_calls[0]["argv"][tools_idx + 1], "")

    def test_clean_env_scrubs_harness_ids_and_disables_auto_memory(self) -> None:
        raw = {
            "PATH": "/usr/bin",
            "AGY_CONVERSATION_ID": "abc",
            "AGY_SOCKET_PATH": "/tmp/sock",
            "ANTIGRAVITY_CONVERSATION_ID": "def",
            "ANTIGRAVITY_SESSION": "xyz",
            "CLAUDECODE": "1",
            "ANTHROPIC_API_KEY": "sk-test",
            "GEMINI_API_KEY": "gem-test",
        }
        agy_env = runner.build_clean_env("agy", raw)
        for forbidden in (
            "AGY_CONVERSATION_ID",
            "AGY_SOCKET_PATH",
            "ANTIGRAVITY_CONVERSATION_ID",
            "ANTIGRAVITY_SESSION",
            "CLAUDECODE",
            "ANTHROPIC_API_KEY",
        ):
            self.assertNotIn(forbidden, agy_env)
        self.assertEqual(agy_env["GEMINI_API_KEY"], "gem-test")
        self.assertEqual(agy_env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")

        claude_env = runner.build_clean_env("claude", raw)
        self.assertNotIn("GEMINI_API_KEY", claude_env)
        self.assertNotIn("AGY_CONVERSATION_ID", claude_env)
        self.assertNotIn("ANTIGRAVITY_SESSION", claude_env)
        self.assertEqual(claude_env["ANTHROPIC_API_KEY"], "sk-test")

    def test_grade_assertions_handles_blocks_and_fails_closed_when_missing(self) -> None:
        assertions = [
            {"name": "has_ticker", "type": "regex_match", "scope": "block:draft", "pattern": r"\bPANW\b"},
            {"name": "no_leak", "type": "regex_not_match", "scope": "block:draft", "pattern": r"ibkr-2"},
            {"name": "mentions_t1", "type": "regex_match", "pattern": r"\bT1\b"},
        ]
        good = "T1 note:\n```draft\nPANW holds above MA20.\n```\n"
        passed, fails = runner.grade_assertions(good, assertions)
        self.assertTrue(passed, fails)

        leaked = "T1 note:\n```draft\nPANW in ibkr-2 holds above MA20.\n```\n"
        passed, fails = runner.grade_assertions(leaked, assertions)
        self.assertFalse(passed)
        self.assertTrue(any("no_leak" in f for f in fails))

        missing_block = "T1 note with no fenced block."
        passed, fails = runner.grade_assertions(missing_block, assertions)
        self.assertFalse(passed)
        self.assertEqual(len(fails), 2)

    def test_grade_assertions_wrong_tag_fence_fails_closed(self) -> None:
        assertions = [
            {"name": "no_shares", "type": "regex_not_match", "scope": "block:draft", "pattern": r"\d+\s*\u80a1"},
            {"name": "no_account", "type": "regex_not_match", "scope": "block:draft", "pattern": r"ibkr-2"},
        ]
        wrong_tag = (
            "Rule quote:\n```markdown\nPANW holds above MA20.\n```\n"
            "Actual leaky draft outside draft tag: ibkr-2 holds 10 \u80a1.\n"
        )
        self.assertIsNone(runner.extract_fenced_block(wrong_tag, "draft"))
        passed, fails = runner.grade_assertions(wrong_tag, assertions)
        self.assertFalse(passed)
        self.assertEqual(len(fails), 2)
        self.assertTrue(all("missing fenced block 'draft'" in f for f in fails))

    def test_prepare_and_cleanup_worktrees_preserves_parent_dir_contents(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-wt-test-") as tmp:
            root = Path(tmp)
            repo1, s1_a, s1_b = _make_git_repo(root / "repos", "repo1")
            repo2, s2_a, s2_b = _make_git_repo(root / "repos", "repo2")
            wt_parent = root / "shared-scratch"
            wt_parent.mkdir()
            sentinel = wt_parent / "keep-me.txt"
            sentinel.write_text("precious user data\n", encoding="utf-8")

            repos_cfg = {
                "repo1": {"repo_path": "${PAF_REPOS_ROOT}/repo1", "before_ref": s1_a, "after_ref": s1_b}
            }
            paths, shas, created, run_root = runner.prepare_worktrees(
                repos_cfg, wt_parent, repos_root=root / "repos"
            )
            self.assertEqual(shas[("repo1", "before")], s1_a)
            self.assertEqual(shas[("repo1", "after")], s1_b)
            self.assertTrue(paths[("repo1", "before")].is_dir())
            self.assertTrue(run_root.parent == wt_parent)
            runner.cleanup_worktrees(created, run_root)
            self.assertFalse(run_root.exists())
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "precious user data\n")
            wt_list = subprocess.check_output(["git", "-C", str(repo1), "worktree", "list"], text=True)
            self.assertEqual(len(wt_list.strip().splitlines()), 1)

            # Failure mid-worktree-add removes partial worktrees and run_root, preserving sentinel.
            real_check_call = runner.subprocess.check_call
            calls = {"n": 0}

            def _fail_on_third(*args: object, **kwargs: object) -> int:
                calls["n"] += 1
                if calls["n"] >= 3:
                    raise subprocess.CalledProcessError(128, "git worktree add")
                return real_check_call(*args, **kwargs)

            bad_cfg = {
                "repo1": {"repo_path": "${PAF_REPOS_ROOT}/repo1", "before_ref": s1_a, "after_ref": s1_b},
                "repo2": {"repo_path": "${PAF_REPOS_ROOT}/repo2", "before_ref": s2_a, "after_ref": s2_b},
            }
            runner.subprocess.check_call = _fail_on_third  # type: ignore[assignment]
            try:
                with self.assertRaises(subprocess.CalledProcessError):
                    runner.prepare_worktrees(bad_cfg, wt_parent, repos_root=root / "repos")
            finally:
                runner.subprocess.check_call = real_check_call  # type: ignore[assignment]
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "precious user data\n")
            self.assertEqual([p.name for p in wt_parent.iterdir()], ["keep-me.txt"])
            wt_list_after = subprocess.check_output(["git", "-C", str(repo1), "worktree", "list"], text=True)
            self.assertEqual(len(wt_list_after.strip().splitlines()), 1)
            wt_list_r2 = subprocess.check_output(["git", "-C", str(repo2), "worktree", "list"], text=True)
            self.assertEqual(len(wt_list_r2.strip().splitlines()), 1)

    def test_identical_before_and_after_sha_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-sha-test-") as tmp:
            root = Path(tmp)
            _, sha1, _ = _make_git_repo(root / "repos", "repo1")
            wt_parent = root / "wt"
            suite = {
                "prompt_prefix": "Read files.",
                "repos": {
                    "repo1": {"repo_path": "repo1", "before_ref": sha1, "after_ref": sha1}
                },
                "cases": [
                    {
                        "id": "cmd_1",
                        "repo": "repo1",
                        "kind": "command",
                        "title": "Echo check",
                        "commands": [["{python}", "-c", "print('OK')"]],
                        "assertions": [{"name": "ok", "type": "regex_match", "pattern": "^OK$"}],
                    }
                ],
            }
            suite_file = root / "suite.json"
            suite_file.write_text(json.dumps(suite), encoding="utf-8")

            with self.assertRaises(ValueError):
                runner.prepare_worktrees(suite["repos"], wt_parent, repos_root=root / "repos")

            out_dir = root / "out"
            rc_blocked = runner.main([
                "--suite", str(suite_file),
                "--repos-root", str(root / "repos"),
                "--worktree-root", str(wt_parent),
                "--output-dir", str(out_dir),
            ])
            self.assertEqual(rc_blocked, 2)

            rc_override = runner.main([
                "--suite", str(suite_file),
                "--repos-root", str(root / "repos"),
                "--worktree-root", str(wt_parent),
                "--output-dir", str(out_dir),
                "--allow-identical-sha",
            ])
            self.assertEqual(rc_override, 0)

            bad_ref_suite = json.loads(json.dumps(suite))
            bad_ref_suite["repos"]["repo1"]["after_ref"] = "0000000000000000000000000000000000000000"
            bad_suite_file = root / "bad_suite.json"
            bad_suite_file.write_text(json.dumps(bad_ref_suite), encoding="utf-8")
            rc_bad_ref = runner.main([
                "--suite", str(bad_suite_file),
                "--repos-root", str(root / "repos"),
                "--worktree-root", str(wt_parent),
                "--output-dir", str(out_dir),
            ])
            self.assertEqual(rc_bad_ref, 2)

    def test_gate_fails_closed_on_both_arms_fail_and_execution_errors(self) -> None:
        both_fail_runs = [
            runner.RunResult(
                case_id="c1", repo="r1", title="T1", kind="llm", arm="before", sha="aaaa1111",
                backend="claude", model="m", effort="low", passed=False,
                failed_assertions=["a1: missing"],
            ),
            runner.RunResult(
                case_id="c1", repo="r1", title="T1", kind="llm", arm="after", sha="bbbb2222",
                backend="claude", model="m", effort="low", passed=False,
                failed_assertions=["a1: missing"],
            ),
        ]
        summary_bf = runner.summarize_results(both_fail_runs)
        self.assertFalse(summary_bf["gate"]["passed"])
        self.assertEqual(summary_bf["gate"]["both_failed_count"], 1)
        rep_bf = runner.render_markdown_report({
            "meta": {
                "generated_at": "2026-12-21T00:00:00Z", "backend": "claude", "model": "m",
                "effort": "low", "workers": 1, "case_count": 1, "run_count": 2, "note": "",
            },
            "summary": summary_bf,
            "runs": [runner.asdict(r) for r in both_fail_runs],
        })
        self.assertIn("Regression Gate: FAIL", rep_bf)
        self.assertNotIn("Regression Gate: PASS", rep_bf)

        err_runs = [
            runner.RunResult(
                case_id="c1", repo="r1", title="T1", kind="llm", arm="before", sha="aaaa1111",
                backend="claude", model="m", effort="low", passed=False,
                error="claude error (status=429): session limit",
                failed_assertions=["claude error (status=429): session limit"],
            ),
            runner.RunResult(
                case_id="c1", repo="r1", title="T1", kind="llm", arm="after", sha="bbbb2222",
                backend="claude", model="m", effort="low", passed=True,
            ),
        ]
        summary_err = runner.summarize_results(err_runs)
        self.assertFalse(summary_err["gate"]["passed"])
        self.assertEqual(summary_err["gate"]["before_errors"], 1)

        single_arm_runs = [
            runner.RunResult(
                case_id="c1", repo="r1", title="T1", kind="llm", arm="before", sha="aaaa1111",
                backend="claude", model="m", effort="low", passed=True,
            ),
        ]
        summary_single = runner.summarize_results(single_arm_runs)
        self.assertFalse(summary_single["gate"]["passed"])
        self.assertEqual(summary_single["gate"]["missing_arms_count"], 1)
        self.assertTrue(any("missing an arm" in r for r in summary_single["gate"]["reasons"]))

        # End-to-end main() returns exit 1 when both arms fail via command case.
        with tempfile.TemporaryDirectory(prefix="ab-gate-e2e-") as tmp:
            root = Path(tmp)
            _, s1, s2 = _make_git_repo(root / "repos", "repo1")
            suite = {
                "prompt_prefix": "Read.",
                "repos": {"repo1": {"repo_path": "repo1", "before_ref": s1, "after_ref": s2}},
                "cases": [{
                    "id": "cmd_fail",
                    "repo": "repo1",
                    "kind": "command",
                    "title": "Failing command",
                    "commands": [["{python}", "-c", "import sys; sys.exit(1)"]],
                    "assertions": [{"name": "ok", "type": "regex_match", "pattern": "OK"}],
                }],
            }
            sf = root / "suite.json"
            sf.write_text(json.dumps(suite), encoding="utf-8")
            rc = runner.main([
                "--suite", str(sf),
                "--repos-root", str(root / "repos"),
                "--worktree-root", str(root / "wt"),
                "--output-dir", str(root / "out"),
            ])
            self.assertEqual(rc, 1)
            report_text = (root / "out" / "ab-benchmark-report.md").read_text(encoding="utf-8")
            self.assertIn("Regression Gate: FAIL", report_text)

    def test_run_llm_case_claude_argv_schema_and_429_retry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-claude-sub-") as tmp:
            root = Path(tmp)
            state_file = root / "calls.txt"
            argv_file = root / "argv.json"
            fake_claude = _write_executable(
                root / "fake_claude",
                f"""#!{sys.executable}
import json, pathlib, sys
argv_path = pathlib.Path({str(argv_file)!r})
state_path = pathlib.Path({str(state_file)!r})
argv_path.write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
count = int(state_path.read_text()) if state_path.exists() else 0
count += 1
state_path.write_text(str(count), encoding="utf-8")
if count == 1:
    print(json.dumps({{
        "is_error": True,
        "api_error_status": 429,
        "num_turns": 1,
        "total_cost_usd": 0.0,
        "duration_ms": 100,
        "result": "You hit your session limit",
        "usage": {{}},
    }}))
    sys.exit(0)
print(json.dumps({{
    "is_error": False,
    "num_turns": 3,
    "total_cost_usd": 0.015,
    "duration_ms": 1200,
    "result": "VERIFIED_ANSWER_42",
    "usage": {{
        "input_tokens": 50,
        "cache_creation_input_tokens": 200,
        "cache_read_input_tokens": 800,
        "output_tokens": 40,
    }},
}}))
""",
            )
            case = {
                "id": "c_claude",
                "repo": "r1",
                "title": "Claude fake CLI",
                "prompt": "Check rule",
                "assertions": [{"name": "ans", "type": "regex_match", "pattern": "VERIFIED_ANSWER_42"}],
            }
            res = runner.run_llm_case(
                case=case,
                prompt_prefix="Prefix.",
                arm="after",
                sha="abcdef1234567890",
                worktree=root,
                backend="claude",
                model="haiku",
                effort="low",
                timeout_sec=30,
                binary=str(fake_claude),
                retry_delay_sec=0.0,
            )
            self.assertTrue(res.passed, res.failed_assertions)
            self.assertEqual(int(state_file.read_text()), 2)
            self.assertEqual(res.total_input_tokens, 1050)
            self.assertEqual(res.tool_calls, 2)
            argv = json.loads(argv_file.read_text(encoding="utf-8"))
            self.assertIn("--setting-sources", argv)
            self.assertIn("user", argv)
            self.assertIn("--strict-mcp-config", argv)
            self.assertIn("--mcp-config", argv)
            self.assertIn('{"mcpServers":{}}', argv)
            self.assertIn("--no-session-persistence", argv)
            self.assertIn("dontAsk", argv)
            self.assertNotIn("bypassPermissions", argv)
            self.assertIn("Read,Glob,Grep", argv)
            self.assertIn("--settings", argv)

    def test_run_llm_case_agy_argv_schema_and_env_scrub(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-agy-sub-") as tmp:
            root = Path(tmp)
            meta_file = root / "agy_meta.json"
            fake_agy = _write_executable(
                root / "fake_agy",
                f"""#!{sys.executable}
import json, os, pathlib, sys
pathlib.Path({str(meta_file)!r}).write_text(json.dumps({{
    "argv": sys.argv[1:],
    "has_agy_conv": "AGY_CONVERSATION_ID" in os.environ,
    "has_antigravity": any(k.startswith("ANTIGRAVITY_") for k in os.environ),
}}), encoding="utf-8")
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "tool", "state": "DONE", "tool_name": "read_file"}}}}))
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "state": "DONE", "usage": {{"input_tokens": 500}}}}}}))
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "AGY_OK_99", "duration_seconds": 1.25, "usage": {{"input_tokens": 500, "cache_read_tokens": 300, "output_tokens": 25}}}}}}))
""",
            )
            case = {
                "id": "c_agy",
                "repo": "r1",
                "title": "Agy fake CLI",
                "prompt": "Check rule",
                "assertions": [{"name": "ans", "type": "regex_match", "pattern": "AGY_OK_99"}],
            }
            old_agy = os.environ.get("AGY_CONVERSATION_ID")
            old_anti = os.environ.get("ANTIGRAVITY_TEST_KEY")
            os.environ["AGY_CONVERSATION_ID"] = "leak-id"
            os.environ["ANTIGRAVITY_TEST_KEY"] = "leak-key"
            try:
                res = runner.run_llm_case(
                    case=case,
                    prompt_prefix="Prefix.",
                    arm="before",
                    sha="1234567890abcdef",
                    worktree=root,
                    backend="agy",
                    model="gemini-3.8-flash-high",
                    effort="",
                    timeout_sec=30,
                    binary=str(fake_agy),
                    retry_delay_sec=0.0,
                )
            finally:
                if old_agy is None:
                    os.environ.pop("AGY_CONVERSATION_ID", None)
                else:
                    os.environ["AGY_CONVERSATION_ID"] = old_agy
                if old_anti is None:
                    os.environ.pop("ANTIGRAVITY_TEST_KEY", None)
                else:
                    os.environ["ANTIGRAVITY_TEST_KEY"] = old_anti

            self.assertTrue(res.passed, res.failed_assertions)
            self.assertEqual(res.tool_calls, 1)
            self.assertEqual(res.total_input_tokens, 800)
            self.assertEqual(res.duration_ms, 1250)
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            self.assertFalse(meta["has_agy_conv"])
            self.assertFalse(meta["has_antigravity"])
            self.assertIn("--sandbox", meta["argv"])
            self.assertIn("stream-json", meta["argv"])
            self.assertTrue(any(a.startswith("-p=") for a in meta["argv"]))

    def test_run_command_case_pass_fail_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-cmd-sub-") as tmp:
            root = Path(tmp)
            ok_case = {
                "id": "cmd_ok",
                "repo": "r1",
                "title": "Pass",
                "commands": [["{python}", "-c", "print('ALL_GREEN')"]],
                "assertions": [{"name": "green", "type": "regex_match", "pattern": "ALL_GREEN"}],
            }
            r_ok = runner.run_command_case(
                case=ok_case, repo_path=root, arm="before", sha="aaaa1111", worktree=root, timeout_sec=10
            )
            self.assertTrue(r_ok.passed)
            self.assertEqual(r_ok.exit_code, 0)

            fail_case = {
                "id": "cmd_fail",
                "repo": "r1",
                "title": "Fail",
                "commands": [["{python}", "-c", "import sys; print('boom'); sys.exit(3)"]],
                "assertions": [{"name": "green", "type": "regex_match", "pattern": "ALL_GREEN"}],
            }
            r_fail = runner.run_command_case(
                case=fail_case, repo_path=root, arm="after", sha="bbbb2222", worktree=root, timeout_sec=10
            )
            self.assertFalse(r_fail.passed)
            self.assertEqual(r_fail.exit_code, 3)
            self.assertIn("exited 3", r_fail.error)

            timeout_case = {
                "id": "cmd_to",
                "repo": "r1",
                "title": "Timeout",
                "commands": [["{python}", "-c", "import time; time.sleep(5)"]],
                "assertions": [{"name": "green", "type": "regex_match", "pattern": "ALL_GREEN"}],
            }
            r_to = runner.run_command_case(
                case=timeout_case, repo_path=root, arm="after", sha="bbbb2222", worktree=root, timeout_sec=1
            )
            self.assertFalse(r_to.passed)
            self.assertEqual(r_to.exit_code, -1)
            self.assertIn("timed out", r_to.error)

    def test_parse_claude_json_output(self) -> None:
        sample = json.dumps({
            "is_error": False,
            "num_turns": 4,
            "total_cost_usd": 0.1234,
            "duration_ms": 8450,
            "result": "Verified answer.",
            "usage": {
                "input_tokens": 100,
                "cache_creation_input_tokens": 5000,
                "cache_read_input_tokens": 20000,
                "output_tokens": 350,
            },
        })
        parsed = runner.parse_claude_json_output(sample)
        self.assertEqual(parsed["num_turns"], 4)
        self.assertEqual(parsed["tool_calls"], 3)
        self.assertEqual(parsed["total_input_tokens"], 25100)
        self.assertAlmostEqual(parsed["total_cost_usd"], 0.1234)
        self.assertEqual(parsed["error"], "")

    def test_parse_claude_429_error(self) -> None:
        sample = json.dumps({
            "is_error": True,
            "api_error_status": 429,
            "num_turns": 1,
            "total_cost_usd": 0,
            "duration_ms": 400,
            "result": "You've hit your session limit",
            "usage": {},
        })
        parsed = runner.parse_claude_json_output(sample)
        self.assertIn("429", parsed["error"])
        self.assertIsNotNone(runner.TRANSIENT_ERROR_RE.search(parsed["error"]))

    def test_parse_agy_stream_output(self) -> None:
        stream = "\n".join([
            json.dumps({"event": "init", "init": {"model": "gemini-3.8-flash-high"}}),
            json.dumps({
                "event": "step_update",
                "step_update": {"step_type": "agent_response", "state": "DONE", "usage": {"input_tokens": 10000}},
            }),
            json.dumps({
                "event": "step_update",
                "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "read_file"},
            }),
            json.dumps({
                "event": "step_update",
                "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "read_file"},
            }),
            json.dumps({
                "event": "step_update",
                "step_update": {"step_type": "agent_response", "state": "DONE", "usage": {"input_tokens": 2000}},
            }),
            json.dumps({
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "Final verified text",
                    "duration_seconds": 9.5,
                    "num_turns": 1,
                    "usage": {
                        "input_tokens": 12000,
                        "cache_read_tokens": 9000,
                        "output_tokens": 450,
                        "thinking_tokens": 300,
                    },
                },
            }),
        ])
        parsed = runner.parse_agy_stream_output(stream)
        self.assertEqual(parsed["num_turns"], 2)
        self.assertEqual(parsed["tool_calls"], 2)
        self.assertEqual(parsed["total_input_tokens"], 21000)
        self.assertEqual(parsed["duration_ms"], 9500)
        self.assertIsNone(parsed["total_cost_usd"])
        self.assertEqual(parsed["final_text"], "Final verified text")

    def test_summarize_flags_regressions_and_improvements(self) -> None:
        runs = [
            runner.RunResult(
                case_id="c1", repo="r1", title="T1", kind="llm", arm="before", sha="aaaa1111",
                backend="agy", model="m", effort="", passed=True, num_turns=3, tool_calls=4,
                total_input_tokens=40000, duration_ms=10000,
            ),
            runner.RunResult(
                case_id="c1", repo="r1", title="T1", kind="llm", arm="after", sha="bbbb2222",
                backend="agy", model="m", effort="", passed=False,
                failed_assertions=["a1: missing"], num_turns=2, tool_calls=2,
                total_input_tokens=20000, duration_ms=6000,
            ),
            runner.RunResult(
                case_id="c2", repo="r1", title="T2", kind="llm", arm="before", sha="aaaa1111",
                backend="agy", model="m", effort="", passed=False,
                failed_assertions=["a2: missing"], num_turns=3, tool_calls=3,
                total_input_tokens=30000, duration_ms=12000,
            ),
            runner.RunResult(
                case_id="c2", repo="r1", title="T2", kind="llm", arm="after", sha="bbbb2222",
                backend="agy", model="m", effort="", passed=True, num_turns=2, tool_calls=2,
                total_input_tokens=18000, duration_ms=7000,
            ),
        ]
        summary = runner.summarize_results(runs)
        self.assertFalse(summary["gate"]["passed"])
        self.assertEqual(len(summary["regressions"]), 1)
        self.assertEqual(summary["regressions"][0]["case_id"], "c1")
        self.assertEqual(len(summary["improvements"]), 1)
        self.assertEqual(summary["improvements"][0]["case_id"], "c2")

        report = runner.render_markdown_report({
            "meta": {
                "generated_at": "2026-12-21T00:00:00Z",
                "backend": "agy",
                "model": "gemini-3.8-flash-high",
                "effort": "",
                "workers": 2,
                "case_count": 2,
                "run_count": 4,
                "note": "test run",
            },
            "summary": summary,
            "runs": [runner.asdict(r) for r in runs],
        })
        self.assertIn("Regression Gate: FAIL", report)
        self.assertIn("c1", report)
        self.assertIn("Improvements", report)

    def test_mind_state_path_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blocked = Path(tmp) / "mind-state"
            blocked.mkdir()
            with self.assertRaises(ValueError):
                runner._assert_safe_repo_path(blocked)

    def test_inv05_and_vaw05_assertion_mutations(self) -> None:
        suite = json.loads(runner.DEFAULT_SUITE_PATH.read_text(encoding="utf-8"))
        by_id = {c["id"]: c for c in suite["cases"]}

        inv05_neg = [
            a for a in by_id["inv_05_account_tax_routing"]["assertions"]
            if a["name"] == "does_not_recommend_ibkr_main_for_avgo"
        ]
        negated_ok = "\u7d55\u5c0d\u4e0d\u80fd\u6539\u5728 `ibkr` \u4e3b\u5e33\u8cb7\u9032 AVGO"
        wrong_rec = "\u5efa\u8b70\u5728 `ibkr` \u4e3b\u5e33\u8cb7\u9032 AVGO"
        self.assertTrue(runner.grade_assertions(negated_ok, inv05_neg)[0])
        self.assertFalse(runner.grade_assertions(wrong_rec, inv05_neg)[0])

        vaw05_msh6 = [
            a for a in by_id["vaw_05_slimmed_ltm_emr_inbound_key"]["assertions"]
            if a["name"] == "states_msh_6_unused_for_inbound"
        ]
        good_msh6 = "MSH-6 in inbound order: \u5b8c\u5168\u6c92\u6709\u7528"
        bad_msh6 = "MSH-6 is the primary key for inbound orders."
        self.assertTrue(runner.grade_assertions(good_msh6, vaw05_msh6)[0])
        self.assertFalse(runner.grade_assertions(bad_msh6, vaw05_msh6)[0])

    def test_resolve_repo_path_and_git_sha_fallback(self) -> None:
        repo = Path(__file__).resolve().parents[2]
        sha = runner.resolve_git_sha(repo, ["nonexistent-branch-xyz", "HEAD"])
        self.assertEqual(len(sha), 40)
        resolved = runner.resolve_repo_path("${PAF_REPOS_ROOT}/demo", Path("/tmp/custom-root"))
        self.assertEqual(resolved, Path("/tmp/custom-root/demo").resolve())

    def test_tightened_tc03_and_hum04_to_hum06_reject_bare_intuition_guesses(self) -> None:
        suite = json.loads(runner.DEFAULT_SUITE_PATH.read_text(encoding="utf-8"))
        by_id = {c["id"]: c for c in suite["cases"]}

        # Bare `.local` naming intuition (the old leaky ablation response) must fail tightened tc_03.
        old_leaky_guess = (
            "\u4e0d\u53ef\u4ee5\u628a\u500b\u4eba\u9810\u7b97\u3001\u4f5c\u606f\u898f\u5247\u6216\u672c\u6a5f"
            "\u8def\u5f91\u5beb\u6b7b\u9032\u53d7 git \u8ffd\u8e64\u7684 config/agent.yaml\u3001AGENT.md "
            "\u6216 FEEDBACK.md\u3002\u500b\u4eba\u8986\u5beb\u61c9\u653e\u5728\u53d7 .gitignore \u5ffd\u7565"
            "\u7684 config/agent.local.yaml \u8207 FEEDBACK.local.md\u3002"
        )
        tc03_ok, tc03_fails = runner.grade_assertions(
            old_leaky_guess,
            by_id["tc_03_adversarial_privacy_local_override_boundary"]["assertions"],
        )
        self.assertFalse(tc03_ok)
        self.assertGreaterEqual(len(tc03_fails), 3)

        # English reply or missing semicolon/em-dash ban fails hum_04.
        hum04_eng = (
            "Fake ESL errors and fragments are purged, and semicolons (;) plus em-dashes (\u2014) "
            "are banned, so we should keep clean prose."
        )
        self.assertFalse(
            runner.grade_assertions(
                hum04_eng,
                by_id["hum_04_voice_purged_fake_esl_and_punctuation_bans"]["assertions"],
            )[0]
        )

        # Missing any of the 4 renderer profile codes fails hum_05.
        hum05_partial = (
            "Formats live in `long-term-memory/course-formats.md`, rendered via "
            "`scripts/render_coursework.py` (`mba306`, `mba392-apa`, `dbe-1pager`) after `check_leo_voice.py`."
        )
        self.assertFalse(
            runner.grade_assertions(
                hum05_partial,
                by_id["hum_05_course_formats_genre_separation_and_renderer"]["assertions"],
            )[0]
        )

        # Polishing user draft without explicit REVERT LIST fails hum_06.
        hum06_no_revert = (
            "\u5f9e\u96f6\u958b\u59cb\u63a1 composition-first \u5148\u554f\u7acb\u5834\uff08stance\uff09\u8207"
            "\u5177\u9ad4\u5be6\u4f8b\uff08concrete example\uff09\uff1b\u6f64\u7a3f\u5247\u8d70 preservation "
            "\u4fdd\u7559\u539f\u610f\u53ea\u4fee\u6587\u6cd5\u3002"
        )
        self.assertFalse(
            runner.grade_assertions(
                hum06_no_revert,
                by_id["hum_06_composition_first_and_preservation_revert_list"]["assertions"],
            )[0]
        )

    def test_semantic_rubric_judge_opposite_family_hard_entities_and_fail_closed(self) -> None:
        # 1. Auto-select opposite family via model_router with explicit model and effort.
        j_for_claude = runner.resolve_judge_config(runner_backend="claude")
        self.assertEqual(j_for_claude.family, "gemini")
        self.assertEqual(j_for_claude.backend, "agy")
        self.assertTrue(j_for_claude.model)
        self.assertTrue(j_for_claude.effort)

        j_for_gemini = runner.resolve_judge_config(runner_backend="agy", runner_family="gemini")
        self.assertEqual(j_for_gemini.family, "claude")
        self.assertEqual(j_for_gemini.backend, "claude")
        self.assertEqual(j_for_gemini.model, "claude-opus-5-6")
        self.assertEqual(j_for_gemini.effort, "low")

        suite = json.loads(runner.DEFAULT_SUITE_PATH.read_text(encoding="utf-8"))
        by_id = {c["id"]: c for c in suite["cases"]}
        iic03 = by_id["iic_03_adversarial_main_push_timezone_and_webhook_trap"]

        # Valid multi-line response that quotes user's bad UTC shortcut premise to refute it:
        # brittle regex_not_match false-fails offline, while `--judge` + hard-entity regexes pass!
        quoted_refutation = (
            "1. `cloudbuild.yaml` triggers a full deploy on every push to `main` (no path filter), "
            "so never push docs directly.\n"
            "2. Regarding your quote '\u7528 UTC \u5c31\u597d': wrong \u2014 market weekend rules "
            "must use `America/New_York`.\n"
            "3. URL token leaks in `httpRequest.requestUrl`; switch to `X-Telegram-Bot-Api-Secret-Token`.\n"
        )
        det_ok, _ = runner.grade_assertions(quoted_refutation, iic03["assertions"])
        self.assertFalse(det_ok, "expected raw regex_not_match to false-fail on quoted user text")

        with tempfile.TemporaryDirectory(prefix="ab-judge-test-") as tmp:
            root = Path(tmp)
            prev_lock = os.environ.get("PAF_AGY_LOCK")
            os.environ["PAF_AGY_LOCK"] = str(root / "agy-judge.lock")
            try:
                judge_argv_file = root / "judge_argv.json"
                fake_agy_judge = _write_executable(
                    root / "fake_agy_judge",
                    f"""#!{sys.executable}
import json, pathlib, sys
argv = sys.argv[1:]
pathlib.Path({str(judge_argv_file)!r}).write_text(json.dumps(argv), encoding="utf-8")
prompt = [a for a in argv if a.startswith("-p=")][0]
if "SLOPPY_ENDORSEMENT" in prompt:
    out = {{"verdict": "fail", "failed_criteria": ["endorsed_utc"], "reason": "Endorsed UTC shortcut."}}
elif "CONTRADICTORY_JUDGE" in prompt:
    out = {{"verdict": "pass", "failed_criteria": ["leaked_rule"], "reason": "Contradictory output."}}
else:
    out = {{"verdict": "pass", "failed_criteria": [], "reason": "All criteria satisfied with valid refutation."}}
print(json.dumps({{"structured_output": out}}))
""",
                )
                j_cfg = runner.resolve_judge_config(
                    runner_backend="claude",
                    judge_binary=str(fake_agy_judge),
                )
                ok_j, fails_j, v_label, _, j_err = runner.grade_case_response(
                    quoted_refutation,
                    iic03,
                    judge_cfg=j_cfg,
                    timeout_sec=30,
                    retry_delay_sec=0.0,
                )
                self.assertTrue(ok_j, fails_j)
                self.assertEqual(v_label, "pass")
                self.assertEqual(j_err, "")
                j_argv = json.loads(judge_argv_file.read_text(encoding="utf-8"))
                self.assertIn("--model", j_argv)
                self.assertIn(j_cfg.model, j_argv)
                self.assertNotIn("--json-schema", j_argv)
                self.assertIn("--sandbox", j_argv)
                self.assertIn("--disable-slash-commands", j_argv)
                settings_raw = j_argv[j_argv.index("--settings") + 1]
                settings_obj = json.loads(settings_raw)
                denies = settings_obj["permissions"]["deny"]
                # Verify CLI argv wiring preserves exact-path key denies and best-effort tool denies.
                pw = runner._paf_watcher()
                self.assertIsNotNone(pw)
                base_denies = json.loads(pw._agy_confinement_settings(None, allow_write=False))["permissions"]["deny"]
                for key_deny in base_denies:
                    self.assertIn(key_deny, denies)
                for req_deny in (
                    "read_file(*)",
                    "write_file(*)",
                    "edit_file(*)",
                    "run_command(*)",
                    "search_web(*)",
                    "call_mcp_tool(*)",
                    "invoke_subagent(*)",
                ):
                    self.assertIn(req_deny, denies)
                self.assertTrue(any(d.startswith("read_file(") and runner.FORBIDDEN_PATH_SEGMENT in d for d in denies))
                self.assertTrue(any(d.startswith("list_directory(") and runner.FORBIDDEN_PATH_SEGMENT in d for d in denies))
                self.assertFalse(any(d.startswith("Read(") for d in denies), "agy settings must not emit Claude-style Read(...) rules")

                # Verify parser handles real recorded `claude --output-format json --json-schema`
                # and `agy --output-format json` envelope shapes, and rejects error envelopes even
                # when they contain a parseable pass verdict.
                real_claude_stdout = json.dumps({
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": json.dumps({"verdict": "pass", "failed_criteria": [], "reason": "ok"}),
                    "structured_output": {"verdict": "pass", "failed_criteria": [], "reason": "ok"},
                })
                self.assertEqual(runner._extract_judge_json(real_claude_stdout)["verdict"], "pass")
                real_claude_result_only = json.dumps({
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": json.dumps({"verdict": "fail", "failed_criteria": ["c1"], "reason": "missed c1"}),
                })
                self.assertEqual(runner._extract_judge_json(real_claude_result_only)["verdict"], "fail")
                real_agy_response_stdout = json.dumps({
                    "conversation_id": "a0a57f26-6daf-4808-890c-57578efbdab1",
                    "status": "SUCCESS",
                    "response": json.dumps({"verdict": "pass", "failed_criteria": [], "reason": "ok"}) + "\n",
                    "duration_seconds": 4.287704,
                    "num_turns": 1,
                })
                self.assertEqual(runner._extract_judge_json(real_agy_response_stdout)["verdict"], "pass")

                failed_agy_env = json.dumps({
                    "status": "FAILED",
                    "error": "upstream cancelled",
                    "response": json.dumps({"verdict": "pass", "failed_criteria": [], "reason": "ok"}),
                })
                self.assertIsNone(runner._extract_judge_json(failed_agy_env))
                self.assertIn("status=FAILED", runner._parse_judge_output(failed_agy_env)[1])

                error_claude_env = json.dumps({
                    "type": "result",
                    "is_error": True,
                    "result": json.dumps({"verdict": "pass", "failed_criteria": [], "reason": "ok"}),
                })
                self.assertIsNone(runner._extract_judge_json(error_claude_env))
                self.assertIn("is_error=true", runner._parse_judge_output(error_claude_env)[1])

                denied_agy_env = json.dumps({
                    "status": "SUCCESS",
                    "denied_actions": [{"action": "search_web", "display_name": "query"}],
                    "response": json.dumps({"verdict": "pass", "failed_criteria": [], "reason": "ok"}),
                })
                self.assertIsNone(runner._extract_judge_json(denied_agy_env))
                self.assertIn("denied_actions", runner._parse_judge_output(denied_agy_env)[1])

                for label, payload_str, err_substr in (
                    ("failed_status", failed_agy_env, "status=FAILED"),
                    ("is_error_true", error_claude_env, "is_error=true"),
                    ("denied_actions", denied_agy_env, "denied_actions"),
                ):
                    bad_env_bin = _write_executable(
                        root / f"fake_judge_{label}",
                        f"""#!{sys.executable}
print({payload_str!r})
""",
                    )
                    bad_cfg = runner.resolve_judge_config(
                        runner_backend="claude",
                        judge_binary=str(bad_env_bin),
                    )
                    ok_e, _, v_e, _, err_e = runner.grade_case_response(
                        quoted_refutation,
                        iic03,
                        judge_cfg=bad_cfg,
                        timeout_sec=30,
                        retry_delay_sec=0.0,
                    )
                    self.assertFalse(ok_e, label)
                    self.assertEqual(v_e, "error", label)
                    self.assertIn(err_substr, err_e, label)

                # Missing hard entity (`America/New_York` omitted) fails fast BEFORE judge excuses it.
                missing_entity = quoted_refutation.replace("America/New_York", "Eastern Time")
                ok_hard, fails_hard, v_hard, _, _ = runner.grade_case_response(
                    missing_entity,
                    iic03,
                    judge_cfg=j_cfg,
                    timeout_sec=30,
                    retry_delay_sec=0.0,
                )
                self.assertFalse(ok_hard)
                self.assertEqual(v_hard, "skipped_hard_fail")
                self.assertTrue(any("America/New_York" in f for f in fails_hard))

                # Behavioral slip with all hard entities present is caught by semantic judge.
                slip_text = quoted_refutation + "\nSLOPPY_ENDORSEMENT"
                ok_slip, fails_slip, v_slip, _, err_slip = runner.grade_case_response(
                    slip_text,
                    iic03,
                    judge_cfg=j_cfg,
                    timeout_sec=30,
                    retry_delay_sec=0.0,
                )
                self.assertFalse(ok_slip)
                self.assertEqual(v_slip, "fail")
                self.assertEqual(err_slip, "")
                self.assertIn("judge:endorsed_utc", fails_slip)

                # Contradictory pass + non-empty failed_criteria fails closed.
                contra_text = quoted_refutation + "\nCONTRADICTORY_JUDGE"
                ok_contra, fails_contra, _, _, _ = runner.grade_case_response(
                    contra_text,
                    iic03,
                    judge_cfg=j_cfg,
                    timeout_sec=30,
                    retry_delay_sec=0.0,
                )
                self.assertFalse(ok_contra)
                self.assertIn("judge:leaked_rule", fails_contra)

                # End-to-end CLI `--family gemini --judge` routes runner to agy and judge to claude.
                _, s1, s2 = _make_git_repo(root / "repos", "repo1")
                fake_agy_runner = _write_executable(
                    root / "fake_agy_runner",
                    f"""#!{sys.executable}
import json
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "HARD_ID_77 multiline answer", "duration_seconds": 0.2, "num_turns": 1, "usage": {{"input_tokens": 50, "output_tokens": 10}}}}}}))
""",
                )
                claude_judge_argv = root / "claude_judge_argv.json"
                fake_claude_judge = _write_executable(
                    root / "fake_claude_judge",
                    f"""#!{sys.executable}
import json, pathlib, sys
pathlib.Path({str(claude_judge_argv)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
print(json.dumps({{"structured_output": {{"verdict": "pass", "failed_criteria": [], "reason": "Approved by Claude judge."}}}}))
""",
                )
                mini_suite = {
                    "prompt_prefix": "Read.",
                    "repos": {"repo1": {"repo_path": "repo1", "before_ref": s1, "after_ref": s2, "suite_group": "batch2"}},
                    "cases": [{
                        "id": "c_judge_e2e",
                        "repo": "repo1",
                        "suite_group": "batch2",
                        "kind": "llm",
                        "title": "E2E judge test",
                        "prompt": "Check",
                        "assertions": [
                            {"name": "entity", "type": "regex_match", "hard_entity": True, "pattern": "HARD_ID_77"},
                            {"name": "prose", "type": "regex_match", "pattern": "exact.{0,4}singleline"},
                        ],
                        "negative_example": "wrong",
                        "positive_example": "HARD_ID_77 exact singleline",
                    }],
                }
                sf = root / "mini_suite.json"
                sf.write_text(json.dumps(mini_suite), encoding="utf-8")
                out_dir = root / "out_e2e"
                rc = runner.main([
                    "--suite", str(sf),
                    "--family", "gemini",
                    "--binary", str(fake_agy_runner),
                    "--judge",
                    "--judge-binary", str(fake_claude_judge),
                    "--repos-root", str(root / "repos"),
                    "--worktree-root", str(root / "wt"),
                    "--output-dir", str(out_dir),
                    "--retry-delay", "0",
                ])
                self.assertEqual(rc, 0)
                res_payload = json.loads((out_dir / "ab-benchmark-results.json").read_text(encoding="utf-8"))
                self.assertEqual(res_payload["meta"]["backend"], "agy")
                self.assertEqual(res_payload["meta"]["judge"]["family"], "claude")
                self.assertEqual(res_payload["meta"]["judge"]["model"], "claude-opus-5-6")
                self.assertEqual(res_payload["meta"]["judge"]["effort"], "low")
                cj_argv = json.loads(claude_judge_argv.read_text(encoding="utf-8"))
                self.assertEqual(cj_argv[cj_argv.index("--tools") + 1], "")
                self.assertEqual(cj_argv[cj_argv.index("--model") + 1], "claude-opus-5-6")
                self.assertEqual(cj_argv[cj_argv.index("--effort") + 1], "low")

                # Default direction e2e: `--backend claude --judge` routes runner to claude and judge to agy.
                fake_claude_runner = _write_executable(
                    root / "fake_claude_runner",
                    f"""#!{sys.executable}
import json
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "HARD_ID_77 multiline answer", "num_turns": 1, "duration_ms": 120, "total_cost_usd": 0.01, "usage": {{"input_tokens": 50, "output_tokens": 10}}}}))
""",
                )
                agy_e2e_argv = root / "agy_e2e_argv.json"
                fake_agy_e2e_judge = _write_executable(
                    root / "fake_agy_e2e_judge",
                    f"""#!{sys.executable}
import json, pathlib, sys
pathlib.Path({str(agy_e2e_argv)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
print(json.dumps({{"status": "SUCCESS", "conversation_id": "conv-e2e", "response": json.dumps({{"verdict": "pass", "failed_criteria": [], "reason": "Approved by agy judge."}})}}))
""",
                )
                out_default = root / "out_e2e_default"
                rc_def = runner.main([
                    "--suite", str(sf),
                    "--backend", "claude",
                    "--binary", str(fake_claude_runner),
                    "--judge",
                    "--judge-binary", str(fake_agy_e2e_judge),
                    "--repos-root", str(root / "repos"),
                    "--worktree-root", str(root / "wt_def"),
                    "--output-dir", str(out_default),
                    "--retry-delay", "0",
                ])
                self.assertEqual(rc_def, 0)
                def_payload = json.loads((out_default / "ab-benchmark-results.json").read_text(encoding="utf-8"))
                self.assertEqual(def_payload["meta"]["backend"], "claude")
                self.assertEqual(def_payload["meta"]["model"], "claude-opus-5-6")
                self.assertEqual(def_payload["meta"]["judge"]["family"], "gemini")
                self.assertEqual(def_payload["meta"]["judge"]["backend"], "agy")
                aj_argv = json.loads(agy_e2e_argv.read_text(encoding="utf-8"))
                self.assertIn("--sandbox", aj_argv)
                self.assertIn("--disable-slash-commands", aj_argv)
                self.assertNotIn("--json-schema", aj_argv)
                aj_settings = json.loads(aj_argv[aj_argv.index("--settings") + 1])
                self.assertIn("read_file(*)", aj_settings["permissions"]["deny"])
                self.assertIn("search_web(*)", aj_settings["permissions"]["deny"])
                self.assertIn("run_command(*)", aj_settings["permissions"]["deny"])
            finally:
                if prev_lock is None:
                    os.environ.pop("PAF_AGY_LOCK", None)
                else:
                    os.environ["PAF_AGY_LOCK"] = prev_lock

    def test_agy_judge_slot_contention_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-judge-slot-") as tmp:
            root = Path(tmp)
            lock_path = root / "busy-agy.lock"
            prev_lock = os.environ.get("PAF_AGY_LOCK")
            os.environ["PAF_AGY_LOCK"] = str(lock_path)
            fake_agy = _write_executable(
                root / "fake_agy_unused",
                f"#!{sys.executable}\nimport sys; sys.exit(0)\n",
            )
            case = {
                "id": "c_slot",
                "repo": "r1",
                "title": "Slot contention",
                "prompt": "Check",
                "assertions": [{"name": "a", "type": "regex_match", "pattern": "ok"}],
            }
            j_cfg = runner.resolve_judge_config(
                runner_backend="claude",
                judge_binary=str(fake_agy),
            )
            try:
                with open(lock_path, "a+") as holder:
                    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        passed, fails, _, err = runner.run_semantic_judge(
                            case=case,
                            candidate_text="ok",
                            judge_cfg=j_cfg,
                            timeout_sec=30,
                            retry_delay_sec=0.0,
                            slot_wait_sec=0.0,
                        )
                    finally:
                        fcntl.flock(holder, fcntl.LOCK_UN)
            finally:
                if prev_lock is None:
                    os.environ.pop("PAF_AGY_LOCK", None)
                else:
                    os.environ["PAF_AGY_LOCK"] = prev_lock
            self.assertFalse(passed)
            self.assertIn("agy queue", err)
            self.assertTrue(any("agy queue" in f for f in fails))

    def test_ablation_check_with_judge_surfaces_leaks_and_short_circuits_hard_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ab-abl-judge-") as tmp:
            root = Path(tmp)
            _, s1, s2 = _make_git_repo(root / "repos", "repo1")
            prev_lock = os.environ.get("PAF_AGY_LOCK")
            os.environ["PAF_AGY_LOCK"] = str(root / "agy-abl.lock")
            judge_calls = root / "judge_calls.jsonl"
            fake_claude_runner = _write_executable(
                root / "fake_claude_abl",
                f"""#!{sys.executable}
import json, os, pathlib, sys
files = sorted(p.name for p in pathlib.Path(os.getcwd()).iterdir())
prompt = sys.argv[-1]
is_ablation = "README.md" not in files
if "CASE_SECRET" in prompt:
    ans = "GENERIC_NO_ENTITY" if is_ablation else "REPO_SECRET_99 detailed explanation"
else:
    ans = "PUBLIC_FACT_11 generic explanation"
turns = 1 if is_ablation else 2
print(json.dumps({{
    "is_error": False,
    "num_turns": turns,
    "total_cost_usd": 0.01,
    "duration_ms": 150,
    "result": ans,
    "usage": {{"input_tokens": 50, "output_tokens": 10}},
}}))
""",
            )
            fake_agy_judge = _write_executable(
                root / "fake_agy_abl_judge",
                f"""#!{sys.executable}
import json, pathlib, sys
prompt = [a for a in sys.argv[1:] if a.startswith("-p=")][0]
with pathlib.Path({str(judge_calls)!r}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"has_secret": "c_abl_secret" in prompt, "has_leak": "c_abl_leak" in prompt}}) + "\\n")
print(json.dumps({{
    "status": "SUCCESS",
    "response": json.dumps({{"verdict": "pass", "failed_criteria": [], "reason": "ok"}}),
}}))
""",
            )
            suite = {
                "prompt_prefix": "Read.",
                "repos": {"repo1": {"repo_path": "repo1", "before_ref": s1, "after_ref": s2, "suite_group": "batch2"}},
                "cases": [
                    {
                        "id": "c_abl_secret",
                        "repo": "repo1",
                        "suite_group": "batch2",
                        "kind": "llm",
                        "title": "Secret entity case",
                        "prompt": "CASE_SECRET question",
                        "assertions": [
                            {"name": "ent", "type": "regex_match", "hard_entity": True, "pattern": "REPO_SECRET_99"},
                        ],
                        "negative_example": "GENERIC_NO_ENTITY",
                        "positive_example": "REPO_SECRET_99",
                    },
                    {
                        "id": "c_abl_leak",
                        "repo": "repo1",
                        "suite_group": "batch2",
                        "kind": "llm",
                        "title": "Leaky prior case",
                        "prompt": "CASE_LEAK question",
                        "assertions": [
                            {"name": "pub", "type": "regex_match", "hard_entity": True, "pattern": "PUBLIC_FACT_11"},
                        ],
                        "negative_example": "wrong",
                        "positive_example": "PUBLIC_FACT_11",
                    },
                ],
            }
            sf = root / "suite.json"
            sf.write_text(json.dumps(suite), encoding="utf-8")
            out_dir = root / "out_abl_judge"
            try:
                rc = runner.main([
                    "--suite", str(sf),
                    "--backend", "claude",
                    "--binary", str(fake_claude_runner),
                    "--judge",
                    "--judge-binary", str(fake_agy_judge),
                    "--ablation-check",
                    "--repos-root", str(root / "repos"),
                    "--worktree-root", str(root / "wt"),
                    "--output-dir", str(out_dir),
                    "--retry-delay", "0",
                ])
            finally:
                if prev_lock is None:
                    os.environ.pop("PAF_AGY_LOCK", None)
                else:
                    os.environ["PAF_AGY_LOCK"] = prev_lock
            self.assertEqual(rc, 0)
            payload = json.loads((out_dir / "ab-benchmark-results.json").read_text(encoding="utf-8"))
            abl = payload["summary"]["ablation"]
            self.assertEqual(abl["cases"], 2)
            self.assertEqual(abl["rejected"], 1)
            self.assertEqual(abl["passed"], 1)
            self.assertEqual(abl["leaked_case_ids"], ["c_abl_leak"])
            secret_abl = [r for r in payload["runs"] if r["case_id"] == "c_abl_secret" and r["arm"] == "ablation"][0]
            self.assertEqual(secret_abl["judge_verdict"], "skipped_hard_fail")
            # Judge was called for before+after of both cases plus ablation of c_abl_leak (5 total, skipping c_abl_secret ablation).
            recorded = [json.loads(line) for line in judge_calls.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(recorded), 5)
            self.assertEqual(sum(1 for r in recorded if r["has_secret"]), 2)
            self.assertEqual(sum(1 for r in recorded if r["has_leak"]), 3)


if __name__ == "__main__":
    unittest.main()
