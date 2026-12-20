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

# Kept in step with the script's own constants; a fixture has to exceed one to be flagged.
CLONE_DIRTY_ALERT = 25
LESSON_PR_COUNT_ALERT = 10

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


def run(
    root: Path,
    *extra: str,
    fetch: bool = False,
    path_prefix: Path | None = None,
    path_only: Path | None = None,
) -> tuple[int, str]:
    """Invoke the report against a fixture root.

    Fixtures build one or two repositories, which is below the production floor that stops a
    nearly-empty survey from reporting a clean fleet, so the floor is lowered here and
    asserted on its own below. The heartbeat is redirected so a test run never overwrites the
    real one.

    `fetch=True` exercises the remote-read paths for real against the local bare repos
    `make_repo_with_origin` creates, with no network involved. Those paths carry the whole
    point of the report — reading `origin/<branch>` rather than the working tree — so leaving
    them unexercised would let the exact bug this was written to fix pass every case.
    `path_prefix` prepends a directory to PATH, which is how a stub `gh` gets exercised
    through the real subprocess boundary. `path_only` *replaces* PATH, which is the only way
    to test a binary being absent: prepending cannot hide the host's own `gh`.
    """
    heartbeat = root / "heartbeat.json"
    env = clean_env()
    if path_prefix is not None:
        env["PATH"] = f"{path_prefix}:{env.get('PATH', '')}"
    if path_only is not None:
        env["PATH"] = str(path_only)
    proc = subprocess.run(
        [
            sys.executable, str(SCRIPT), "--root", str(root),
            "--min-repos", "1", "--heartbeat", str(heartbeat),
            *([] if fetch else ["--no-fetch"]),
            *extra,
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    return proc.returncode, proc.stdout + proc.stderr


def commit_file(repo: Path, rel: str, body: str = "x") -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    env = clean_env()
    subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", rel],
        cwd=repo, env=env, check=True,
    )


def current_branch(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo, env=clean_env(), capture_output=True, text=True, check=True,
    ).stdout.strip()


def push(repo: Path) -> None:
    subprocess.run(
        ["git", "push", "-q", "origin", current_branch(repo)],
        cwd=repo, env=clean_env(), check=True,
    )


def rewind(repo: Path, commits: int) -> None:
    """Move the checkout back, leaving the remote ahead — a stale clone, exactly.

    `git reset --hard` moves the branch and nothing else, so the caller must also run
    `forget_remote_ref` to make the clone's *knowledge* of the remote stale.
    """
    subprocess.run(
        ["git", "reset", "--hard", "-q", f"HEAD~{commits}"],
        cwd=repo, env=clean_env(), check=True,
    )


def forget_remote_ref(repo: Path) -> None:
    """Point this clone's `origin/<branch>` back at the checked-out commit.

    `git push` advances the pusher's own `refs/remotes/origin/<branch>`, so a fixture that
    pushes and then rewinds leaves the clone already knowing the newest commit. Every
    assertion about "reading the remote" would then pass with the fetch deleted outright.
    Rewinding the tracking ref too means the fresh answer can only have come from a fetch.
    """
    subprocess.run(
        ["git", "update-ref", f"refs/remotes/origin/{current_branch(repo)}", "HEAD"],
        cwd=repo, env=clean_env(), check=True,
    )


def isolated_bin(directory: Path) -> Path:
    """A PATH holding `git` and nothing else — in particular, no `gh`.

    The survey still needs `git` to recognise a repository at all, so the assertions that
    follow a missing-`gh` run double as the check that this symlink worked: a `git` that
    could not run would leave no rows to assert against.
    """
    directory.mkdir(parents=True, exist_ok=True)
    real_git = shutil.which("git")
    if real_git:
        (directory / "git").symlink_to(real_git)
    return directory


def write_stub_gh(directory: Path, payload: str, exit_code: int = 0) -> Path:
    """A `gh` on PATH that answers with fixed JSON, so the real subprocess call is tested."""
    directory.mkdir(parents=True, exist_ok=True)
    stub = directory / "gh"
    stub.write_text(
        "#!/bin/bash\n"
        f"cat <<'STUBEOF'\n{payload}\nSTUBEOF\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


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

        def dreamer(name: str, days_old: int, instance: dict | None = None) -> Path:
            """A repo with a dream pipeline, one log of a given age, and maybe a cadence."""
            repo = make_repo(root, name, load=10)
            (repo / "scripts").mkdir()
            (repo / "scripts" / "run-dream.sh").write_text("#!/bin/bash\n", encoding="utf-8")
            (repo / "logs").mkdir()
            stamp = (date.today() - timedelta(days=days_old)).isoformat()
            (repo / "logs" / f"dream-{stamp}.md").write_text("x", encoding="utf-8")
            if instance is not None:
                (repo / ".agent-factory").mkdir()
                (repo / ".agent-factory" / "instance.json").write_text(
                    json.dumps(instance), encoding="utf-8"
                )
            return repo

        # The 72h floor, pinned on both sides. Without it a 24h cadence fires at
        # 2 * 24 + 12 = 60h, so a 3-day-old log — one skipped night and a late restart —
        # would alert. 4 days is past the floor and must still alert.
        dreamer("floor-dreamer", 3)
        dreamer("past-floor-dreamer", 4)
        # A declaration that is not a positive integer is not a declaration: it must fall
        # back to the default rather than widen the limit to something unfalsifiable.
        dreamer("zero-cadence", 4, instance={"dream": {"cadence_hours": 0}})
        dreamer("bool-cadence", 4, instance={"dream": {"cadence_hours": True}})
        dreamer("broken-instance", 4)
        (root / "broken-instance" / ".agent-factory").mkdir()
        (root / "broken-instance" / ".agent-factory" / "instance.json").write_text(
            "{not json", encoding="utf-8"
        )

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
        check(
            "the 72h floor keeps a 3-day-old log under the limit, not the 60h arithmetic",
            not any("dream" in f for f in rows["floor-dreamer"]["flags"]),
            str(rows["floor-dreamer"]["flags"]),
        )
        check(
            "a 4-day-old log is past the floor and flagged",
            any("last dream log is 4 days old" in f
                for f in rows["past-floor-dreamer"]["flags"]),
            str(rows["past-floor-dreamer"]["flags"]),
        )
        for bad in ("zero-cadence", "bool-cadence", "broken-instance"):
            check(
                f"an unusable cadence declaration falls back to the default ({bad})",
                rows[bad]["dream"]["cadence"] == 24
                and rows[bad]["dream"]["declared_cadence"] is False
                and any("last dream log is 4 days old" in f for f in rows[bad]["flags"]),
                f"{rows[bad]['dream']} flags={rows[bad]['flags']}",
            )

        # A declared 72h cadence lands at max(2 * 72 + 12, 72) = 156h = 6.5 days: wide
        # enough for a 5-day gap, and still an alert at 7 days. A widened limit that never
        # fires is just an exemption.
        dreamer("declared-cadence", 5, instance={"dream": {"cadence_hours": 72}})
        dreamer("declared-but-late", 7, instance={"dream": {"cadence_hours": 72}})
        _, as_json = run(root, "--json")
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a declared 72h cadence widens its own limit",
            rows["declared-cadence"]["dream"]["cadence"] == 72
            and rows["declared-cadence"]["dream"]["declared_cadence"] is True
            and not any("dream" in f for f in rows["declared-cadence"]["flags"]),
            str(rows["declared-cadence"]["flags"]),
        )
        check(
            "a declared cadence still has a limit that fires",
            any("past the 6.5-day limit for its 72h cadence" in f
                for f in rows["declared-but-late"]["flags"]),
            str(rows["declared-but-late"]["flags"]),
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
        _, as_json = run(root, "--json", fetch=True)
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
        check(
            "a run that pushed nothing records notify_ok as null, not false",
            state["notify_ok"] is None,
            str(state.get("notify_ok")),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- an empty root must not leave last week's healthy heartbeat in place -----
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        heartbeat = root / "heartbeat.json"
        heartbeat.write_text(json.dumps({"ran_at": "old", "vacuous": False}), encoding="utf-8")
        code, _ = run(root)
        state = json.loads(heartbeat.read_text(encoding="utf-8"))
        check(
            "an empty root overwrites the stale heartbeat as vacuous",
            code == 1 and state["vacuous"] is True and state["ran_at"] != "old",
            str(state),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # A --root that does not exist at all is the same failure as an empty one: an unmounted
    # volume or a renamed layout. It must not leave last week's healthy heartbeat behind.
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        heartbeat = root / "heartbeat.json"
        heartbeat.write_text(json.dumps({"ran_at": "old", "vacuous": False}), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable, str(SCRIPT), "--root", str(root / "nowhere"),
                "--min-repos", "1", "--heartbeat", str(heartbeat), "--no-fetch",
            ],
            capture_output=True, text=True, env=clean_env(),
        )
        state = json.loads(heartbeat.read_text(encoding="utf-8"))
        check(
            "a nonexistent root fails and marks the heartbeat vacuous",
            proc.returncode == 1
            and "is not a directory" in (proc.stdout + proc.stderr)
            and state["vacuous"] is True
            and state["ran_at"] != "old",
            f"exit {proc.returncode}; {state}",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- THE REMOTE PATH: a stale checkout must not be read as the fleet's state -
    # This is the bug the whole report was rewritten for. The clone's newest dream log is
    # three weeks old and the remote's is from yesterday; reading the working tree flags a
    # healthy agent as dead.
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        repo = make_repo_with_origin(root, "stale-clone", load=10)
        commit_file(repo, "scripts/run-dream.sh", "#!/bin/bash\n")
        old = (date.today() - timedelta(days=21)).isoformat()
        commit_file(repo, f"logs/dream-{old}.md")
        push(repo)
        fresh = (date.today() - timedelta(days=1)).isoformat()
        commit_file(repo, f"logs/dream-{fresh}.md")
        for i in range(60):
            commit_file(repo, f"filler/{i}.md")
        push(repo)
        rewind(repo, 61)
        forget_remote_ref(repo)

        make_repo(root, "filler-x", load=10)

        # The clone now knows nothing newer than its own 21-day-old log: `origin/<branch>`
        # points at the same commit as HEAD, and only the report's own fetch can move it.
        behind_before = subprocess.run(
            ["git", "rev-list", "--count", f"HEAD..origin/{current_branch(repo)}"],
            cwd=repo, env=clean_env(), capture_output=True, text=True, check=True,
        ).stdout.strip()
        check(
            "the fixture starts with a stale origin ref, so only a fetch can refresh it",
            behind_before == "0",
            f"origin/<branch> was already {behind_before} commits ahead before the run",
        )

        _, as_json = run(root, "--json", fetch=True)
        rows = {r["repo"]: r for r in json.loads(as_json)}
        row = rows["stale-clone"]
        check(
            "the remote's newest dream log wins over the stale working tree",
            row["dream"]["days"] == 1 and row["dream"]["visibility"] == "remote",
            f"days={row['dream']['days']} visibility={row['dream']['visibility']}",
        )
        check(
            "a healthy agent behind a stale clone is not flagged as stale",
            not any("last dream log" in f for f in row["flags"]),
            str(row["flags"]),
        )
        check(
            "the behind-count is measured and flagged",
            row["clone"]["behind"] == 61
            and any("61 commits behind" in f for f in row["flags"]),
            f"behind={row['clone']['behind']} flags={row['flags']}",
        )
        check(
            "a reachable remote is recorded as read",
            row["remote_read"] is True,
            str(row["remote_read"]),
        )

        _, no_fetch = run(root, "--json")
        stale_rows = {r["repo"]: r for r in json.loads(no_fetch)}
        check(
            "without a fetch the same repo reports its local log and says so",
            stale_rows["stale-clone"]["dream"]["days"] == 21
            and stale_rows["stale-clone"]["dream"]["visibility"] == "local-only"
            and stale_rows["stale-clone"]["clone"]["behind"] is None,
            str(stale_rows["stale-clone"]["dream"]),
        )
        # The footer has to name the unreachable repositories specifically. A footer that
        # fires for every repository, or for none, says nothing about which columns to
        # distrust — and `filler-x` has no remote at all while `stale-clone` was just read.
        marker = "could not be read from their remote"
        _, markdown = run(root, fetch=True)
        footer = markdown.split(marker)[-1].split("## Flagged")[0] if marker in markdown else ""
        check(
            "the report names only the repositories it could not read",
            marker in markdown and "`filler-x`" in footer and "`stale-clone`" not in footer,
            f"footer: {footer.strip()[:160]!r}",
        )
        check(
            "with no fetch at all, every repository is named as unread",
            marker in run(root)[1],
            "footer missing",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- the pipeline itself, and its cadence, are read from origin too ----------
    # A clone that never pulled a newly added `run-dream.sh` would otherwise be surveyed as
    # a repository that is not expected to dream, and a cadence changed upstream would be
    # measured against the old number. Here neither file exists in the working tree.
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        repo = make_repo_with_origin(root, "remote-pipeline", load=10)
        commit_file(repo, "scripts/run-dream.sh", "#!/bin/bash\n")
        commit_file(
            repo, ".agent-factory/instance.json", json.dumps({"dream": {"cadence_hours": 72}})
        )
        five_days = (date.today() - timedelta(days=5)).isoformat()
        commit_file(repo, f"logs/dream-{five_days}.md")
        push(repo)
        rewind(repo, 3)
        forget_remote_ref(repo)
        check(
            "the fixture's working tree has neither file before the run",
            not (repo / "scripts" / "run-dream.sh").exists()
            and not (repo / ".agent-factory" / "instance.json").exists(),
            "the local checkout still carries the files the remote read is meant to find",
        )

        _, as_json = run(root, "--json", fetch=True)
        row = {r["repo"]: r for r in json.loads(as_json)}["remote-pipeline"]
        check(
            "a run-dream.sh present only on origin is still a dream pipeline",
            row["dream"]["runs_dream"] is True and row["dream"]["days"] == 5,
            str(row["dream"]),
        )
        check(
            "the cadence is read from origin when the working tree has no instance.json",
            row["dream"]["cadence"] == 72
            and row["dream"]["declared_cadence"] is True
            and not any("dream" in f for f in row["flags"]),
            f"{row['dream']} flags={row['flags']}",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- a malformed dream date costs one row, not the whole report --------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        broken = make_repo(root, "broken-date", load=10)
        (broken / "scripts").mkdir()
        (broken / "scripts" / "run-dream.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        (broken / "logs").mkdir()
        (broken / "logs" / "dream-2026-99-99.md").write_text("x", encoding="utf-8")
        make_repo(root, "filler-y", load=10)
        code, out = run(root)
        check(
            "an impossible date does not abort the survey",
            code == 0 and "filler-y" in out,
            out.strip()[-200:],
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- the lesson backlog, through a real subprocess boundary ------------------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        factory = make_repo(root, "backlog-factory", load=10)
        (factory / ".agent-factory").mkdir()
        (factory / ".agent-factory" / "manifest.json").write_text(
            json.dumps({"factory": "backlog-factory"}), encoding="utf-8"
        )
        make_repo(root, "filler-z", load=10)

        old = (date.today() - timedelta(days=40)).isoformat()
        recent = (date.today() - timedelta(days=2)).isoformat()
        # The young PR comes first on purpose: with the oldest at index 0, taking the
        # first-seen age instead of the maximum would pass this just as well.
        payload = json.dumps([
            {"number": 2, "headRefName": "lesson/gpa/b", "createdAt": f"{recent}T00:00:00Z"},
            {"number": 1, "headRefName": "lesson/gpa/a", "createdAt": f"{old}T00:00:00Z"},
            {"number": 3, "headRefName": "feat/not-a-lesson", "createdAt": f"{old}T00:00:00Z"},
        ])
        binstub = root / "bin"
        write_stub_gh(binstub, payload)
        _, as_json = run(root, "--json", fetch=True, path_prefix=binstub)
        rows = {r["repo"]: r for r in json.loads(as_json)}
        backlog = rows["backlog-factory"]["lessons"]
        check(
            "only lesson/ branches are counted",
            backlog["count"] == 2,
            str(backlog),
        )
        check(
            "the oldest age is the maximum, not the first seen",
            backlog["oldest_days"] == 40,
            str(backlog),
        )
        check(
            "an over-age backlog is flagged",
            any("2 lesson pull requests waiting, oldest 40 days" in f
                for f in rows["backlog-factory"]["flags"]),
            str(rows["backlog-factory"]["flags"]),
        )

        write_stub_gh(binstub, json.dumps([
            {"number": 2, "headRefName": "lesson/gpa/b", "createdAt": f"{recent}T00:00:00Z"},
        ]))
        _, as_json = run(root, "--json", fetch=True, path_prefix=binstub)
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a small, young backlog is not flagged",
            rows["backlog-factory"]["lessons"]["count"] == 1
            and not any("lesson pull requests" in f for f in rows["backlog-factory"]["flags"]),
            str(rows["backlog-factory"]),
        )

        # Depth alone, with nothing yet old: eleven PRs two days old is a consumer that has
        # stopped consuming, and the age threshold alone would not see it for three weeks.
        write_stub_gh(binstub, json.dumps([
            {"number": 200 + i, "headRefName": f"lesson/gpa/young-{i}",
             "createdAt": f"{recent}T00:00:00Z"}
            for i in range(LESSON_PR_COUNT_ALERT + 1)
        ]))
        _, as_json = run(root, "--json", fetch=True, path_prefix=binstub)
        rows = {r["repo"]: r for r in json.loads(as_json)}
        backlog = rows["backlog-factory"]["lessons"]
        check(
            "a deep backlog of young PRs is flagged on count alone",
            backlog["count"] == LESSON_PR_COUNT_ALERT + 1
            and backlog["oldest_days"] == 2
            and any(f"{LESSON_PR_COUNT_ALERT + 1} lesson pull requests waiting" in f
                    for f in rows["backlog-factory"]["flags"]),
            str(rows["backlog-factory"]),
        )

        # Count over the threshold with no usable dates at all: the flag still has to read
        # as a backlog rather than as "oldest None days".
        write_stub_gh(binstub, json.dumps([
            {"number": 300 + i, "headRefName": f"lesson/gpa/undated-{i}", "createdAt": ""}
            for i in range(LESSON_PR_COUNT_ALERT + 1)
        ]))
        _, as_json = run(root, "--json", fetch=True, path_prefix=binstub)
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "a dateless backlog is flagged without printing a None age",
            rows["backlog-factory"]["lessons"]["oldest_days"] is None
            and any("oldest age unreadable" in f for f in rows["backlog-factory"]["flags"])
            and not any("None" in f for f in rows["backlog-factory"]["flags"]),
            str(rows["backlog-factory"]["flags"]),
        )

        write_stub_gh(binstub, "not json at all", exit_code=1)
        _, as_json = run(root, "--json", fetch=True, path_prefix=binstub)
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "an unreachable factory is flagged rather than reported as empty",
            rows["backlog-factory"]["lessons"]["reachable"] is False
            and any("could not be read" in f for f in rows["backlog-factory"]["flags"]),
            str(rows["backlog-factory"]),
        )

        # `gh` absent from PATH entirely — the launchd case. PATH is *replaced* here, not
        # prepended: a prefix cannot hide the host's own `gh`, so the FileNotFoundError this
        # is meant to exercise would never be raised on a machine that has `gh` installed.
        only_git = isolated_bin(root / "onlygit")
        check(
            "the isolated PATH really has no gh",
            shutil.which("gh", path=str(only_git)) is None,
            f"found {shutil.which('gh', path=str(only_git))}",
        )
        code, out = run(root, "--json", fetch=True, path_only=only_git)
        # Parsed defensively: if the isolated PATH broke `git` too, the survey finds no
        # repositories and this must read as a failure rather than as a traceback.
        gh_rows = {r["repo"]: r for r in json.loads(out)} if code == 0 else {}
        gh_factory = gh_rows.get("backlog-factory") or {}
        check(
            "a missing gh costs one column, not the survey",
            code == 0
            and (gh_factory.get("lessons") or {}).get("reachable") is False
            and any("could not be read" in f for f in gh_factory.get("flags", [])),
            out.strip()[-300:],
        )

        _, as_json = run(root, "--json", path_prefix=binstub)
        rows = {r["repo"]: r for r in json.loads(as_json)}
        check(
            "--no-fetch suppresses the network read entirely",
            rows["backlog-factory"]["lessons"] is None,
            str(rows["backlog-factory"]["lessons"]),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- notify_ok must record what happened, not whether a token existed --------
    root = Path(tempfile.mkdtemp(prefix="fleet-"))
    try:
        make_repo(root, "flagged-repo", load=90_000)
        make_repo(root, "filler-w", load=10)
        env_file = root / "creds.env"
        env_file.write_text(
            'export TELEGRAM_BOT_TOKEN="tok"\nexport TELEGRAM_USER_ID="42"\n', encoding="utf-8"
        )
        heartbeat = root / "heartbeat.json"
        run(root, "--notify", "--env-file", str(env_file), "--api-base", "http://127.0.0.1:1")
        state = json.loads(heartbeat.read_text(encoding="utf-8"))
        check(
            "a failed push records notify_ok false, not true",
            state["notify_ok"] is False,
            str(state),
        )

        telegram = FakeTelegram()
        try:
            run(root, "--notify", "--env-file", str(env_file), "--api-base", telegram.base)
            state = json.loads(heartbeat.read_text(encoding="utf-8"))
            check(
                "a confirmed push records notify_ok true",
                state["notify_ok"] is True,
                str(state),
            )
        finally:
            telegram.stop()

        no_creds = root / "empty.env"
        no_creds.write_text("", encoding="utf-8")
        run(root, "--notify", "--env-file", str(no_creds), "--api-base", "http://127.0.0.1:1")
        state = json.loads(heartbeat.read_text(encoding="utf-8"))
        check(
            "a skipped push for missing credentials records notify_ok false",
            state["notify_ok"] is False,
            str(state),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- anti-drift & rule-demotion checks (profile, legacy scripts, enforced-by, host drift) ---
    root = Path(tempfile.mkdtemp(prefix="fleet-antidrift-"))
    try:
        # 1. Instance missing profile, carrying copied legacy scripts + hot-lessons enforced-by,
        #    and declaring dream config without run-dream.sh.
        drifted = make_repo_with_origin(root, "drifted-agent", load=10)
        commit_file(
            drifted,
            ".agent-factory/instance.json",
            json.dumps({"instance": "da", "index_style": "code", "dream": {"cadence_hours": 24}}),
        )
        commit_file(drifted, "scripts/dream.md", "# copied legacy prompt\n")
        commit_file(drifted, "scripts/run-dream.sh", "#!/bin/bash\nclaude -p legacy\n")
        commit_file(drifted, "scripts/memory_scoring.py", "# drifted copy\n")
        commit_file(
            drifted,
            "CLAUDE.md",
            "# Agent\n<!-- hot-lessons:begin -->\n"
            "- **Rule A** — enforced-by: `dune_lint.py`\n"
            "<!-- hot-lessons:end -->\n",
        )
        push(drifted)

        # 2. Clean instance with valid profile, thin wrappers (not flagged!), declarative dream config
        #    without scripts/run-dream.sh (still monitored for dream staleness!), and enforced-by outside hot-lessons.
        clean_inst = make_repo_with_origin(root, "clean-agent", load=10)
        commit_file(
            clean_inst,
            ".agent-factory/instance.json",
            json.dumps({
                "instance": "ca",
                "profile": "personal",
                "index_style": "personal",
                "dream": {"cadence_hours": 24},
            }),
        )
        commit_file(
            clean_inst,
            "scripts/memory_scoring.py",
            "# wrapper -> project-agent-factory/framework/scripts/memory_scoring.py\n",
        )
        commit_file(
            clean_inst,
            "CLAUDE.md",
            "# Clean\nOutside note mentioning enforced-by: not in hot-lessons\n",
        )
        commit_file(clean_inst, f"logs/dream-{date.today().isoformat()}.md", "# fresh dream\n")
        push(clean_inst)

        # 2b. Instance with thin `run-dream.sh` wrapper referencing `paf dream` must NOT be flagged as legacy copy.
        thin_inst = make_repo_with_origin(root, "thin-wrapper-agent", load=10)
        commit_file(
            thin_inst,
            ".agent-factory/instance.json",
            json.dumps({"instance": "tw", "profile": "engineering", "index_style": "code"}),
        )
        commit_file(thin_inst, "scripts/run-dream.sh", "#!/bin/bash\nexec python3 bin/paf dream --dir .\n")
        commit_file(thin_inst, f"logs/dream-{date.today().isoformat()}.md", "# fresh dream\n")
        push(thin_inst)

        # 2c. Instance with malformed JSON in `.agent-factory/instance.json` is flagged as missing/invalid profile.
        corrupt_inst = make_repo_with_origin(root, "corrupt-instance", load=10)
        commit_file(corrupt_inst, ".agent-factory/instance.json", "{malformed-json\n")
        push(corrupt_inst)

        # 3. Fixture project-agent-factory testing host harness drift + outbox queue depth + profiles demotion.
        fake_home = root / "fake-home"
        (fake_home / ".claude").mkdir(parents=True)
        fake_outbox = root / "fake-outbox"
        fake_outbox.mkdir(parents=True)
        (fake_outbox / "2026-12-20-da-lesson.json").write_text('{"proposal":{}}\n', encoding="utf-8")
        (fake_outbox / "quarantine").mkdir()
        (fake_outbox / "quarantine" / "bad.json").write_text("{}\n", encoding="utf-8")

        fake_paf = make_repo_with_origin(root, "project-agent-factory", load=10)
        commit_file(fake_paf, ".agent-factory/manifest.json", json.dumps({"factory": "paf"}))
        commit_file(fake_paf, "CORE.md", "# CORE\n1. First rule.\n")
        commit_file(fake_paf, "profiles/engineering.md", "- Guard rule enforced-by: pre-commit\n")
        src_sync = Path(__file__).resolve().parents[2] / "harness" / "sync_harnesses.py"
        src_hook = Path(__file__).resolve().parents[2] / "harness" / "block-core-l0-edits.sh"
        commit_file(fake_paf, "framework/harness/sync_harnesses.py", src_sync.read_text(encoding="utf-8"))
        commit_file(fake_paf, "framework/harness/block-core-l0-edits.sh", src_hook.read_text(encoding="utf-8"))
        push(fake_paf)

        code, as_json = run(
            root,
            "--json",
            "--home", str(fake_home),
            "--outbox-dir", str(fake_outbox),
            fetch=True,
        )
        rows = {r["repo"]: r for r in json.loads(as_json)} if code == 0 else {}
        da = rows.get("drifted-agent") or {}
        ca = rows.get("clean-agent") or {}
        tw = rows.get("thin-wrapper-agent") or {}
        ci = rows.get("corrupt-instance") or {}
        pf = rows.get("project-agent-factory") or {}

        check(
            "missing profile, legacy script copies, and hot-lessons enforced-by are surfaced",
            code == 0
            and da.get("profile_state", {}).get("missing_profile") is True
            and set(da.get("legacy_scripts") or []) == {"dream.md", "memory_scoring.py", "run-dream.sh"}
            and len(da.get("demotion_candidates") or []) == 1
            and any("missing valid 'profile'" in f for f in da.get("anti_drift", []))
            and any("copied legacy script" in f for f in da.get("anti_drift", []))
            and any("demotion candidates" in f for f in da.get("flags", [])),
            str(da),
        )
        # Also verify Markdown rendering surfaces the Anti-drift & rule-demotion audit section.
        code_md, md_out = run(
            root,
            "--home", str(fake_home),
            "--outbox-dir", str(fake_outbox),
            fetch=True,
        )
        check(
            "markdown report renders Anti-drift & rule-demotion audit section",
            code_md == 0
            and "## Anti-drift & rule-demotion audit" in md_out
            and "copied legacy script(s)" in md_out
            and "missing valid 'profile'" in md_out,
            md_out[-500:],
        )
        check(
            "declarative dream config without run-dream.sh is monitored, and thin wrappers stay clean",
            ca.get("profile_state", {}).get("profile") == "personal"
            and ca.get("profile_state", {}).get("missing_profile") is False
            and ca.get("legacy_scripts") == []
            and ca.get("demotion_candidates") == []
            and ca.get("dream", {}).get("runs_dream") is True
            and tw.get("legacy_scripts") == [],
            f"ca={ca} tw={tw}",
        )
        check(
            "malformed instance.json is flagged as missing valid profile without crashing",
            ci.get("profile_state", {}).get("has_instance_cfg") is True
            and ci.get("profile_state", {}).get("profile") is None
            and ci.get("profile_state", {}).get("missing_profile") is True
            and any("missing valid 'profile'" in f for f in ci.get("anti_drift", [])),
            str(ci),
        )
        check(
            "project-agent-factory row reports host harness drift, outbox backlog, and profile demotion",
            pf.get("host_drift", {}).get("harness_in_sync") is False
            and pf.get("host_drift", {}).get("outbox_pending") == 1
            and pf.get("host_drift", {}).get("outbox_quarantined") == 1
            and len(pf.get("demotion_candidates") or []) == 1
            and any("dual-harness bootstrap drifted" in f for f in pf.get("flags", []))
            and any("pending offline lesson" in f for f in pf.get("flags", []))
            and any("quarantined offline lesson" in f for f in pf.get("flags", [])),
            str(pf),
        )

        # Sync fake_home and clear fake_outbox -> host_drift flags clear cleanly!
        subprocess.run(
            [sys.executable, str(fake_paf / "framework" / "harness" / "sync_harnesses.py"),
             "--factory-root", str(fake_paf), "--home", str(fake_home)],
            env=clean_env(),
            check=True,
            capture_output=True,
        )
        (fake_outbox / "2026-12-20-da-lesson.json").unlink()
        (fake_outbox / "quarantine" / "bad.json").unlink()
        code2, as_json2 = run(
            root,
            "--json",
            "--home", str(fake_home),
            "--outbox-dir", str(fake_outbox),
            fetch=True,
        )
        pf2 = ({r["repo"]: r for r in json.loads(as_json2)} if code2 == 0 else {}).get("project-agent-factory") or {}
        check(
            "synced harnesses and empty outbox clear host_drift flags",
            code2 == 0
            and pf2.get("host_drift", {}).get("harness_in_sync") is True
            and pf2.get("host_drift", {}).get("outbox_pending") == 0
            and pf2.get("host_drift", {}).get("outbox_quarantined") == 0
            and not any("dual-harness bootstrap drifted" in f for f in pf2.get("flags", []))
            and not any("offline lesson" in f for f in pf2.get("flags", [])),
            str(pf2),
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # --- a hanging sync_harnesses.py check degrades only the factory row, never the whole report ---
    root = Path(tempfile.mkdtemp(prefix="fleet-timeout-"))
    try:
        make_repo(root, "healthy-peer", load=10)
        slow_paf = make_repo(root, "project-agent-factory", load=10)
        (slow_paf / "CORE.md").write_text("# CORE\n", encoding="utf-8")
        (slow_paf / "framework" / "harness").mkdir(parents=True)
        (slow_paf / "framework" / "harness" / "sync_harnesses.py").write_text(
            "import time\ntime.sleep(5)\n", encoding="utf-8"
        )
        fake_home = root / "home"
        fake_home.mkdir()
        fake_outbox = root / "outbox"
        fake_outbox.mkdir()
        code_to, out_to = run(
            root,
            "--json",
            "--home", str(fake_home),
            "--outbox-dir", str(fake_outbox),
            "--host-drift-timeout", "0.2",
        )
        to_rows = {r["repo"]: r for r in json.loads(out_to)} if code_to == 0 else {}
        to_pf = to_rows.get("project-agent-factory") or {}
        check(
            "a timed-out sync_harnesses check flags only project-agent-factory and does not crash",
            code_to == 0
            and "healthy-peer" in to_rows
            and to_pf.get("host_drift", {}).get("harness_in_sync") is False
            and bool(to_pf.get("host_drift", {}).get("harness_error"))
            and any("dual-harness sync check failed" in f for f in to_pf.get("flags", [])),
            f"code={code_to} out={out_to[:300]}",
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
