#!/usr/bin/env python3
"""Ceiling on what an agent repository loads at session start.

Every session pays the always-loaded set on turn one, and nothing else in a memory
repository costs tokens per session, so this is the one size that regresses without
anyone noticing. Rules duplicated from a globally loaded L0 file are the usual cause:
they get paid for twice and no reader can tell.

The set and the ceiling are declared per repository in `.agent-verify.json`:

    "bootstrap": {
      "ceiling_bytes": 30000,
      "files": ["CORE.md", "AGENTS.md"]
    }

This file is standalone on purpose. It imports nothing from the factory, so an instance
repository whose CI clones only itself can run a verbatim copy. The canonical version
lives at `project-agent-factory/framework/checks/bootstrap_budget.py`.

Usage:
  python3 bootstrap_budget.py --repo .
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def tracked_files(repo: Path) -> set[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files"], capture_output=True, text=True, check=True
    )
    return {line for line in out.stdout.splitlines() if line}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="repository root (default: cwd)")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    contract_path = repo / ".agent-verify.json"
    if not contract_path.is_file():
        print(f"FAIL: {contract_path} is missing; a High-Trust repo declares its contract there")
        return 1

    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    config = contract.get("bootstrap")

    # Wiring this command without declaring the budget would pass on an empty set, which
    # is the failure mode every floor in this framework exists to prevent.
    if not isinstance(config, dict):
        print(
            "FAIL: .agent-verify.json has no `bootstrap` object. Declare the always-loaded "
            "set and its ceiling, or remove this command from `commands.lint`."
        )
        return 1

    files = config.get("files")
    ceiling = config.get("ceiling_bytes")
    if not isinstance(files, list) or not files:
        print("FAIL: `bootstrap.files` must be a non-empty list of repo-relative paths")
        return 1
    # bool subclasses int in Python, so `"ceiling_bytes": true` would otherwise read as a
    # one-byte ceiling and fail every repo for the wrong reason.
    if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling <= 0:
        print("FAIL: `bootstrap.ceiling_bytes` must be a positive integer")
        return 1

    tracked = tracked_files(repo)
    problems: list[str] = []
    total = 0
    for rel in files:
        if rel not in tracked:
            problems.append(f"`bootstrap.files` names {rel}, which git does not track")
            continue
        path = repo / rel
        if not path.is_file():
            problems.append(f"{rel} is tracked but missing from the working tree")
            continue
        total += path.stat().st_size

    print(f"bootstrap budget: {total:,} / {ceiling:,} bytes across {len(files)} files")

    if total > ceiling:
        problems.append(
            f"session-start load is {total:,} bytes, over the {ceiling:,} ceiling by "
            f"{total - ceiling:,}. Move narrative and history out of the always-loaded set, "
            "or delete rules that a globally loaded L0 file already owns. Raising the "
            "ceiling is the last resort, not the first."
        )

    if problems:
        print(f"\nFAILED with {len(problems)} finding(s):")
        for line in problems:
            print(f"  [bootstrap] {line}")
        return 1

    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
