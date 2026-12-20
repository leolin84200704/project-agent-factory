#!/usr/bin/env python3
"""Behavioral tests for bootstrap_budget.py.

Each case builds a throwaway git repository, injects one defect, and asserts the check
fails for that reason. Asserting the message rather than only the exit code keeps a case
from passing because something else broke, or because the script crashed.

Git exports GIT_DIR and friends to hook subprocesses, so `git init` inside a temporary
directory can rewrite the parent repository's config. Every subprocess here runs with
those variables stripped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "bootstrap_budget.py"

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
    return env


def build(root: Path, contract: dict | None, sizes: dict[str, int | str]) -> None:
    for name, spec in sizes.items():
        text = spec if isinstance(spec, str) else ("x" * spec)
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    if contract is not None:
        (root / ".agent-verify.json").write_text(json.dumps(contract), encoding="utf-8")
    env = clean_env()
    subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, env=env, check=True)


def run(root: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(CHECK), "--repo", str(root)],
        capture_output=True,
        text=True,
        env=clean_env(),
    )
    return proc.returncode, proc.stdout + proc.stderr


def case(
    name: str,
    contract: dict | None,
    sizes: dict[str, int],
    expected: int,
    expect_text: str = "",
    after=None,
) -> None:
    root = Path(tempfile.mkdtemp(prefix="bootstrap-budget-"))
    try:
        build(root, contract, sizes)
        if after is not None:
            after(root)
        code, out = run(root)

        problems = []
        if code != expected:
            problems.append(f"exit {code}, wanted {expected}")
        if "Traceback" in out:
            problems.append("the check crashed")
        if expect_text and expect_text not in out:
            problems.append(f"expected output to mention {expect_text!r}")
        if expected == 0 and "OK" not in out:
            problems.append("no OK line")

        if problems:
            failures.append(f"{name}: " + "; ".join(problems))
            print(f"  FAIL  {name} — {'; '.join(problems)}")
        else:
            print(f"  ok    {name}")
    finally:
        shutil.rmtree(root, ignore_errors=True)


GOOD = {
    "version": 1,
    "bootstrap": {"ceiling_bytes": 1000, "files": ["CORE.md", "AGENTS.md"]},
}


def main() -> int:
    print("test_bootstrap_budget:")

    case("under the ceiling passes", GOOD, {"CORE.md": 300, "AGENTS.md": 400}, 0)
    case(
        "at the ceiling exactly passes",
        GOOD,
        {"CORE.md": 500, "AGENTS.md": 500},
        0,
    )
    case(
        "over the ceiling fails",
        GOOD,
        {"CORE.md": 600, "AGENTS.md": 600},
        1,
        "over the 1,000 ceiling",
    )
    case(
        "missing contract fails",
        None,
        {"CORE.md": 10, "AGENTS.md": 10},
        1,
        ".agent-verify.json",
    )
    case(
        "contract without a bootstrap object fails",
        {"version": 1},
        {"CORE.md": 10, "AGENTS.md": 10},
        1,
        "no `bootstrap` object",
    )
    case(
        "empty file list fails instead of passing on an empty set",
        {"version": 1, "bootstrap": {"ceiling_bytes": 1000, "files": []}},
        {"CORE.md": 10},
        1,
        "non-empty list",
    )
    case(
        "zero ceiling fails",
        {"version": 1, "bootstrap": {"ceiling_bytes": 0, "files": ["CORE.md"]}},
        {"CORE.md": 10},
        1,
        "positive integer",
    )
    # bool subclasses int, so a boolean would pass an `isinstance(..., int)` guard and act
    # as a one-byte ceiling.
    case(
        "a boolean ceiling fails rather than acting as one byte",
        {"version": 1, "bootstrap": {"ceiling_bytes": True, "files": ["CORE.md"]}},
        {"CORE.md": 10},
        1,
        "positive integer",
    )
    case(
        "a string ceiling fails",
        {"version": 1, "bootstrap": {"ceiling_bytes": "1000", "files": ["CORE.md"]}},
        {"CORE.md": 10},
        1,
        "positive integer",
    )
    # Declared, present on disk, absent from the index: only a git-index check catches it,
    # and a local pass with a CI failure is the exact asymmetry being prevented.
    case(
        "a declared file that git does not track fails",
        {"version": 1, "bootstrap": {"ceiling_bytes": 1000, "files": ["CORE.md", "LOCAL.md"]}},
        {"CORE.md": 10},
        1,
        "which git does not track",
        after=lambda r: (r / "LOCAL.md").write_text("x" * 10, encoding="utf-8"),
    )
    case(
        "a tracked file deleted from the working tree fails",
        GOOD,
        {"CORE.md": 10, "AGENTS.md": 10},
        1,
        "missing from the working tree",
        after=lambda r: (r / "AGENTS.md").unlink(),
    )

    with_l0_limit = {
        "version": 1,
        "bootstrap": {
            "ceiling_bytes": 5000,
            "files": ["CORE.md", "AGENTS.md"],
            "file_limits": {"CORE.md": {"max_cjk_chars": 200, "max_en_words": 150}},
        },
    }
    cjk_char = "\u4e2d"
    case(
        "per-file CJK count at exact 200 limit passes",
        with_l0_limit,
        {"CORE.md": cjk_char * 200, "AGENTS.md": 100},
        0,
    )
    case(
        "per-file CJK count over 200 limit fails",
        with_l0_limit,
        {"CORE.md": cjk_char * 201, "AGENTS.md": 100},
        1,
        "201 CJK chars, over the 200 ceiling",
    )
    case(
        "per-file English word count at exact 150 limit passes",
        with_l0_limit,
        {"CORE.md": " ".join(["rule"] * 150), "AGENTS.md": 100},
        0,
    )
    case(
        "per-file English word count over 150 limit fails",
        with_l0_limit,
        {"CORE.md": " ".join(["rule"] * 151), "AGENTS.md": 100},
        1,
        "151 English words, over the 150 ceiling",
    )
    case(
        "mixed CJK and English within combined 100% budget passes",
        with_l0_limit,
        {"CORE.md": (cjk_char * 180) + " Leo emoji file:///Users/demo/a/b/c/d/e", "AGENTS.md": 100},
        0,
    )
    case(
        "mixed CJK and English exceeding combined 100% budget fails",
        with_l0_limit,
        {"CORE.md": (cjk_char * 150) + " " + " ".join(["word"] * 100), "AGENTS.md": 100},
        1,
        "combined bilingual budget",
    )
    case(
        "boolean per-file limit fails instead of acting as 1",
        {
            "version": 1,
            "bootstrap": {
                "ceiling_bytes": 5000,
                "files": ["CORE.md"],
                "file_limits": {"CORE.md": {"max_cjk_chars": True}},
            },
        },
        {"CORE.md": cjk_char},
        1,
        "positive integer",
    )
    case(
        "empty per-file limit spec fails",
        {
            "version": 1,
            "bootstrap": {
                "ceiling_bytes": 5000,
                "files": ["CORE.md"],
                "file_limits": {"CORE.md": {}},
            },
        },
        {"CORE.md": "ok"},
        1,
        "must set `max_cjk_chars`, `max_en_words`, and/or `max_bytes`",
    )
    max_bytes_contract = {
        "version": 1,
        "bootstrap": {
            "ceiling_bytes": 5000,
            "files": ["CORE.md", "profiles/personal.md"],
            "file_limits": {"profiles/personal.md": {"max_bytes": 50}},
        },
    }
    case(
        "per-file max_bytes at exact 50-byte limit passes",
        max_bytes_contract,
        {"CORE.md": 10, "profiles/personal.md": 50},
        0,
    )
    case(
        "per-file max_bytes over 50-byte limit fails",
        max_bytes_contract,
        {"CORE.md": 10, "profiles/personal.md": 51},
        1,
        "over the 50 ceiling",
    )
    case(
        "per-file max_bytes combined with max_cjk_chars enforces both limits",
        {
            "version": 1,
            "bootstrap": {
                "ceiling_bytes": 5000,
                "files": ["CORE.md"],
                "file_limits": {"CORE.md": {"max_bytes": 50, "max_cjk_chars": 5}},
            },
        },
        {"CORE.md": cjk_char * 6},
        1,
        "6 CJK chars, over the 5 ceiling",
    )
    case(
        "boolean per-file max_bytes fails instead of acting as 1",
        {
            "version": 1,
            "bootstrap": {
                "ceiling_bytes": 5000,
                "files": ["CORE.md"],
                "file_limits": {"CORE.md": {"max_bytes": True}},
            },
        },
        {"CORE.md": "ok"},
        1,
        "positive integer",
    )

    real_repo = CHECK.resolve().parent.parent.parent
    real_code, real_out = run(real_repo)
    m_real = re.search(r"file limit \(CORE\.md\): (\d+) CJK chars, (\d+) English words", real_out)
    real_counts_ok = bool(m_real) and int(m_real.group(1)) <= 200 and int(m_real.group(2)) <= 150
    if real_code != 0 or not real_counts_ok or "file limit (profiles/personal.md):" not in real_out or "OK" not in real_out:
        failures.append(f"real repository bootstrap check: exit={real_code} out={real_out!r}")
        print(f"  FAIL  real repository CORE.md + profiles budget check — {real_out.strip()}")
    else:
        print(f"  ok    real repository CORE.md ({m_real.group(1)} CJK, {m_real.group(2)} EN) and profiles pass")

    if failures:
        print(f"\nFAILED {len(failures)} case(s):")
        for line in failures:
            print(f"  {line}")
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
