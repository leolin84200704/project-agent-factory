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

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "fleet-bloat-report.py"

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


def run(root: Path, *extra: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        env=clean_env(),
    )
    return proc.returncode, proc.stdout + proc.stderr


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

    if failures:
        print(f"\nFAILED {len(failures)} case(s):")
        for line in failures:
            print(f"  {line}")
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
