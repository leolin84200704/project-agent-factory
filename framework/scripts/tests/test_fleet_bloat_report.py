#!/usr/bin/env python3
"""Behavioral tests for fleet-bloat-report.py.

The first case is the one that matters most: a `mind-state` directory placed in the
survey root must never appear in the output, because its contents are off limits to
every other agent and that includes a size survey.

Git exports GIT_DIR and friends to hook subprocesses, so `git init` inside a temporary
directory can rewrite the parent repository's config. Every subprocess here runs with
those variables stripped.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import date, timedelta
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "fleet-bloat-report.py"

# Kept in step with the script's own constant; a fixture has to exceed it to be flagged.
CLONE_DIRTY_ALERT = 25

GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_COMMON_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)

failures: list[str] = []


def clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    # A real token in the environment must never leak into a test push.
    env.pop("TELEGRAM_BOT_TOKEN", None)
    env.pop("TELEGRAM_USER_ID", None)
    return env


def make_repo(root: Path, name: str, contract: dict | None = None, load: int = 0) -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    (repo / "CLAUDE.md").write_text("x" * load if load else "x", encoding="utf-8")
    if contract is not None:
        (repo / ".agent-verify.json").write_text(json.dumps(contract), encoding="utf-8")
    env = clean_env()
    subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init"],
        cwd=repo,
        env=env,
        check=True,
    )
    return repo


def make_repo_with_origin(root: Path, name: str, load: int = 10) -> Path:
    """A repo with a real `origin`, so --merged=origin/<branch> resolves."""
    origin = root / f"{name}.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], env=clean_env(), check=True)
    repo = make_repo(root, name, load=load)
    env = clean_env()
    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=repo, env=env, check=True)
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "push", "-q", "-u", "origin", branch], cwd=repo, env=env, check=True)
    return repo


def add_merged_branches(repo: Path, count: int) -> None:
    env = clean_env()
    for i in range(count):
        subprocess.run(["git", "branch", f"merged-{i}"], cwd=repo, env=env, check=True)


def run(root: Path, *extra: str) -> tuple[int, str]:
    """Invoke the report against a fixture root.

    Fixtures build one or two repositories, which is below the production floor that stops a
    nearly-empty survey from reporting a clean fleet, so the floor is lowered here and
    asserted on its own below. The heartbeat is redirected so a test run never overwrites the
    real one, and the fetch is skipped because fixture remotes are local bare repos whose
    reachability is not what any of these cases are about.
    """
    heartbeat = root / "heartbeat.json"
    proc = subprocess.run(
        [
            sys.executable, str(SCRIPT), "--root", str(root),
            "--min-repos", "1", "--heartbeat", str(heartbeat), "--no-fetch",
            *extra,
        ],
        capture_output=True,
        text=True,
        env=clean_env(),
    )
    return proc.returncode, proc.stdout + proc.stderr


class FakeTelegram:
    """A local stand-in for the Telegram API, so the push path is exercised for real."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        captured = self.requests

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - name fixed by BaseHTTPRequestHandler
                length = int(self.headers.get("Content-Length") or 0)
                captured.append((self.path, self.rfile.read(length).decode()))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *_args) -> None:
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok    {name}")
    else:
        failures.append(f"{name}: {detail}")
        print(f"  FAIL  {name} — {detail}")


def main() -> int:
    print("test_fleet_bloat_report:")

    # --- the hard boundary -------------------------------------------------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "mind-state", load=90_000)
        make_repo(root, "ordinary-agent", load=10)
        code, out = run(root)
        check("survey succeeds", code == 0, f"exit {code}")
        check(
            "mind-state is never surveyed as a row",
            "`mind-state`" not in out.split("## Flagged")[0].replace(
                "`mind-state` is excluded by its hard boundary.", ""
            ),
            "mind-state appeared in the table",
        )
        _, as_json = run(root, "--json")
        rows = json.loads(as_json)
        check(
            "mind-state is absent from json output",
            all(r["repo"] != "mind-state" for r in rows),
            "mind-state present in json",
        )
        check("the other repo is surveyed", any(r["repo"] == "ordinary-agent" for r in rows))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # A linked worktree carries `.git` as a file, so surveying it would double-report one
    # repository and, worse, read an excluded repository under a different directory name.
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        excluded = make_repo(root, "mind-state", load=90_000)
        env = clean_env()
        subprocess.run(
            ["git", "worktree", "add", "-q", "--detach", str(root / "innocuous-name")],
            cwd=excluded,
            env=env,
            check=True,
        )
        ordinary = make_repo(root, "ordinary", load=10)
        subprocess.run(
            ["git", "worktree", "add", "-q", "--detach", str(root / "ordinary-copy")],
            cwd=ordinary,
            env=env,
            check=True,
        )
        _, as_json = run(root, "--json")
        names = {r["repo"] for r in json.loads(as_json)}
        check(
            "a linked worktree of an excluded repo is not surveyed under another name",
            "innocuous-name" not in names,
            f"surveyed {sorted(names)}",
        )
        check(
            "a linked worktree is not surveyed as a second repository",
            "ordinary-copy" not in names and "ordinary" in names,
            f"surveyed {sorted(names)}",
        )
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(root / "innocuous-name")],
            cwd=excluded,
            env=env,
            check=True,
        )
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(root / "ordinary-copy")],
            cwd=ordinary,
            env=env,
            check=True,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- ceiling flags ------------------------------------------------------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(
            root,
            "over",
            contract={"bootstrap": {"ceiling_bytes": 100, "files": ["CLAUDE.md"]}},
            load=500,
        )
        make_repo(
            root,
            "near",
            contract={"bootstrap": {"ceiling_bytes": 1000, "files": ["CLAUDE.md"]}},
            load=950,
        )
        make_repo(
            root,
            "roomy",
            contract={"bootstrap": {"ceiling_bytes": 10_000, "files": ["CLAUDE.md"]}},
            load=100,
        )
        make_repo(root, "undeclared-big", load=30_000)
        make_repo(root, "undeclared-small", load=100)
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check("over-ceiling is flagged", any("over its" in f for f in rows["over"]["flags"]))
        check("near-ceiling is flagged", any("within 10%" in f for f in rows["near"]["flags"]))
        check("a repo with headroom is not flagged", rows["roomy"]["flags"] == [])
        check(
            "a large undeclared load is flagged",
            any("no ceiling declared" in f for f in rows["undeclared-big"]["flags"]),
        )
        check(
            "a small undeclared load is not flagged",
            rows["undeclared-small"]["flags"] == [],
            f"flags: {rows['undeclared-small']['flags']}",
        )
        check("declared repos report their ceiling", rows["over"]["ceiling_bytes"] == 100)
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- a half-written contract is not a declaration -----------------------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "no-ceiling", contract={"bootstrap": {"files": ["CLAUDE.md"]}}, load=30_000)
        make_repo(
            root,
            "bool-ceiling",
            contract={"bootstrap": {"ceiling_bytes": True, "files": ["CLAUDE.md"]}},
            load=30_000,
        )
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a bootstrap object without a ceiling counts as undeclared",
            not rows["no-ceiling"]["declared"]
            and any("no ceiling declared" in f for f in rows["no-ceiling"]["flags"]),
            f"declared={rows['no-ceiling']['declared']} flags={rows['no-ceiling']['flags']}",
        )
        check(
            "a boolean ceiling counts as undeclared",
            not rows["bool-ceiling"]["declared"],
            f"declared={rows['bool-ceiling']['declared']}",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- git hygiene --------------------------------------------------------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        clean = make_repo_with_origin(root, "clean-branches")
        stale = make_repo_with_origin(root, "stale-branches")
        add_merged_branches(stale, 5)
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "merged branches are counted",
            rows["stale-branches"]["merged_branches"] == 5,
            f"got {rows['stale-branches']['merged_branches']}",
        )
        check(
            "merged branches are flagged",
            any("never pruned" in f for f in rows["stale-branches"]["flags"]),
        )
        check(
            "a repo with only its default branch reports zero",
            rows["clean-branches"]["merged_branches"] == 0,
            f"got {rows['clean-branches']['merged_branches']}",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # A branch checked out in a linked worktree prints with a `+ ` prefix, and a detached
    # HEAD prints `* (HEAD detached at <sha>)`. Parsing `git branch` output counts both as
    # stale branches that do not exist.
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        repo = make_repo_with_origin(root, "worktree-repo")
        env = clean_env()
        subprocess.run(["git", "branch", "side"], cwd=repo, env=env, check=True)
        subprocess.run(
            ["git", "worktree", "add", "-q", str(root / "side-wt"), "side"],
            cwd=repo,
            env=env,
            check=True,
        )
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a linked worktree is counted",
            rows["worktree-repo"]["worktrees"] == 1,
            f"got {rows['worktree-repo']['worktrees']}",
        )
        check(
            "a worktree-checked-out branch is not miscounted as stale",
            rows["worktree-repo"]["merged_branches"] == 1,
            f"got {rows['worktree-repo']['merged_branches']}, expected only `side`",
        )
        check(
            "the worktree is flagged",
            any("worktree" in f for f in rows["worktree-repo"]["flags"]),
        )
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(root / "side-wt")],
            cwd=repo,
            env=env,
            check=True,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # paf keeps the two consensus sessions of an open PR in worktrees under
    # ~/.local/state/paf/sessions/. Counting those would flag every repo with a review in
    # flight, which is normal operation rather than leftover cruft.
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    managed = Path(tempfile.mkdtemp(prefix="paf-sessions-")) / ".local/state/paf/sessions/pr-1"
    try:
        repo = make_repo_with_origin(root, "in-review")
        env = clean_env()
        managed.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "worktree", "add", "-q", "--detach", str(managed)],
            cwd=repo,
            env=env,
            check=True,
        )
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a paf consensus session worktree is not counted as cruft",
            rows["in-review"]["worktrees"] == 0,
            f"got {rows['in-review']['worktrees']}",
        )
        check(
            "a repo with only managed worktrees is not flagged for them",
            not any("worktree" in f for f in rows["in-review"]["flags"]),
            f"flags: {rows['in-review']['flags']}",
        )
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(managed)], cwd=repo, env=env, check=True
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(managed.parents[3], ignore_errors=True)

    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        repo = make_repo_with_origin(root, "detached-repo")
        env = clean_env()
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, env=env, capture_output=True, text=True
        ).stdout.strip()
        subprocess.run(["git", "checkout", "-q", "--detach", sha], cwd=repo, env=env, check=True)
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a detached HEAD is not miscounted as a stale branch",
            rows["detached-repo"]["merged_branches"] == 0,
            f"got {rows['detached-repo']['merged_branches']}",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- notify never pushes a clean week ----------------------------------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "quiet", load=100)
        code, out = run(root, "--notify")
        check(
            "notify sends nothing when nothing is flagged",
            code == 0 and "nothing flagged, no message sent" in out,
            out.strip()[-120:],
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- the flagged notify path, end to end -------------------------------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    fake = FakeTelegram()
    try:
        make_repo(root, "loud", load=30_000)
        # Exactly the shapes a real .env uses: an export prefix and quoted values. Leaving
        # the quotes attached puts a quote character inside the bot token in the URL.
        env_file = root / "creds.env"
        env_file.write_text(
            '# comment\nexport TELEGRAM_BOT_TOKEN="tok123"\nTELEGRAM_USER_ID=\'4242\'\n',
            encoding="utf-8",
        )
        code, out = run(
            root, "--notify", "--env-file", str(env_file), "--api-base", fake.base
        )
        check("a flagged report pushes", code == 0 and "notify: pushed" in out, out.strip()[-200:])
        check(
            "the bot token is unquoted in the request path",
            bool(fake.requests) and fake.requests[0][0] == "/bottok123/sendMessage",
            f"captured {fake.requests[:1]}",
        )
        check(
            "the chat id is unquoted in the body",
            bool(fake.requests) and "chat_id=4242" in fake.requests[0][1],
            f"captured body {fake.requests[0][1][:80] if fake.requests else 'none'}",
        )
        check(
            "the message names the flagged repo",
            bool(fake.requests) and "loud" in fake.requests[0][1],
        )
    finally:
        fake.stop()
        shutil.rmtree(root, ignore_errors=True)

    # The production path passes no --env-file, so the default must be derived from --root.
    # A hardcoded ~/personal_project default would silently find nothing on a ~/src layout.
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    fake = FakeTelegram()
    try:
        make_repo(root, "loud", load=30_000)
        creds = root / "general-personal-agent"
        creds.mkdir()
        (creds / ".env").write_text(
            "TELEGRAM_BOT_TOKEN=derived\nTELEGRAM_USER_ID=7\n", encoding="utf-8"
        )
        code, out = run(root, "--notify", "--api-base", fake.base)
        check(
            "the default env-file is derived from --root",
            code == 0 and "notify: pushed" in out and fake.requests
            and fake.requests[0][0] == "/botderived/sendMessage",
            f"exit {code}; captured {fake.requests[:1]}; {out.strip()[-120:]}",
        )
    finally:
        fake.stop()
        shutil.rmtree(root, ignore_errors=True)

    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "loud", load=30_000)
        code, out = run(root, "--notify", "--env-file", str(root / "absent.env"))
        check(
            "a flagged report with no credentials skips instead of failing",
            code == 0 and "skipped (no credentials)" in out,
            out.strip()[-200:],
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "loud", load=30_000)
        env_file = root / "creds.env"
        env_file.write_text("TELEGRAM_BOT_TOKEN=tok\nTELEGRAM_USER_ID=1\n", encoding="utf-8")
        # Port 1 refuses connections, standing in for a Sunday with no network.
        code, out = run(
            root,
            "--notify",
            "--env-file",
            str(env_file),
            "--api-base",
            "http://127.0.0.1:1",
        )
        check(
            "a failed push reports and still exits 0",
            code == 0 and "push failed" in out,
            out.strip()[-200:],
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- a root with no repositories is an error, not an empty pass --------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        code, out = run(root)
        check(
            "an empty root fails instead of reporting nothing",
            code == 1 and "no git repositories found" in out,
            out.strip()[-120:],
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- a nearly-empty survey fails rather than reporting a clean fleet ---------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "only-one", load=10)
        heartbeat = root / "hb.json"
        proc = subprocess.run(
            [
                sys.executable, str(SCRIPT), "--root", str(root),
                "--heartbeat", str(heartbeat), "--no-fetch",
            ],
            capture_output=True, text=True, env=clean_env(),
        )
        out = proc.stdout + proc.stderr
        check(
            "surveying fewer repos than the floor fails",
            proc.returncode == 1 and "expected at least" in out,
            out.strip()[-160:],
        )
        check(
            "the vacuous run still leaves a heartbeat",
            heartbeat.is_file() and json.loads(heartbeat.read_text())["vacuous"] is True,
            "heartbeat missing or not marked vacuous",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- dream recency, and the difference between unknown and clean -------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        fresh = make_repo(root, "fresh-dreamer", load=10)
        (fresh / "scripts").mkdir()
        (fresh / "scripts" / "run-dream.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        (fresh / "logs").mkdir()
        recent = (date.today() - timedelta(days=1)).isoformat()
        (fresh / "logs" / f"dream-{recent}.md").write_text("x", encoding="utf-8")

        stale = make_repo(root, "stale-dreamer", load=10)
        (stale / "scripts").mkdir()
        (stale / "scripts" / "run-dream.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        (stale / "logs").mkdir()
        old = (date.today() - timedelta(days=20)).isoformat()
        (stale / "logs" / f"dream-{old}.md").write_text("x", encoding="utf-8")

        silent = make_repo(root, "silent-dreamer", load=10)
        (silent / "scripts").mkdir()
        (silent / "scripts" / "run-dream.sh").write_text("#!/bin/bash\n", encoding="utf-8")

        plain = make_repo(root, "no-dreamer", load=10)

        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a recent dream is not flagged",
            not any("dream" in f for f in rows["fresh-dreamer"]["flags"]),
            str(rows["fresh-dreamer"]["flags"]),
        )
        check(
            "a dream 20 days old is flagged",
            any("last dream log is 20 days old" in f for f in rows["stale-dreamer"]["flags"]),
            str(rows["stale-dreamer"]["flags"]),
        )
        check(
            "a dream pipeline with no visible log reports unknown, not clean",
            any("no dream log is visible" in f for f in rows["silent-dreamer"]["flags"])
            and rows["silent-dreamer"]["dream"]["visibility"] == "unknown",
            str(rows["silent-dreamer"]["flags"]),
        )
        check(
            "a repo without a dream pipeline is not asked about dreams",
            rows["no-dreamer"]["dream"]["runs_dream"] is False
            and not any("dream" in f for f in rows["no-dreamer"]["flags"]),
            str(rows["no-dreamer"]["flags"]),
        )
        check(
            "a log found only on disk is marked local-only",
            rows["fresh-dreamer"]["dream"]["visibility"] == "local-only",
            rows["fresh-dreamer"]["dream"]["visibility"],
        )

        declared = make_repo(root, "declared-cadence", load=10)
        (declared / "scripts").mkdir()
        (declared / "scripts" / "run-dream.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        (declared / ".agent-factory").mkdir()
        (declared / ".agent-factory" / "instance.json").write_text(
            json.dumps({"dream": {"cadence_hours": 72}}), encoding="utf-8"
        )
        (declared / "logs").mkdir()
        five_days = (date.today() - timedelta(days=5)).isoformat()
        (declared / "logs" / f"dream-{five_days}.md").write_text("x", encoding="utf-8")
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a declared 72h cadence widens its own limit",
            rows["declared-cadence"]["dream"]["cadence"] == 72
            and not any("dream" in f for f in rows["declared-cadence"]["flags"]),
            str(rows["declared-cadence"]["flags"]),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- clone divergence, the thing that corrupts every other measurement -------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "filler-a", load=10)
        make_repo(root, "filler-b", load=10)
        dirty = make_repo(root, "dirty-clone", load=10)
        for i in range(CLONE_DIRTY_ALERT + 2):
            (dirty / f"untracked-{i}.md").write_text("x", encoding="utf-8")
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "many uncommitted changes are flagged",
            any("uncommitted changes" in f for f in rows["dirty-clone"]["flags"]),
            str(rows["dirty-clone"]["flags"]),
        )
        check(
            "a clean checkout is not flagged for divergence",
            not any("uncommitted" in f or "behind" in f for f in rows["filler-a"]["flags"]),
            str(rows["filler-a"]["flags"]),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- the lesson backlog is only asked of a factory repository ----------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        factory = make_repo(root, "a-factory", load=10)
        (factory / ".agent-factory").mkdir()
        (factory / ".agent-factory" / "manifest.json").write_text(
            json.dumps({"factory": "a-factory", "role": "canonical-pattern-factory"}),
            encoding="utf-8",
        )
        instance = make_repo(root, "an-instance", load=10)
        (instance / ".agent-factory").mkdir()
        (instance / ".agent-factory" / "manifest.json").write_text(
            json.dumps({"agentName": "an-instance"}), encoding="utf-8"
        )
        make_repo(root, "filler", load=10)
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "an instance repo is not asked for a lesson backlog",
            rows["an-instance"]["lessons"] is None,
            str(rows["an-instance"]["lessons"]),
        )
        check(
            "a factory repo is asked, and an unreachable answer is not silent",
            rows["a-factory"]["lessons"] is not None
            and (
                rows["a-factory"]["lessons"]["reachable"] is False
                or rows["a-factory"]["lessons"]["count"] is not None
            ),
            str(rows["a-factory"]["lessons"]),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- the heartbeat a session reads to notice this job stopped ----------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "one", load=10)
        make_repo(root, "two", load=10)
        heartbeat = root / "heartbeat.json"
        run(root)
        state = json.loads(heartbeat.read_text(encoding="utf-8"))
        check(
            "the heartbeat records when and how much was surveyed",
            state["repos_checked"] == 2 and "ran_at" in state and state["vacuous"] is False,
            str(state),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    if failures:
        print(f"\nFAILED {len(failures)} case(s):")
        for line in failures:
            print(f"  {line}")
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
