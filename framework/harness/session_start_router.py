#!/usr/bin/env python3
"""Deterministic SessionStart profile router shared by Claude Code and Antigravity.

Resolves each active workspace to exactly one L1 profile (`personal` or `engineering`)
from `.agent-factory/instance.json` (falling back to workspace shape when absent) and
emits the exact startup file list so personal agents never preload engineering rules or
another personal agent's memory.

Privacy invariant: inspects only directories present in the current session's `cwd` or
`workspacePaths`, never reads file contents of private repos, and never mentions paths
outside the active workspace and the factory root.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

FACTORY_ROOT = Path(__file__).resolve().parent.parent.parent
RESTRICTED_PRIVATE_REPO = "mind" + "-" + "state"

PERSONAL_LOCAL_FILES = (
    "AGENT.md",
    "FEEDBACK.md",
    "PERMISSIONS.md",
    "CLAUDE.md",
    "short-term-memory/_index.md",
    "long-term-memory/_index.md",
    "journal/_index.md",
)

ENGINEERING_LOCAL_FILES = (
    "CLAUDE.md",
    "storage/short_term_memory/_index.md",
    "long-term-memory/_index.md",
    "journal/_index.md",
)


def _read_instance_profile(workspace: Path) -> str | None:
    inst_path = workspace / ".agent-factory" / "instance.json"
    if not inst_path.is_file():
        return None
    try:
        data = json.loads(inst_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    raw_profile = str(data.get("profile") or "").strip().lower()
    if raw_profile in ("personal", "engineering"):
        return raw_profile
    # Legacy instance.json files declared `index_style` before `profile` existed.
    idx_style = str(data.get("index_style") or "").strip().lower()
    if idx_style == "personal":
        return "personal"
    if idx_style == "code":
        return "engineering"
    return None


def resolve_profile(workspace: Path) -> str:
    explicit = _read_instance_profile(workspace)
    if explicit is not None:
        return explicit
    # Personal memory agents carry AGENT.md even when they also carry scripts or .agent-verify.json.
    if (workspace / "AGENT.md").is_file():
        return "personal"
    return "engineering"


def build_startup_plan(workspace: Path, factory_root: Path = FACTORY_ROOT) -> dict[str, Any]:
    profile = resolve_profile(workspace)
    profile_doc = factory_root / "profiles" / f"{profile}.md"
    candidates = PERSONAL_LOCAL_FILES if profile == "personal" else ENGINEERING_LOCAL_FILES
    local_files = [str(workspace / rel) for rel in candidates if (workspace / rel).is_file()]
    return {
        "workspace": str(workspace),
        "workspace_name": workspace.name,
        "profile": profile,
        "profile_doc": str(profile_doc),
        "local_files": local_files,
    }


def _is_private_path(path: Path) -> bool:
    return RESTRICTED_PRIVATE_REPO in {part.lower() for part in path.parts}


def _collect_workspaces(payload: dict[str, Any]) -> list[Path]:
    cwd = payload.get("cwd")
    has_cwd = isinstance(cwd, str) and bool(cwd.strip())

    raw_candidates: list[str] = []
    if has_cwd:
        raw_candidates.append(cwd.strip())
    for wp in payload.get("workspacePaths") or []:
        if isinstance(wp, str) and wp.strip():
            raw_candidates.append(wp.strip())
    if not raw_candidates:
        raw_candidates.append(os.getcwd())

    resolved_candidates = [Path(os.path.realpath(os.path.expanduser(cand))) for cand in raw_candidates]
    if has_cwd:
        anchor_in_private = _is_private_path(resolved_candidates[0])
    else:
        # Without an explicit cwd, fail closed: only treat the session as private when
        # every declared workspace candidate is inside the private boundary.
        anchor_in_private = all(_is_private_path(p) for p in resolved_candidates)

    seen: set[str] = set()
    workspaces: list[Path] = []
    for resolved in resolved_candidates:
        # Bidirectional isolation: never emit non-private workspaces into a private
        # session, and never emit private workspaces into a non-private session.
        if _is_private_path(resolved) != anchor_in_private:
            continue
        if resolved.is_dir() and str(resolved) not in seen:
            seen.add(str(resolved))
            workspaces.append(resolved)
    return workspaces


def render_message(plans: list[dict[str, Any]]) -> str:
    sections: list[str] = []
    for plan in plans:
        lines = [
            f"Workspace `{plan['workspace_name']}` ({plan['workspace']}) resolved to L1 profile `{plan['profile']}`.",
            "Load only these startup files before acting (do not load the other profile or another agent's memory):",
            f"  - {plan['profile_doc']}",
        ]
        for fp in plan["local_files"]:
            lines.append(f"  - {fp}")
        sections.append("\n".join(lines))
    return "[Factory Profile SessionStart Router]\n" + "\n\n".join(sections)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=("agy", "claude", "json"), default="agy")
    parser.add_argument("--factory-root", type=Path, default=FACTORY_ROOT)
    args = parser.parse_args()

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    workspaces = _collect_workspaces(payload)
    # Never leak paths from another directory into a private-boundary workspace or vice versa.
    plans = [build_startup_plan(ws, factory_root=args.factory_root.resolve()) for ws in workspaces]
    if not plans:
        print("{}")
        return 0

    if args.harness == "json":
        print(json.dumps({"plans": plans}, ensure_ascii=False, indent=2))
        return 0

    msg = render_message(plans)
    if args.harness == "agy":
        out = {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}
    else:
        out = {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": msg,
            }
        }
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("{}")
        sys.exit(0)
