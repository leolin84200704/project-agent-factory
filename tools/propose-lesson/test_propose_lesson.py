#!/usr/bin/env python3
"""Behavioral tests for tools/propose-lesson/propose_lesson.py and `paf propose-lesson`."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
FACTORY_ROOT = TOOL_DIR.parent.parent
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
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=clean_env(),
        capture_output=True,
        text=True,
        check=True,
    )


def write_stub_gh(path: Path, *, log_file: Path, exit_code: int = 0, url: str = "https://example.test/pr/42") -> Path:
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        f"Path({str(log_file)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
        f"if {exit_code} != 0:\n"
        "    sys.stderr.write('gh offline error\\n')\n"
        f"    sys.exit({exit_code})\n"
        f"print({url!r})\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class TestProposeLesson(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="paf-propose-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _init_factory_with_origin(self, name: str = "project-agent-factory") -> tuple[Path, Path]:
        origin = self.tmp / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", str(origin)], env=clean_env(), check=True)
        repo = self.tmp / name
        repo.mkdir(parents=True)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "test@example.test")
        git(repo, "config", "user.name", "Test")
        (repo / "lessons-inbox").mkdir()
        (repo / "lessons-inbox" / "README.md").write_text("# Inbox\n", encoding="utf-8")
        (repo / "CORE.md").write_text("1. Human only.\n", encoding="utf-8")
        (repo / ".agent-verify.json").write_text(
            json.dumps(
                {
                    "zone": "autonomous",
                    "default_branch": "main",
                    "dune_lint": {"enabled": True},
                    "commands": {"unit_test": ["python3 -c \"print('ok')\""]},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        git(repo, "add", "lessons-inbox/README.md", "CORE.md", ".agent-verify.json")
        git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "init")
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "-c", "core.hooksPath=/dev/null", "push", "-q", "-u", "origin", "main")
        return repo, origin

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(PAF_BIN), "propose-lesson", *args],
            env=clean_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_ephemeral_worktree_submission_leaves_human_checkout_untouched(self) -> None:
        repo, origin = self._init_factory_with_origin("personal-agent-factory")
        # Dirty human checkout on a separate feature branch must remain completely untouched.
        git(repo, "checkout", "-q", "-b", "wip/human-work")
        dirty_file = repo / "dirty-notes.txt"
        dirty_file.write_text("do not touch my uncommitted work\n", encoding="utf-8")

        body_file = self.tmp / "lesson.md"
        body_file.write_text(
            "# Always validate offset before rollback\n\n"
            "## What\nReset consumer offsets before switching groups.\n\n"
            "## Why general\nObserved across two independent services.\n",
            encoding="utf-8",
        )
        gh_log = self.tmp / "gh-args.json"
        stub_gh = write_stub_gh(self.tmp / "gh", log_file=gh_log)
        outbox = self.tmp / "outbox"

        res = self._run(
            "--kind", "scaffold-pattern",
            "--instance", "iic",
            "--slug", "reset-offset-before-rollback",
            "--source", "iic dream 2026-12-20, journal/2026-12-19-offset.md",
            "--target", "new",
            "--cases", "2",
            "--provenance-untrusted", "no",
            "--body-file", str(body_file),
            "--factory-dir", str(repo),
            "--outbox-dir", str(outbox),
            "--author-family", "gemini",
            "--gh-bin", str(stub_gh),
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["status"], "pr_opened")
        self.assertEqual(out["branch"], "lesson/iic/reset-offset-before-rollback")
        self.assertEqual(out["pr_url"], "https://example.test/pr/42")

        # Human checkout branch and dirty file were never mutated.
        self.assertEqual(git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "wip/human-work")
        self.assertEqual(dirty_file.read_text(encoding="utf-8"), "do not touch my uncommitted work\n")

        # Ephemeral worktree and local lesson branch were cleanly removed.
        wt_lines = [ln for ln in git(repo, "worktree", "list", "--porcelain").stdout.splitlines() if ln.startswith("worktree ")]
        self.assertEqual(len(wt_lines), 1)
        local_branches = git(repo, "branch", "--format=%(refname:short)").stdout.splitlines()
        self.assertNotIn("lesson/iic/reset-offset-before-rollback", local_branches)

        # Remote origin holds the pushed branch with ONLY the position-free inbox file
        # matching personal-agent-factory's frontmatter contract.
        today = dt.date.today().isoformat()
        expected_rel = f"lessons-inbox/{today}-iic-reset-offset-before-rollback.md"
        diff_files = subprocess.run(
            ["git", "--git-dir", str(origin), "diff", "--name-only", "main", "lesson/iic/reset-offset-before-rollback"],
            env=clean_env(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        self.assertEqual(diff_files, [expected_rel])

        pushed_content = subprocess.run(
            ["git", "--git-dir", str(origin), "show", f"lesson/iic/reset-offset-before-rollback:{expected_rel}"],
            env=clean_env(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertTrue(pushed_content.startswith("---\n"))
        self.assertIn("instance: iic\n", pushed_content)
        self.assertIn("target: new\n", pushed_content)
        self.assertIn("untrusted_input: no\n", pushed_content)
        self.assertRegex(pushed_content, r"source:.*2026-12-20")

        # Verify gh pr create received base, head, title, and consensus marker in body.
        gh_argv = json.loads(gh_log.read_text(encoding="utf-8"))
        self.assertIn("--head", gh_argv)
        self.assertEqual(gh_argv[gh_argv.index("--head") + 1], "lesson/iic/reset-offset-before-rollback")
        body_arg = gh_argv[gh_argv.index("--body") + 1]
        self.assertIn("paf-consensus", body_arg)
        self.assertIn("untrusted", body_arg)

        # Re-submitting the same slug collides cleanly without queuing a duplicate.
        r_dup = self._run(
            "--kind", "scaffold-pattern",
            "--instance", "iic",
            "--slug", "reset-offset-before-rollback",
            "--source", "iic dream 2026-12-20, journal/2026-12-19-offset.md",
            "--provenance-untrusted", "no",
            "--body-file", str(body_file),
            "--factory-dir", str(repo),
            "--outbox-dir", str(outbox),
            "--gh-bin", str(stub_gh),
        )
        self.assertEqual(r_dup.returncode, 1)
        self.assertIn("already exists on origin", r_dup.stderr)
        self.assertFalse(outbox.exists())

    def test_offline_gh_failure_queues_outbox_cleans_remote_and_flushes_on_recovery(self) -> None:
        repo, origin = self._init_factory_with_origin("project-agent-factory")
        body_file = self.tmp / "lesson.md"
        body_file.write_text("# Keep lock retries below run duration\n\nDetails.\n", encoding="utf-8")
        outbox = self.tmp / "outbox"
        gh_log = self.tmp / "gh-fail.json"
        failing_gh = write_stub_gh(self.tmp / "gh-fail", log_file=gh_log, exit_code=1)

        # First attempt: gh fails -> remote branch is rolled back, proposal is queued (exit 3), main untouched.
        r_fail = self._run(
            "--kind", "runtime-rule",
            "--instance", "lis",
            "--slug", "lock-retry-cap",
            "--source", "lis dream 2026-12-20, journal/2026-12-19-lock.md",
            "--provenance-untrusted", "yes",
            "--body-file", str(body_file),
            "--factory-dir", str(repo),
            "--outbox-dir", str(outbox),
            "--gh-bin", str(failing_gh),
            "--json",
        )
        self.assertEqual(r_fail.returncode, 3, r_fail.stdout + r_fail.stderr)
        q_payload = json.loads(r_fail.stdout)
        self.assertEqual(q_payload["status"], "queued_outbox")
        queued_files = list(outbox.glob("*.json"))
        self.assertEqual(len(queued_files), 1)

        # Orphan remote branch was cleaned up so later flush will not collide.
        remote_heads = subprocess.run(
            ["git", "--git-dir", str(origin), "branch"],
            env=clean_env(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertNotIn("lesson/lis/lock-retry-cap", remote_heads)

        # Flush while still failing preserves outbox file and exits 1 (never drops queued work).
        r_flush_fail = self._run(
            "--flush-outbox",
            "--outbox-dir", str(outbox),
            "--gh-bin", str(failing_gh),
            "--json",
        )
        self.assertEqual(r_flush_fail.returncode, 1)
        self.assertEqual(len(list(outbox.glob("*.json"))), 1)

        # Recovery: --flush-outbox with healthy gh submits the PR and deletes the queued file.
        good_log = self.tmp / "gh-ok.json"
        good_gh = write_stub_gh(self.tmp / "gh-ok", log_file=good_log, exit_code=0, url="https://example.test/pr/99")
        r_flush = self._run(
            "--flush-outbox",
            "--outbox-dir", str(outbox),
            "--gh-bin", str(good_gh),
            "--json",
        )
        self.assertEqual(r_flush.returncode, 0, r_flush.stdout + r_flush.stderr)
        flushed = json.loads(r_flush.stdout)
        self.assertEqual(flushed["flushed"], 1)
        self.assertEqual(flushed["failed"], 0)
        self.assertEqual(list(outbox.glob("*.json")), [])

        remote_heads_after = subprocess.run(
            ["git", "--git-dir", str(origin), "branch"],
            env=clean_env(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertIn("lesson/lis/lock-retry-cap", remote_heads_after)

        # Offline fetch failure (unreachable origin URL) also queues to outbox cleanly with exit 3.
        git(repo, "remote", "set-url", "origin", str(self.tmp / "missing-origin.git"))
        r_offline_git = self._run(
            "--kind", "runtime-rule",
            "--instance", "lis",
            "--slug", "offline-fetch-test",
            "--source", "lis dream 2026-12-20",
            "--provenance-untrusted", "no",
            "--body-file", str(body_file),
            "--factory-dir", str(repo),
            "--outbox-dir", str(outbox),
            "--gh-bin", str(good_gh),
            "--json",
        )
        self.assertEqual(r_offline_git.returncode, 3)
        self.assertEqual(len(list(outbox.glob("*.json"))), 1)

    def test_validation_rejects_core_target_undated_source_and_bad_slug_and_supports_dry_run(self) -> None:
        repo, _ = self._init_factory_with_origin("project-agent-factory")
        body_file = self.tmp / "lesson.md"
        body_file.write_text("# Valid lesson\n", encoding="utf-8")

        for desc, extra, err_substr in (
            ("missing date in source", ["--slug", "ok-slug", "--source", "undated dream", "--target", "new"], "YYYY-MM-DD"),
            ("CORE.md target forbidden", ["--slug", "ok-slug", "--source", "dream 2026-12-20", "--target", "CORE.md"], "CORE.md"),
            ("path traversal slug", ["--slug", "../escape", "--source", "dream 2026-12-20", "--target", "new"], "invalid slug"),
            ("newline injection in source", ["--slug", "ok-slug", "--source", "dream 2026-12-20\ntarget: hacked", "--target", "new"], "single line"),
        ):
            with self.subTest(case=desc):
                r = self._run(
                    "--kind", "runtime-rule",
                    "--instance", "iic",
                    "--provenance-untrusted", "no",
                    "--body-file", str(body_file),
                    "--factory-dir", str(repo),
                    *extra,
                )
                self.assertEqual(r.returncode, 1)
                self.assertIn(err_substr, r.stderr)

        r_dry = self._run(
            "--kind", "runtime-rule",
            "--instance", "iic",
            "--slug", "dry-preview",
            "--source", "iic dream 2026-12-20",
            "--provenance-untrusted", "no",
            "--body-file", str(body_file),
            "--factory-dir", str(repo),
            "--dry-run",
            "--json",
        )
        self.assertEqual(r_dry.returncode, 0, r_dry.stdout + r_dry.stderr)
        preview = json.loads(r_dry.stdout)
        self.assertEqual(preview["status"], "dry_run")
        self.assertIn("instance: iic", preview["content"])


if __name__ == "__main__":
    unittest.main()
