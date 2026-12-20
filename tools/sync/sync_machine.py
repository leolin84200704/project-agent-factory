#!/usr/bin/env python3
"""Synchronize and verify machine-level agent factory infrastructure (`paf sync`).

Aligns dual-harness bootstrap files (`framework/harness/sync_harnesses.py`), verifies or
sets global `git config core.hooksPath` to `project-agent-factory/framework/githooks`,
reports pending/quarantined offline lesson outbox entries (`~/.local/state/paf/outbox`),
and inspects loaded macOS `launchd` scheduler jobs.

Usage:
  paf sync                     # apply harness + git hooksPath sync and report status
  paf sync --force-hooks-path  # overwrite a pre-existing unrelated global core.hooksPath
  paf sync --check             # read-only drift & outbox check (exit 1 if drifted/pending)
  paf sync --check --json      # structured JSON report
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

TOOL_DIR = Path(__file__).resolve().parent
FACTORY_ROOT = TOOL_DIR.parent.parent
SYNC_HARNESSES_PATH = FACTORY_ROOT / "framework" / "harness" / "sync_harnesses.py"
DEFAULT_OUTBOX_DIR = Path.home() / ".local" / "state" / "paf" / "outbox"
GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)
EXPECTED_LAUNCHD_JOBS = (
    "com.project-agent-factory.fleet-report",
    "com.personal-agent-factory.lesson-consolidator",
    "com.leo.paf-watcher",
)


def _clean_git_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    return env


def _load_sync_harnesses(factory_root: Path) -> Any:
    path = factory_root / "framework" / "harness" / "sync_harnesses.py"
    if not path.is_file():
        path = SYNC_HARNESSES_PATH
    name = "paf_sync_harnesses_mod"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load sync_harnesses.py from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _git_config_scope(git_config_file: Path | None) -> list[str]:
    if git_config_file is not None:
        return ["--file", str(git_config_file.expanduser().resolve())]
    return ["--global"]


def check_or_sync_git_hooks(
    factory_root: Path,
    *,
    check_only: bool,
    git_config_file: Path | None = None,
    force_hooks_path: bool = False,
) -> dict[str, Any]:
    expected = (factory_root / "framework" / "githooks").resolve()
    scope = _git_config_scope(git_config_file)
    try:
        read_proc = subprocess.run(
            ["git", "config", *scope, "--get", "core.hooksPath"],
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "in_sync": False,
            "current": None,
            "expected": str(expected),
            "updated": False,
            "error": str(exc),
        }

    raw_current = read_proc.stdout.strip() if read_proc.returncode == 0 else ""
    current_resolved = Path(raw_current).expanduser().resolve() if raw_current else None
    in_sync = current_resolved is not None and current_resolved == expected

    if in_sync or check_only:
        return {
            "in_sync": in_sync,
            "current": raw_current or None,
            "expected": str(expected),
            "updated": False,
            "error": None,
        }

    # Match framework/githooks/install.sh: never clobber a pre-existing unrelated
    # core.hooksPath silently, since that would disable another tool's git hooks.
    if raw_current and not force_hooks_path:
        return {
            "in_sync": False,
            "current": raw_current,
            "expected": str(expected),
            "updated": False,
            "error": (
                f"core.hooksPath is already set to '{raw_current}'; refusing to overwrite "
                "without --force-hooks-path"
            ),
        }

    if git_config_file is not None:
        git_config_file.expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    try:
        set_proc = subprocess.run(
            ["git", "config", *scope, "core.hooksPath", str(expected)],
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "in_sync": False,
            "current": raw_current or None,
            "expected": str(expected),
            "updated": False,
            "error": str(exc),
        }
    if set_proc.returncode != 0:
        return {
            "in_sync": False,
            "current": raw_current or None,
            "expected": str(expected),
            "updated": False,
            "error": (set_proc.stderr or set_proc.stdout or "").strip(),
        }
    return {
        "in_sync": True,
        "current": str(expected),
        "expected": str(expected),
        "updated": True,
        "error": None,
    }


def inspect_outbox(outbox_dir: Path) -> dict[str, Any]:
    resolved = outbox_dir.expanduser().resolve()
    pending = sorted(p.name for p in resolved.glob("*.json")) if resolved.is_dir() else []
    q_dir = resolved / "quarantine"
    quarantined = sorted(p.name for p in q_dir.glob("*.json")) if q_dir.is_dir() else []
    return {
        "path": str(resolved),
        "pending_count": len(pending),
        "pending_files": pending,
        "quarantined_count": len(quarantined),
        "quarantined_files": quarantined,
    }


def inspect_launchd(*, skip: bool = False, launchctl_bin: str = "launchctl") -> dict[str, Any]:
    if skip:
        return {"available": False, "reason": "skipped", "jobs": {}, "dream_jobs": []}
    if launchctl_bin == "launchctl" and platform.system() != "Darwin":
        return {"available": False, "reason": "non-darwin", "jobs": {}, "dream_jobs": []}
    resolved_bin = launchctl_bin if os.path.sep in launchctl_bin else shutil.which(launchctl_bin)
    if not resolved_bin or not os.access(resolved_bin, os.X_OK):
        return {"available": False, "reason": "launchctl_missing", "jobs": {}, "dream_jobs": []}

    try:
        proc = subprocess.run(
            [resolved_bin, "list"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "reason": str(exc), "jobs": {}, "dream_jobs": []}
    if proc.returncode != 0:
        return {
            "available": False,
            "reason": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:200],
            "jobs": {},
            "dream_jobs": [],
        }

    loaded_labels: set[str] = set()
    for line in proc.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and parts[2] != "Label":
            loaded_labels.add(parts[2])

    jobs = {label: (label in loaded_labels) for label in EXPECTED_LAUNCHD_JOBS}
    dream_jobs = sorted(lbl for lbl in loaded_labels if lbl.endswith(".dream"))
    return {
        "available": True,
        "reason": None,
        "jobs": jobs,
        "dream_jobs": dream_jobs,
    }


def sync_machine(
    factory_root: Path,
    home_dir: Path,
    *,
    check_only: bool = False,
    outbox_dir: Path = DEFAULT_OUTBOX_DIR,
    git_config_file: Path | None = None,
    force_hooks_path: bool = False,
    skip_launchd: bool = False,
    launchctl_bin: str = "launchctl",
) -> tuple[bool, dict[str, Any]]:
    factory_root = factory_root.expanduser().resolve()
    home_dir = home_dir.expanduser().resolve()
    sh_mod = _load_sync_harnesses(factory_root)

    harness_error: str | None = None
    harness_drifts: list[str] = []
    harness_clean = False
    try:
        harness_clean, harness_drifts = sh_mod.sync_harnesses(
            factory_root,
            home_dir,
            check_only=check_only,
        )
    except (OSError, ValueError) as exc:
        harness_error = str(exc)

    hooks_state = check_or_sync_git_hooks(
        factory_root,
        check_only=check_only,
        git_config_file=git_config_file,
        force_hooks_path=force_hooks_path,
    )
    outbox_state = inspect_outbox(outbox_dir)
    launchd_state = inspect_launchd(skip=skip_launchd, launchctl_bin=launchctl_bin)

    # In apply mode, harness_drifts lists files that were just updated; clean means no errors
    # and hooks aligned. In --check mode, any drift or unflushed/quarantined outbox fails.
    harness_ok = harness_error is None and (harness_clean if check_only else True)
    hooks_ok = bool(hooks_state["in_sync"]) and hooks_state["error"] is None
    outbox_ok = outbox_state["pending_count"] == 0 and outbox_state["quarantined_count"] == 0

    overall_ok = harness_ok and hooks_ok and (outbox_ok if check_only else True)
    warnings: list[str] = []
    if outbox_state["pending_count"] > 0:
        warnings.append(
            f"{outbox_state['pending_count']} pending offline lesson(s) in {outbox_state['path']}; "
            "run `paf propose-lesson --flush-outbox`"
        )
    if outbox_state["quarantined_count"] > 0:
        warnings.append(
            f"{outbox_state['quarantined_count']} quarantined lesson(s) in {outbox_state['path']}/quarantine"
        )
    if launchd_state["available"]:
        missing_jobs = [lbl for lbl, loaded in launchd_state["jobs"].items() if not loaded]
        if missing_jobs:
            warnings.append("launchd jobs not loaded: " + ", ".join(missing_jobs))

    report = {
        "mode": "check" if check_only else "apply",
        "ok": overall_ok,
        "factory_root": str(factory_root),
        "home": str(home_dir),
        "harnesses": {
            "ok": harness_ok,
            "changed_or_drifted": harness_drifts,
            "error": harness_error,
        },
        "git_hooks": hooks_state,
        "outbox": outbox_state,
        "launchd": launchd_state,
        "warnings": warnings,
    }
    return overall_ok, report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factory-root", type=Path, default=FACTORY_ROOT)
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--outbox-dir", type=Path, default=DEFAULT_OUTBOX_DIR)
    parser.add_argument("--git-config-file", type=Path, default=None)
    parser.add_argument(
        "--force-hooks-path",
        action="store_true",
        help="overwrite a pre-existing core.hooksPath pointing elsewhere",
    )
    parser.add_argument("--launchctl-bin", default="launchctl")
    parser.add_argument("--skip-launchd", action="store_true")
    parser.add_argument("--check", action="store_true", help="verify drift without modifying disk")
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ok, report = sync_machine(
        args.factory_root,
        args.home,
        check_only=args.check,
        outbox_dir=args.outbox_dir,
        git_config_file=args.git_config_file,
        force_hooks_path=args.force_hooks_path,
        skip_launchd=args.skip_launchd,
        launchctl_bin=args.launchctl_bin,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
        return 0 if ok else 1

    status = "OK" if ok else "DRIFT"
    print(f"paf sync ({report['mode']}): {status}")
    h = report["harnesses"]
    if h["error"]:
        print(f"  [ERROR] harnesses: {h['error']}", file=sys.stderr)
    elif h["changed_or_drifted"]:
        verb = "drifted" if args.check else "synced"
        print(f"  harnesses ({verb}): {len(h['changed_or_drifted'])} target(s)")
        for p in h["changed_or_drifted"]:
            print(f"    - {p}")
    else:
        print("  harnesses: in sync")

    g = report["git_hooks"]
    print(
        f"  git core.hooksPath: {'ok' if g['in_sync'] else 'DRIFT'} "
        f"(current={g['current'] or 'unset'}, expected={g['expected']})"
    )
    if g.get("error"):
        print(f"  [ERROR] git core.hooksPath: {g['error']}", file=sys.stderr)
    ob = report["outbox"]
    print(
        f"  lesson outbox: pending={ob['pending_count']} quarantined={ob['quarantined_count']} ({ob['path']})"
    )
    ld = report["launchd"]
    if ld["available"]:
        loaded_summary = ", ".join(
            f"{k}={'on' if v else 'off'}" for k, v in sorted(ld["jobs"].items())
        )
        print(f"  launchd: {loaded_summary}; dream_jobs={len(ld['dream_jobs'])}")
    else:
        print(f"  launchd: unavailable ({ld['reason']})")
    for w in report["warnings"]:
        print(f"  [WARN] {w}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
