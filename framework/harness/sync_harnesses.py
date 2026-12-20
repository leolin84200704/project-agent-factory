#!/usr/bin/env python3
"""Synchronize global Claude Code and Antigravity harness configuration from one source.

Reads `CORE.md` (read-only) from `project-agent-factory` and generates identical global
bootstrap instructions for `~/.claude/CLAUDE.md` and
`~/.gemini/config/plugins/personal-agent/rules/AGENTS.md`, while wiring the shared
`session_start_router.py` and `block-core-l0-edits.sh` hooks idempotently.

Usage:
  python3 framework/harness/sync_harnesses.py            # apply updates to $HOME
  python3 framework/harness/sync_harnesses.py --check    # exit 1 if any target drifted
  python3 framework/harness/sync_harnesses.py --home DIR # hermetic test target
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

FACTORY_ROOT = Path(__file__).resolve().parent.parent.parent
PRIVATE_REPO_NAME = "mind" + "-" + "state"


def extract_l0_rules(core_md: Path) -> list[str]:
    lines = [
        line.strip()
        for line in core_md.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not lines:
        raise ValueError(f"{core_md} contains no L0 rules")
    return lines


def render_global_bootstrap(factory_root: Path, home_dir: Path, l0_rules: list[str]) -> str:
    private_dir = home_dir / "personal_project" / PRIVATE_REPO_NAME
    rules_block = "\n".join(f"   {rule}" for rule in l0_rules)
    return (
        "# Global Agent Context (Managed by project-agent-factory/framework/harness/sync_harnesses.py)\n\n"
        f"## HARD BOUNDARY — `{PRIVATE_REPO_NAME}` agent is private\n\n"
        f"The agent at `{private_dir}/` holds Leo's most personal psychological data. "
        "**When operating as ANY other agent or in ANY other working directory, it is strictly "
        f"forbidden to read, grep, open, cat, or otherwise access anything under `{PRIVATE_REPO_NAME}/`.** "
        f"The sole exception is `{PRIVATE_REPO_NAME}/.agent-factory/manifest.json` (non-sensitive "
        "factory metadata for `pattern-audit` / `paf audit`). This is enforced by global PreToolUse "
        "hooks in both Claude Code and Antigravity; the rule holds regardless of hooks.\n\n"
        "## L0 Universal Baseline (Inlined from CORE.md — Leo Only)\n\n"
        f"Source of truth: `{factory_root}/CORE.md`. Strictly Leo-only: agents NEVER edit, rename, "
        "overwrite, or auto-merge changes to `CORE.md`. Already inlined below (no Turn-1 read needed):\n\n"
        f"{rules_block}\n\n"
        "## Deterministic L1 Profile Routing (One Profile Per Session)\n\n"
        "SessionStart resolves each workspace from `.agent-factory/instance.json` `profile` "
        "(falling back to `AGENT.md` presence for `personal`, otherwise `engineering`):\n\n"
        f"1. **Personal profile (`personal`)**: Read `{factory_root}/profiles/personal.md` plus "
        "this workspace's own `AGENT.md`, `FEEDBACK.md`, and L2 `_index.md` tables. Never load "
        "`profiles/engineering.md` or another personal agent's memory unless Leo asks a cross-domain question.\n"
        f"2. **Engineering profile (`engineering`)**: Read `{factory_root}/profiles/engineering.md` "
        "plus this workspace's own `CLAUDE.md` and L2 `_index.md` tables. Never preload "
        "`profiles/personal.md` or `general-personal-agent` in engineering sessions.\n"
        "3. **Do not preload L3 bodies.** Drill L3 and verify L4 ground truth per question "
        f"(`{factory_root}/framework/RETRIEVAL.md`).\n"
    )


def render_agy_session_bridge(factory_root: Path) -> str:
    router = factory_root / "framework" / "harness" / "session_start_router.py"
    return (
        "#!/usr/bin/env python3\n"
        '"""Thin Antigravity SessionStart wrapper delegating to project-agent-factory."""\n\n'
        "import os\n"
        "import sys\n\n"
        f'ROUTER = "{router}"\n'
        'os.execv(sys.executable, [sys.executable, ROUTER, "--harness", "agy"])\n'
    )


def _ensure_claude_settings_hooks(settings: dict[str, Any], factory_root: Path, home_dir: Path) -> dict[str, Any]:
    out = json.loads(json.dumps(settings)) if isinstance(settings, dict) else {}
    hooks = out.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
        out["hooks"] = hooks

    core_hook_cmd = str(home_dir / ".claude" / "hooks" / "block-core-l0-edits.sh")
    pre_groups = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre_groups, list):
        pre_groups = []
        hooks["PreToolUse"] = pre_groups
    has_core_guard = any(
        isinstance(g, dict)
        and any(
            isinstance(h, dict) and str(h.get("command") or "").strip() == core_hook_cmd
            for h in (g.get("hooks") or [])
        )
        for g in pre_groups
    )
    if not has_core_guard:
        pre_groups.append(
            {
                "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": core_hook_cmd,
                        "timeout": 5,
                        "statusMessage": "CORE.md human-only guard",
                    }
                ],
            }
        )

    router_cmd = f'/usr/bin/python3 "{factory_root}/framework/harness/session_start_router.py" --harness claude'
    ss_groups = hooks.setdefault("SessionStart", [])
    if not isinstance(ss_groups, list):
        ss_groups = []
        hooks["SessionStart"] = ss_groups
    has_router = any(
        isinstance(g, dict)
        and any(
            isinstance(h, dict) and "session_start_router.py" in str(h.get("command") or "")
            for h in (g.get("hooks") or [])
        )
        for g in ss_groups
    )
    if not has_router:
        ss_groups.append(
            {
                "matcher": "",
                "hooks": [
                    {
                        "type": "command",
                        "command": router_cmd,
                        "timeout": 10,
                    }
                ],
            }
        )
    return out


def sync_harnesses(factory_root: Path, home_dir: Path, *, check_only: bool = False) -> tuple[bool, list[str]]:
    core_md = factory_root / "CORE.md"
    core_hook_src = factory_root / "framework" / "harness" / "block-core-l0-edits.sh"
    l0_rules = extract_l0_rules(core_md)
    global_doc = render_global_bootstrap(factory_root, home_dir, l0_rules)
    agy_bridge_src = render_agy_session_bridge(factory_root)
    core_hook_bytes = core_hook_src.read_text(encoding="utf-8")

    targets: list[tuple[Path, str, bool]] = [
        (home_dir / ".claude" / "CLAUDE.md", global_doc, False),
        (home_dir / ".claude" / "hooks" / "block-core-l0-edits.sh", core_hook_bytes, True),
    ]

    agy_plugin = home_dir / ".gemini" / "config" / "plugins" / "personal-agent"
    if agy_plugin.is_dir() or (home_dir / ".gemini").is_dir():
        targets.append((agy_plugin / "rules" / "AGENTS.md", global_doc, False))
        targets.append((agy_plugin / "scripts" / "session-start-bridge.py", agy_bridge_src, True))

    drifts: list[str] = []
    for dest, expected, executable in targets:
        current = dest.read_text(encoding="utf-8") if dest.is_file() else None
        if current != expected:
            drifts.append(str(dest))
            if not check_only:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(expected, encoding="utf-8")
        if executable and not check_only and dest.is_file():
            dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    claude_settings_path = home_dir / ".claude" / "settings.json"
    existing_settings: dict[str, Any] = {}
    if claude_settings_path.is_file():
        existing_settings = json.loads(claude_settings_path.read_text(encoding="utf-8"))
    desired_settings = _ensure_claude_settings_hooks(existing_settings, factory_root, home_dir)
    if desired_settings != existing_settings:
        drifts.append(str(claude_settings_path))
        if not check_only:
            claude_settings_path.parent.mkdir(parents=True, exist_ok=True)
            claude_settings_path.write_text(
                json.dumps(desired_settings, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    return len(drifts) == 0, drifts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factory-root", type=Path, default=FACTORY_ROOT)
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--check", action="store_true", help="verify targets match without writing")
    args = parser.parse_args()

    clean, changed = sync_harnesses(args.factory_root.resolve(), args.home.resolve(), check_only=args.check)
    if args.check:
        if clean:
            print("OK: dual-harness configs are in sync")
            return 0
        print("DRIFT detected in:")
        for p in changed:
            print(f"  - {p}")
        return 1

    if clean:
        print("OK: dual-harness configs already up to date")
    else:
        print(f"Synced {len(changed)} harness file(s):")
        for p in changed:
            print(f"  - {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
