#!/usr/bin/env python3
"""Behavioral tests for journal_hygiene.py, rule_hygiene journal integration, validate-journal-write.sh, and paf verify."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKS_DIR = Path(__file__).resolve().parent.parent
FACTORY_ROOT = CHECKS_DIR.parent.parent
JOURNAL_CHECK = CHECKS_DIR / "journal_hygiene.py"
RULE_HYGIENE = CHECKS_DIR / "rule_hygiene.py"
JOURNAL_HOOK = FACTORY_ROOT / "framework" / "hooks" / "validate-journal-write.sh"
PAF_BIN = FACTORY_ROOT / "bin" / "paf"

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


def make_valid_journal(
    *,
    date_str: str = "2026-12-21",
    slug: str = "alpha-sync",
    topics: str = "[sync, memory]",
    related_tasks: str = "[VP-100]",
    distilled: str = "false",
    extra_fm: str = "",
    facts: str = "- Verified endpoint behavior.",
    decisions: str = "- Keep `sync_mode` enabled.",
    nxt: str = "- Monitor metrics tomorrow.",
    refs: str = "- PR #101",
    extra_body: str = "",
) -> str:
    fm_lines = [
        "---",
        f"date: {date_str}",
        f"slug: {slug}",
        f"topics: {topics}",
        f"related_tasks: {related_tasks}",
        f"distilled: {distilled}",
    ]
    if extra_fm:
        fm_lines.append(extra_fm.strip())
    fm_lines.append("---")
    return (
        "\n".join(fm_lines)
        + "\n\n"
        + f"## Facts\n{facts}\n\n"
        + f"## Decisions\n{decisions}\n\n"
        + f"## Next\n{nxt}\n\n"
        + f"## Refs\n{refs}\n"
        + extra_body
    )


class TestJournalHygiene(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="journal-hygiene-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _init_repo(self, contract: dict | None = None) -> Path:
        repo = self.tmp / "repo"
        if repo.exists():
            shutil.rmtree(repo)
        (repo / "journal").mkdir(parents=True)
        if contract is not None:
            (repo / ".agent-verify.json").write_text(json.dumps(contract, indent=2), encoding="utf-8")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, env=clean_env(), check=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, env=clean_env(), check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, env=clean_env(), check=True)
        return repo

    def _run_check(self, repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(JOURNAL_CHECK), "--repo", str(repo), *extra],
            capture_output=True,
            text=True,
            env=clean_env(),
            check=False,
        )

    def test_frontmatter_schema_and_bitemporal_validation(self) -> None:
        repo = self._init_repo()
        good = repo / "journal" / "2026-12-21-alpha-sync.md"
        good.write_text(
            make_valid_journal(
                extra_fm="valid_from: 2026-12-21\nvalid_until: 2027-01-31\nsuperseded_by: 2026-12-22-beta.md"
            ),
            encoding="utf-8",
        )
        r_ok = self._run_check(repo, "--json")
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        data = json.loads(r_ok.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["checked_files"], ["journal/2026-12-21-alpha-sync.md"])

        # Mismatched date, non-bool distilled, missing related_tasks, inverted bi-temporal dates.
        bad = repo / "journal" / "2026-12-21-bad-entry.md"
        bad.write_text(
            "---\n"
            "date: 2026-12-20\n"
            "slug: bad-entry\n"
            "topics: []\n"
            "distilled: yes\n"
            "valid_from: 2026-12-25\n"
            "valid_until: 2026-12-10\n"
            "superseded_by: \"\"\n"
            "---\n\n## Facts\n- only facts\n",
            encoding="utf-8",
        )
        r_bad = self._run_check(repo, "--files", "journal/2026-12-21-bad-entry.md", "--json")
        self.assertEqual(r_bad.returncode, 1)
        rules = {f["rule"] for f in json.loads(r_bad.stdout)["findings"]}
        self.assertTrue(
            {
                "frontmatter_date",
                "frontmatter_topics",
                "frontmatter_related_tasks",
                "frontmatter_distilled",
                "bitemporal_order",
                "bitemporal_superseded_by",
                "required_sections",
            }.issubset(rules),
            rules,
        )

    def test_max_bytes_and_fenced_code_block_limits(self) -> None:
        repo = self._init_repo()
        ok_fence = "\n```text\n" + "\n".join(f"line {i}" for i in range(10)) + "\n```\n"
        p = repo / "journal" / "2026-12-21-fence-check.md"
        p.write_text(make_valid_journal(slug="fence-check", extra_body=ok_fence), encoding="utf-8")
        self.assertEqual(self._run_check(repo).returncode, 0)

        long_fence = "\n```log\n" + "\n".join(f"raw line {i}" for i in range(11)) + "\n```\n"
        p.write_text(make_valid_journal(slug="fence-check", extra_body=long_fence), encoding="utf-8")
        r_fence = self._run_check(repo, "--json")
        self.assertEqual(r_fence.returncode, 1)
        self.assertIn("code_block_limit", {f["rule"] for f in json.loads(r_fence.stdout)["findings"]})

        # Heading hidden inside a fenced block must not satisfy required_sections.
        p.write_text(
            "---\ndate: 2026-12-21\nslug: fence-check\ntopics: [a]\nrelated_tasks: []\ndistilled: false\n---\n\n"
            "## Facts\n- ok\n## Decisions\n- ok\n## Next\n- ok\n```md\n## Refs\n```\n",
            encoding="utf-8",
        )
        r_hidden = self._run_check(repo, "--json")
        self.assertEqual(r_hidden.returncode, 1)
        self.assertIn("required_sections", {f["rule"] for f in json.loads(r_hidden.stdout)["findings"]})

        # Oversized journal exceeds 4000 bytes.
        p.write_text(make_valid_journal(slug="fence-check", facts="- " + ("x" * 4100)), encoding="utf-8")
        r_big = self._run_check(repo, "--json")
        self.assertEqual(r_big.returncode, 1)
        self.assertIn("max_bytes", {f["rule"] for f in json.loads(r_big.stdout)["findings"]})

    def test_overlap_admission_control_tasks_slug_prefix_and_trigram_similarity(self) -> None:
        repo = self._init_repo()
        base = repo / "journal" / "2026-12-21-billing-queue-fix.md"
        base.write_text(
            make_valid_journal(
                date_str="2026-12-21",
                slug="billing-queue-fix",
                related_tasks="[VP-777]",
                facts="- Billing worker dropped webhook retries when Redis timed out.",
                decisions="- Add exponential backoff to `billing_retry_worker`.",
                nxt="- Deploy canary in staging.",
                refs="- PR #210",
            ),
            encoding="utf-8",
        )

        # 1. Same-day overlapping related_tasks triggers rejection.
        dup_task = repo / "journal" / "2026-12-21-unrelated-notes.md"
        dup_task.write_text(
            make_valid_journal(
                date_str="2026-12-21",
                slug="unrelated-notes",
                related_tasks="[vp-777]",
                facts="- Investigated database connection pooling latency.",
                decisions="- Raise pool max idle timeout.",
                nxt="- Observe metrics.",
                refs="- PR #211",
            ),
            encoding="utf-8",
        )
        r_task = self._run_check(repo, "--files", "journal/2026-12-21-unrelated-notes.md", "--json")
        self.assertEqual(r_task.returncode, 1)
        msg_task = json.loads(r_task.stdout)["findings"][0]["message"]
        self.assertIn("UPDATE the existing journal instead of creating an overlapping file", msg_task)
        dup_task.unlink()

        # 2. Same-day identical 2-token slug prefix triggers rejection.
        dup_slug = repo / "journal" / "2026-12-21-billing-queue-followup.md"
        dup_slug.write_text(
            make_valid_journal(
                date_str="2026-12-21",
                slug="billing-queue-followup",
                related_tasks="[VP-888]",
                facts="- Checked dashboard alarms after rollout.",
                decisions="- Keep alert threshold at 2%.",
                nxt="- Close ticket tomorrow.",
                refs="- PR #212",
            ),
            encoding="utf-8",
        )
        r_slug = self._run_check(repo, "--files", "journal/2026-12-21-billing-queue-followup.md", "--json")
        self.assertEqual(r_slug.returncode, 1)
        self.assertIn("slug prefix", json.loads(r_slug.stdout)["findings"][0]["message"])
        dup_slug.unlink()

        # 3. High trigram Jaccard similarity within dedup_window_days (2 days apart) triggers rejection.
        near_dup = repo / "journal" / "2026-12-23-redis-timeout-note.md"
        near_dup.write_text(
            make_valid_journal(
                date_str="2026-12-23",
                slug="redis-timeout-note",
                related_tasks="[VP-999]",
                facts="- Billing worker dropped webhook retries when Redis timed out in prod.",
                decisions="- Add exponential backoff to `billing_retry_worker`.",
                nxt="- Deploy canary in staging.",
                refs="- PR #210",
            ),
            encoding="utf-8",
        )
        r_sim = self._run_check(repo, "--files", "journal/2026-12-23-redis-timeout-note.md", "--json")
        self.assertEqual(r_sim.returncode, 1)
        self.assertIn("trigram Jaccard similarity", json.loads(r_sim.stdout)["findings"][0]["message"])
        near_dup.unlink()

        # 4. Similar text outside dedup_window_days (5 days apart) is allowed.
        outside_win = repo / "journal" / "2026-12-26-redis-timeout-note.md"
        outside_win.write_text(
            make_valid_journal(
                date_str="2026-12-26",
                slug="redis-timeout-note",
                related_tasks="[VP-999]",
                facts="- Billing worker dropped webhook retries when Redis timed out in prod.",
                decisions="- Add exponential backoff to `billing_retry_worker`.",
                nxt="- Deploy canary in staging.",
                refs="- PR #210",
            ),
            encoding="utf-8",
        )
        r_out = self._run_check(repo, "--files", "journal/2026-12-26-redis-timeout-note.md", "--json")
        self.assertEqual(r_out.returncode, 0, r_out.stdout)

        # 5. Genuinely distinct journal INSIDE dedup_window_days (same day, different task/slug/text) is allowed.
        distinct_inside = repo / "journal" / "2026-12-21-auth-oauth-rotation.md"
        distinct_inside.write_text(
            make_valid_journal(
                date_str="2026-12-21",
                slug="auth-oauth-rotation",
                topics="[auth, security]",
                related_tasks="[SEC-301]",
                facts="- Rotated OAuth signing certificates across EU ingress nodes.",
                decisions="- Enforce JWKS cache refresh every 15 minutes.",
                nxt="- Verify token expiry dashboards.",
                refs="- PR #402",
            ),
            encoding="utf-8",
        )
        r_dist = self._run_check(repo, "--files", "journal/2026-12-21-auth-oauth-rotation.md", "--json")
        self.assertEqual(r_dist.returncode, 0, r_dist.stdout)

    def test_enforce_since_and_rule_hygiene_and_paf_verify_integration(self) -> None:
        contract = {
            "zone": "autonomous",
            "dune_lint": {"enabled": False},
            "rule_hygiene": {
                "max_total_md_bytes": 50000,
                "journal": {
                    "enforce_since": "2026-12-20",
                    "max_bytes": 4000,
                },
            },
            "commands": {
                "unit_test": ["python3 -c \"print('ok')\""],
            },
        }
        repo = self._init_repo(contract)
        # Historical legacy journal before enforce_since has no structured sections and must not break CI.
        (repo / "journal" / "2026-11-01-legacy-log.md").write_text("# Old freeform notes\n", encoding="utf-8")
        (repo / "journal" / "2026-12-21-clean-entry.md").write_text(
            make_valid_journal(date_str="2026-12-21", slug="clean-entry"),
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "-A"], cwd=repo, env=clean_env(), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, env=clean_env(), check=True)

        r_rh = subprocess.run(
            [sys.executable, str(RULE_HYGIENE), "--repo", str(repo)],
            capture_output=True,
            text=True,
            env=clean_env(),
            check=False,
        )
        self.assertEqual(r_rh.returncode, 0, r_rh.stdout + r_rh.stderr)

        # `paf verify` automatically executes built-in rule_hygiene stage and passes when clean.
        art = repo / ".git" / "verify-clean.json"
        r_ver = subprocess.run(
            [sys.executable, str(PAF_BIN), "verify", "--repo", str(repo), "--artifact", str(art)],
            capture_output=True,
            text=True,
            env=clean_env(),
            check=False,
        )
        self.assertEqual(r_ver.returncode, 0, r_ver.stdout + r_ver.stderr)
        stages = [s["stage"] for s in json.loads(art.read_text(encoding="utf-8"))["steps"]]
        self.assertIn("rule_hygiene", stages)

        # Adding a bad post-enforce_since journal fails both rule_hygiene.py and `paf verify`.
        (repo / "journal" / "2026-12-22-broken.md").write_text("# missing frontmatter\n", encoding="utf-8")
        r_rh_fail = subprocess.run(
            [sys.executable, str(RULE_HYGIENE), "--repo", str(repo)],
            capture_output=True,
            text=True,
            env=clean_env(),
            check=False,
        )
        self.assertEqual(r_rh_fail.returncode, 1)
        self.assertIn("journal:frontmatter", r_rh_fail.stdout)

        r_ver_fail = subprocess.run(
            [sys.executable, str(PAF_BIN), "verify", "--repo", str(repo)],
            capture_output=True,
            text=True,
            env=clean_env(),
            check=False,
        )
        self.assertEqual(r_ver_fail.returncode, 2, r_ver_fail.stdout + r_ver_fail.stderr)
        self.assertIn("[FAIL] rule_hygiene", r_ver_fail.stdout + r_ver_fail.stderr)

    def test_pretooluse_hook_blocks_invalid_and_allows_valid_journal_writes(self) -> None:
        contract = {
            "zone": "autonomous",
            "rule_hygiene": {"journal": {"enforce_since": "2026-12-20"}},
        }
        repo = self._init_repo(contract)
        legacy = repo / "journal" / "2026-10-01-old.md"
        legacy.write_text("---\ndate: 2026-10-01\nslug: old\ndistilled: false\n---\n\n# Old\n", encoding="utf-8")

        def run_hook(payload: dict) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["bash", str(JOURNAL_HOOK)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                env=clean_env(),
                check=False,
            )

        # Invalid new Write -> blocked (exit 2).
        r_blk = run_hook(
            {
                "tool_name": "Write",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(repo / "journal" / "2026-12-21-bad-write.md"),
                    "content": "# Missing frontmatter and sections\n",
                },
            }
        )
        self.assertEqual(r_blk.returncode, 2, r_blk.stdout + r_blk.stderr)
        self.assertIn("BLOCKED (journal_hygiene)", r_blk.stderr)

        # Valid new Write -> allowed (exit 0).
        r_ok = run_hook(
            {
                "tool_name": "Write",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(repo / "journal" / "2026-12-21-good-write.md"),
                    "content": make_valid_journal(date_str="2026-12-21", slug="good-write"),
                },
            }
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

        # Editing a pre-enforce_since legacy journal (e.g. Dream flipping distilled: true) -> allowed.
        r_leg = run_hook(
            {
                "tool_name": "Edit",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(legacy),
                    "old_string": "distilled: false",
                    "new_string": "distilled: true",
                },
            }
        )
        self.assertEqual(r_leg.returncode, 0, r_leg.stdout + r_leg.stderr)

        # _index.md and archive/journal/*.md are bypassed cleanly.
        for skip_path in (
            repo / "journal" / "_index.md",
            repo / "archive" / "journal" / "2026-12-21-archived.md",
            repo / "README.md",
        ):
            r_skip = run_hook(
                {
                    "tool_name": "Write",
                    "cwd": str(repo),
                    "tool_input": {"file_path": str(skip_path), "content": "anything\n"},
                }
            )
            self.assertEqual(r_skip.returncode, 0, str(skip_path))

    def test_hook_allows_legacy_edits_without_journal_config_but_blocks_new_bad_journals(self) -> None:
        # Repo with NO .agent-verify.json (and therefore no rule_hygiene.journal block).
        repo = self._init_repo(contract=None)
        legacy = repo / "journal" / "2025-10-01-legacy-freeform.md"
        legacy.write_text(
            "---\ndate: 2025-10-01\nslug: legacy-freeform\ndistilled: false\n---\n\n# Old freeform notes\n",
            encoding="utf-8",
        )
        existing_good = repo / "journal" / "2026-12-21-existing-topic.md"
        existing_good.write_text(
            make_valid_journal(date_str="2026-12-21", slug="existing-topic", related_tasks="[VP-505]"),
            encoding="utf-8",
        )

        def run_hook(payload: dict) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["bash", str(JOURNAL_HOOK)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                env=clean_env(),
                check=False,
            )

        # Dream flipping distilled: true via Edit on existing legacy journal -> allowed (exit 0).
        r_edit = run_hook(
            {
                "tool_name": "Edit",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(legacy),
                    "old_string": "distilled: false",
                    "new_string": "distilled: true",
                },
            }
        )
        self.assertEqual(r_edit.returncode, 0, r_edit.stdout + r_edit.stderr)

        # Overwriting an existing legacy journal via Write -> allowed (exit 0) unless bi-temporal dates invert.
        r_write_existing = run_hook(
            {
                "tool_name": "Write",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(legacy),
                    "content": "---\ndate: 2025-10-01\nslug: legacy-freeform\ndistilled: true\n---\n\n# Updated\n",
                },
            }
        )
        self.assertEqual(r_write_existing.returncode, 0, r_write_existing.stdout + r_write_existing.stderr)

        r_bad_bt = run_hook(
            {
                "tool_name": "Write",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(legacy),
                    "content": (
                        "---\ndate: 2025-10-01\nslug: legacy-freeform\ndistilled: true\n"
                        "valid_from: 2026-12-20\nvalid_until: 2026-12-01\n---\n\n# Inverted\n"
                    ),
                },
            }
        )
        self.assertEqual(r_bad_bt.returncode, 2, r_bad_bt.stdout + r_bad_bt.stderr)
        self.assertIn("bitemporal_order", r_bad_bt.stderr)

        # Creating a brand-new malformed or overlapping journal in an unconfigured repo -> BLOCKED (exit 2).
        r_new_bad = run_hook(
            {
                "tool_name": "Write",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(repo / "journal" / "2026-12-21-brand-new-bad.md"),
                    "content": "# Missing frontmatter and structured sections\n",
                },
            }
        )
        self.assertEqual(r_new_bad.returncode, 2, r_new_bad.stdout + r_new_bad.stderr)
        self.assertIn("BLOCKED (journal_hygiene)", r_new_bad.stderr)

        r_new_dup = run_hook(
            {
                "tool_name": "Write",
                "cwd": str(repo),
                "tool_input": {
                    "file_path": str(repo / "journal" / "2026-12-21-another-slug.md"),
                    "content": make_valid_journal(date_str="2026-12-21", slug="another-slug", related_tasks="[VP-505]"),
                },
            }
        )
        self.assertEqual(r_new_dup.returncode, 2, r_new_dup.stdout + r_new_dup.stderr)
        self.assertIn("UPDATE the existing journal", r_new_dup.stderr)

    def test_existing_journal_edit_skips_overlap_and_null_or_disabled_journal_config_is_consistent(self) -> None:
        # 1. Updating an already-existing journal in a configured repo must not self-block on overlap.
        cfg_enabled = {
            "zone": "autonomous",
            "rule_hygiene": {"journal": {"enforce_since": "2026-12-20"}},
        }
        repo = self._init_repo(cfg_enabled)
        j1 = repo / "journal" / "2026-12-21-alpha-one.md"
        j2 = repo / "journal" / "2026-12-21-beta-two.md"
        j1.write_text(make_valid_journal(date_str="2026-12-21", slug="alpha-one", related_tasks="[VP-808]"), encoding="utf-8")
        j2.write_text(make_valid_journal(date_str="2026-12-21", slug="beta-two", related_tasks="[VP-808]"), encoding="utf-8")
        r_upd = subprocess.run(
            ["bash", str(JOURNAL_HOOK)],
            input=json.dumps(
                {
                    "tool_name": "Edit",
                    "cwd": str(repo),
                    "tool_input": {
                        "file_path": str(j1),
                        "old_string": "distilled: false",
                        "new_string": "distilled: true",
                    },
                }
            ),
            capture_output=True,
            text=True,
            env=clean_env(),
            check=False,
        )
        self.assertEqual(r_upd.returncode, 0, r_upd.stdout + r_upd.stderr)

        # 2. Both `"journal": null` and `"journal": {"enabled": false}` are consistently disabled/unconfigured.
        for j_cfg, expect_jh_exit in ((None, 0), ({"enabled": False}, 0)):
            contract = {
                "zone": "autonomous",
                "rule_hygiene": {"max_total_md_bytes": 50000, "journal": j_cfg},
            }
            r_repo = self._init_repo(contract)
            bad = r_repo / "journal" / "2026-12-21-broken.md"
            bad.write_text("# freeform without frontmatter\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=r_repo, env=clean_env(), check=True)
            r_rh = subprocess.run(
                [sys.executable, str(RULE_HYGIENE), "--repo", str(r_repo)],
                capture_output=True,
                text=True,
                env=clean_env(),
                check=False,
            )
            self.assertEqual(r_rh.returncode, 0, f"rule_hygiene failed for journal={j_cfg!r}: {r_rh.stdout}")
            if j_cfg is None:
                # Hook treats journal: null as unconfigured (allows existing legacy edit without config error).
                r_hk = subprocess.run(
                    ["bash", str(JOURNAL_HOOK)],
                    input=json.dumps(
                        {
                            "tool_name": "Edit",
                            "cwd": str(r_repo),
                            "tool_input": {
                                "file_path": str(bad),
                                "old_string": "freeform",
                                "new_string": "updated",
                            },
                        }
                    ),
                    capture_output=True,
                    text=True,
                    env=clean_env(),
                    check=False,
                )
                self.assertEqual(r_hk.returncode, expect_jh_exit, r_hk.stdout + r_hk.stderr)
            else:
                r_jh = self._run_check(r_repo, "--json")
                self.assertEqual(r_jh.returncode, expect_jh_exit, r_jh.stdout + r_jh.stderr)


if __name__ == "__main__":
    unittest.main()
