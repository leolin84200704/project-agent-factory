#!/usr/bin/env python3
"""Ceiling on what an agent repository loads at session start.

Every session pays the always-loaded set on turn one, and nothing else in a memory
repository costs tokens per session, so this is the one size that regresses without
anyone noticing. Rules duplicated from a globally loaded L0 file are the usual cause:
they get paid for twice and no reader can tell.

The set, byte ceiling, and optional per-file character or word limits are declared per
repository in `.agent-verify.json`:

    "bootstrap": {
      "ceiling_bytes": 26000,
      "files": ["CORE.md", "AGENTS.md"],
      "file_limits": {
        "CORE.md": {"max_cjk_chars": 200, "max_en_words": 150}
      }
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
import re
import subprocess
import sys
from pathlib import Path

CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+")
EN_WORD_RE = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")


def tracked_files(repo: Path) -> set[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files"], capture_output=True, text=True, check=True
    )
    return {line for line in out.stdout.splitlines() if line}


def count_cjk_and_en(text: str) -> tuple[int, int]:
    # Strip URI literals first so local path segments do not inflate prose word counts.
    without_urls = URL_RE.sub(" ", text)
    return len(CJK_CHAR_RE.findall(without_urls)), len(EN_WORD_RE.findall(without_urls))


def _is_positive_int(value: object) -> bool:
    # bool subclasses int in Python, so `"ceiling_bytes": true` would otherwise act as 1.
    return not isinstance(value, bool) and isinstance(value, int) and value > 0


def check_file_limits(
    repo: Path, tracked: set[str], raw_limits: object, problems: list[str]
) -> None:
    if raw_limits is None:
        return
    if not isinstance(raw_limits, dict):
        problems.append("`bootstrap.file_limits` must be an object mapping paths to limit objects")
        return

    for rel, spec in raw_limits.items():
        if not isinstance(rel, str) or not rel:
            problems.append("`bootstrap.file_limits` keys must be non-empty repo-relative paths")
            continue
        if not isinstance(spec, dict):
            problems.append(f"`bootstrap.file_limits[{rel!r}]` must be an object")
            continue
        max_cjk = spec.get("max_cjk_chars")
        max_en = spec.get("max_en_words")
        max_bytes = spec.get("max_bytes")
        if max_cjk is None and max_en is None and max_bytes is None:
            problems.append(
                f"`bootstrap.file_limits[{rel!r}]` must set `max_cjk_chars`, `max_en_words`, and/or `max_bytes`"
            )
            continue
        if max_cjk is not None and not _is_positive_int(max_cjk):
            problems.append(
                f"`bootstrap.file_limits[{rel!r}].max_cjk_chars` must be a positive integer"
            )
            continue
        if max_en is not None and not _is_positive_int(max_en):
            problems.append(
                f"`bootstrap.file_limits[{rel!r}].max_en_words` must be a positive integer"
            )
            continue
        if max_bytes is not None and not _is_positive_int(max_bytes):
            problems.append(
                f"`bootstrap.file_limits[{rel!r}].max_bytes` must be a positive integer"
            )
            continue
        if rel not in tracked:
            problems.append(f"`bootstrap.file_limits` names {rel}, which git does not track")
            continue
        path = repo / rel
        if not path.is_file():
            problems.append(f"{rel} is tracked but missing from the working tree")
            continue

        file_bytes = path.stat().st_size
        if isinstance(max_bytes, int):
            print(f"file limit ({rel}): {file_bytes:,} / {max_bytes:,} bytes")
            if file_bytes > max_bytes:
                problems.append(
                    f"{rel} is {file_bytes:,} bytes, over the {max_bytes:,} ceiling by "
                    f"{file_bytes - max_bytes:,}."
                )

        if max_cjk is not None or max_en is not None:
            cjk_count, en_count = count_cjk_and_en(path.read_text(encoding="utf-8"))
            print(f"file limit ({rel}): {cjk_count} CJK chars, {en_count} English words")

            if isinstance(max_cjk, int) and cjk_count > max_cjk:
                problems.append(
                    f"{rel} has {cjk_count} CJK chars, over the {max_cjk} ceiling by "
                    f"{cjk_count - max_cjk}."
                )
            if isinstance(max_en, int) and en_count > max_en:
                problems.append(
                    f"{rel} has {en_count} English words, over the {max_en} ceiling by "
                    f"{en_count - max_en}."
                )
            # Cross-multiply `cjk/max_cjk + en/max_en <= 1` in exact integers so bilingual text
            # cannot claim both budgets at once.
            if (
                isinstance(max_cjk, int)
                and isinstance(max_en, int)
                and cjk_count <= max_cjk
                and en_count <= max_en
                and (cjk_count * max_en + en_count * max_cjk > max_cjk * max_en)
            ):
                ratio_pct = round(((cjk_count / max_cjk) + (en_count / max_en)) * 100, 1)
                problems.append(
                    f"{rel} combined bilingual budget is {ratio_pct}% (> 100% across "
                    f"{cjk_count}/{max_cjk} CJK chars and {en_count}/{max_en} English words)."
                )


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
    if not _is_positive_int(ceiling):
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

    check_file_limits(repo, tracked, config.get("file_limits"), problems)

    if problems:
        print(f"\nFAILED with {len(problems)} finding(s):")
        for line in problems:
            print(f"  [bootstrap] {line}")
        return 1

    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
