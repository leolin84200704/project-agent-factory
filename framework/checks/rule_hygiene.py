#!/usr/bin/env python3
"""Deterministic rule and markdown bloat guardrail (`rule_hygiene.py`).

Enforces repo-wide markdown ceilings, per-file byte/bullet/section caps,
forbidden legacy paths, and incident-narrative bans declared under
`rule_hygiene` in `.agent-verify.json`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)
ENFORCED_BY_RE = re.compile(r"\benforced-by\s*:", re.IGNORECASE)
LIST_ITEM_RE = re.compile(r"^(?:[-*]|\d+\.)\s+")
INCIDENT_STORY_RES = (
    re.compile(r"\u771f\u5be6\u6848\u4f8b|\u771f\u5be6\u4e8b\u6545|\u7576\u65e5\u5be6\u4f8b|\u5be6\u6e2c"),
    re.compile(r"(?<![0-9A-Za-z_-])(?:VP-\d+|PR\s*#\d+)(?![0-9A-Za-z_-])"),
    re.compile(r"(?<![0-9A-Za-z_-])202\d-\d{2}-\d{2}(?![0-9A-Za-z_-])"),
)


def _is_pos_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val > 0


def _clean_git_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    return env


def tracked_files(repo: Path) -> set[str]:
    if not (repo / ".git").exists():
        return set()
    res = subprocess.run(
        ["git", "-C", str(repo), "ls-files"],
        capture_output=True,
        text=True,
        env=_clean_git_env(),
        check=True,
    )
    return {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}


def check_rule_hygiene(repo: Path) -> tuple[bool, list[str]]:
    repo = repo.expanduser().resolve()
    cfg_path = repo / ".agent-verify.json"
    if not cfg_path.is_file():
        return False, [f"missing {cfg_path}"]
    try:
        contract = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"invalid JSON in {cfg_path}: {exc}"]

    hygiene = contract.get("rule_hygiene")
    if not isinstance(hygiene, dict) or not hygiene:
        return False, [".agent-verify.json has no `rule_hygiene` object"]

    tracked = tracked_files(repo)
    problems: list[str] = []

    forbidden = hygiene.get("forbidden_paths") or []
    if not isinstance(forbidden, list):
        problems.append("`rule_hygiene.forbidden_paths` must be a list of paths")
    else:
        for rel in forbidden:
            if not isinstance(rel, str) or not rel.strip():
                problems.append("`rule_hygiene.forbidden_paths` entries must be non-empty strings")
                continue
            rel_clean = rel.strip()
            if rel_clean in tracked or (repo / rel_clean).exists():
                problems.append(f"forbidden legacy/duplicate file still exists: {rel_clean}")

    max_total_md = hygiene.get("max_total_md_bytes")
    if max_total_md is not None:
        if not _is_pos_int(max_total_md):
            problems.append("`rule_hygiene.max_total_md_bytes` must be a positive integer")
        else:
            md_candidates = (
                [repo / r for r in sorted(tracked) if r.endswith(".md")]
                if tracked
                else sorted(p for p in repo.rglob("*.md") if ".git" not in p.parts)
            )
            total_md_bytes = sum(
                p.stat().st_size for p in md_candidates if p.is_file() and not p.is_symlink()
            )
            print(f"rule_hygiene total markdown: {total_md_bytes:,} / {max_total_md:,} bytes")
            if total_md_bytes > max_total_md:
                problems.append(
                    f"total markdown is {total_md_bytes:,} bytes, over {max_total_md:,} ceiling "
                    f"by {total_md_bytes - max_total_md:,} (trim obsolete prose before adding new text)"
                )

    file_limits = hygiene.get("file_limits") or {}
    if not isinstance(file_limits, dict):
        problems.append("`rule_hygiene.file_limits` must be an object")
    else:
        for rel, spec in file_limits.items():
            if not isinstance(spec, dict):
                problems.append(f"`rule_hygiene.file_limits[{rel!r}]` must be an object")
                continue
            fpath = repo / rel
            if not fpath.is_file():
                problems.append(f"configured rule file missing: {rel}")
                continue
            raw_bytes = fpath.stat().st_size
            try:
                text = fpath.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                problems.append(f"{rel}: unreadable UTF-8 rule file ({exc})")
                continue

            max_b = spec.get("max_bytes")
            if max_b is not None:
                if not _is_pos_int(max_b):
                    problems.append(f"{rel}: `max_bytes` must be a positive integer")
                else:
                    print(f"rule_hygiene ({rel}): {raw_bytes:,} / {max_b:,} bytes")
                    if raw_bytes > max_b:
                        problems.append(
                            f"{rel} is {raw_bytes:,} bytes, over {max_b:,} ceiling by {raw_bytes - max_b:,}"
                        )

            max_bullet = spec.get("max_bullet_chars")
            if max_bullet is not None and not _is_pos_int(max_bullet):
                problems.append(f"{rel}: `max_bullet_chars` must be a positive integer")
            enforced_max = spec.get("enforced_by_max_chars")
            if enforced_max is not None and not _is_pos_int(enforced_max):
                problems.append(f"{rel}: `enforced_by_max_chars` must be a positive integer")
            forbid_stories = bool(spec.get("forbid_incident_narratives", False))
            in_frontmatter = False
            inspected_lines = 0
            bullet_count = 0
            lines = text.splitlines()
            for idx, line in enumerate(lines, start=1):
                if idx == 1 and line.strip() == "---":
                    in_frontmatter = True
                    continue
                if in_frontmatter:
                    if line.strip() == "---":
                        in_frontmatter = False
                    continue
                stripped = line.rstrip()
                if stripped:
                    inspected_lines += 1
                if forbid_stories and stripped:
                    for rx in INCIDENT_STORY_RES:
                        m = rx.search(stripped)
                        if m:
                            problems.append(
                                f"{rel}:{idx}: incident narrative or date marker {m.group(0)!r} "
                                "is forbidden inside active rules (leave history in git/PRs)"
                            )
                            break
                if line.startswith("## ") or not LIST_ITEM_RE.match(line.lstrip()):
                    continue
                bullet_count += 1
                if _is_pos_int(max_bullet) and len(stripped) > max_bullet:
                    problems.append(
                        f"{rel}:{idx}: bullet length {len(stripped)} exceeds {max_bullet} chars"
                    )
                if _is_pos_int(enforced_max) and ENFORCED_BY_RE.search(stripped):
                    if len(stripped) > enforced_max:
                        problems.append(
                            f"{rel}:{idx}: enforced-by bullet length {len(stripped)} exceeds "
                            f"{enforced_max} chars (keep only title + enforced-by pointer)"
                        )

            if in_frontmatter:
                problems.append(f"{rel}: unclosed YAML frontmatter (missing closing '---')")
            else:
                if (_is_pos_int(max_bullet) or _is_pos_int(enforced_max)) and bullet_count == 0:
                    problems.append(f"{rel}: guard inspected 0 bullets (empty or unparseable rule file)")
                if forbid_stories and inspected_lines == 0:
                    problems.append(f"{rel}: guard inspected 0 content lines")

            max_sec_b = spec.get("max_section_bytes")
            if max_sec_b is not None:
                if not _is_pos_int(max_sec_b):
                    problems.append(f"{rel}: `max_section_bytes` must be a positive integer")
                else:
                    sections = re.split(r"(?m)(?=^## )", text)
                    for sec in sections:
                        if not sec.startswith("## "):
                            continue
                        hdr = sec.splitlines()[0].strip()
                        sec_bytes = len(sec.encode("utf-8"))
                        if sec_bytes > max_sec_b:
                            problems.append(
                                f"{rel} ({hdr[:50]}): section size {sec_bytes:,} bytes exceeds {max_sec_b:,}"
                            )

    if "journal" in hygiene and hygiene["journal"] is not None:
        journal_cfg = hygiene["journal"]
        if not isinstance(journal_cfg, dict):
            problems.append("`rule_hygiene.journal` must be an object")
        elif journal_cfg.get("enabled") is not False:
            jh_path = Path(__file__).resolve().parent / "journal_hygiene.py"
            spec = importlib.util.spec_from_file_location("paf_journal_hygiene", jh_path)
            if spec is None or spec.loader is None:
                problems.append(f"cannot load journal_hygiene from {jh_path}")
            else:
                jh = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(jh)
                j_ok, j_findings, _ = jh.check_journal_hygiene(repo, cfg=journal_cfg)
                if not j_ok:
                    for item in j_findings:
                        problems.append(f"journal:{item['rule']}: {item['message']}")

    return len(problems) == 0, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    ok, problems = check_rule_hygiene(args.repo)
    if not ok:
        print(f"FAILED rule_hygiene with {len(problems)} finding(s):")
        for p in problems:
            print(f"  [rule_hygiene] {p}")
        return 1
    print("rule_hygiene: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
