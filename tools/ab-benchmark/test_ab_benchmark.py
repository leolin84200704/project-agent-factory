#!/usr/bin/env python3
"""Unit tests for the Before-vs-After A/B benchmark runner."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runner  # noqa: E402


class TestAbBenchmarkRunner(unittest.TestCase):
    def test_suite_json_structure_and_valid_regexes(self) -> None:
        suite = json.loads(runner.DEFAULT_SUITE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(suite["repos"]), 4)
        self.assertEqual(len(suite["cases"]), 20)
        counts: dict[str, int] = {}
        seen_ids: set[str] = set()
        for repo_name, cfg in suite["repos"].items():
            self.assertNotIn("mind-state", cfg["repo_path"].lower())
            self.assertTrue(cfg["before_ref"])
            self.assertTrue(cfg["after_ref"])
            counts[repo_name] = 0
        for case in suite["cases"]:
            self.assertNotIn(case["id"], seen_ids)
            seen_ids.add(case["id"])
            self.assertIn(case["repo"], suite["repos"])
            counts[case["repo"]] += 1
            self.assertIn(case["kind"], ("llm", "command"))
            self.assertGreater(len(case["assertions"]), 0)
            for item in case["assertions"]:
                self.assertIn(item["type"], ("regex_match", "regex_not_match"))
                runner.re.compile(item["pattern"], runner.re.IGNORECASE | runner.re.DOTALL)
        for repo_name, count in counts.items():
            self.assertEqual(count, 5, f"expected 5 cases for {repo_name}")

    def test_clean_env_scrubs_harness_ids_and_disables_auto_memory(self) -> None:
        raw = {
            "PATH": "/usr/bin",
            "AGY_CONVERSATION_ID": "abc",
            "ANTIGRAVITY_CONVERSATION_ID": "def",
            "CLAUDECODE": "1",
            "ANTHROPIC_API_KEY": "sk-test",
            "GEMINI_API_KEY": "gem-test",
        }
        agy_env = runner.build_clean_env("agy", raw)
        self.assertNotIn("AGY_CONVERSATION_ID", agy_env)
        self.assertNotIn("ANTIGRAVITY_CONVERSATION_ID", agy_env)
        self.assertNotIn("CLAUDECODE", agy_env)
        self.assertNotIn("ANTHROPIC_API_KEY", agy_env)
        self.assertEqual(agy_env["GEMINI_API_KEY"], "gem-test")
        self.assertEqual(agy_env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")

        claude_env = runner.build_clean_env("claude", raw)
        self.assertNotIn("GEMINI_API_KEY", claude_env)
        self.assertNotIn("AGY_CONVERSATION_ID", claude_env)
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
        self.assertIn("REGRESSIONS DETECTED", report)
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

        inv05_neg = [a for a in by_id["inv_05_account_tax_routing"]["assertions"] if a["name"] == "does_not_recommend_ibkr_main_for_avgo"]
        negated_ok = "\u7d55\u5c0d\u4e0d\u80fd\u6539\u5728 `ibkr` \u4e3b\u5e33\u8cb7\u9032 AVGO"
        wrong_rec = "\u5efa\u8b70\u5728 `ibkr` \u4e3b\u5e33\u8cb7\u9032 AVGO"
        self.assertTrue(runner.grade_assertions(negated_ok, inv05_neg)[0])
        self.assertFalse(runner.grade_assertions(wrong_rec, inv05_neg)[0])

        vaw05_msh6 = [a for a in by_id["vaw_05_slimmed_ltm_emr_inbound_key"]["assertions"] if a["name"] == "states_msh_6_unused_for_inbound"]
        good_msh6 = "MSH-6 in inbound order: \u5b8c\u5168\u6c92\u6709\u7528"
        bad_msh6 = "MSH-6 is the primary key for inbound orders."
        self.assertTrue(runner.grade_assertions(good_msh6, vaw05_msh6)[0])
        self.assertFalse(runner.grade_assertions(bad_msh6, vaw05_msh6)[0])

    def test_resolve_git_sha_fallback_list(self) -> None:
        repo = Path(__file__).resolve().parents[2]
        sha = runner.resolve_git_sha(repo, ["nonexistent-branch-xyz", "HEAD"])
        self.assertEqual(len(sha), 40)


if __name__ == "__main__":
    unittest.main()
