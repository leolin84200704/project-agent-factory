#!/usr/bin/env python3
"""Weekly read-only bloat report across the agent fleet.

This measures and reports. It never deletes, never edits, and never opens a PR. A
recurring job whose purpose is deletion creates pressure to find something to delete,
and the irreversible class is real: distilled dream reports and ingest state live only
on disk, outside git. So the cadence detects, and slimming stays a reviewed change.

What it flags per repository:
  - session-start load over, or close to, the ceiling declared in `.agent-verify.json`
  - a large always-loaded set with no ceiling declared at all
  - local branches already merged into the default branch and never pruned
  - extra git worktrees left behind

`mind-state` is excluded unconditionally. Its contents are off limits to every other
agent, and that includes a size survey.

Usage:
  python3 fleet-bloat-report.py                      # markdown to stdout
  python3 fleet-bloat-report.py --json
  python3 fleet-bloat-report.py --notify             # Telegram, only if something is flagged
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

# Never surveyed, never read, never opened. See the hard boundary in ~/.claude/CLAUDE.md.
HARD_EXCLUDE = {"mind-state"}

# A repo that declares no ceiling is only worth reporting once its always-loaded set is
# big enough to matter. Below this it is noise.
UNDECLARED_ALERT_BYTES = 25_000

# Within this fraction of the ceiling, say so before it starts failing merges.
NEAR_CEILING = 0.90

STALE_BRANCH_ALERT = 3

# Files that make up the always-loaded set when a repo has not declared its own. Kept
# deliberately generous: an over-estimate prompts a declaration, which is the goal.
HEURISTIC_BOOTSTRAP = (
    "CORE.md",
    "AGENTS.md",
    "CLAUDE.md",
    "AGENT.md",
    "FEEDBACK.md",
    "RETRIEVAL.md",
    "PERMISSIONS.md",
    "short-term-memory/_index.md",
    "long-term-memory/_index.md",
    "journal/_index.md",
    "storage/short_term_memory/_index.md",
)


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )
    return proc.stdout if proc.returncode == 0 else ""


def default_branch(repo: Path, contract: dict) -> str:
    declared = contract.get("default_branch")
    if declared:
        return declared
    for candidate in ("main", "master"):
        if git(repo, "rev-parse", "--verify", f"origin/{candidate}").strip():
            return candidate
    return "main"


def survey(repo: Path) -> dict:
    contract_path = repo / ".agent-verify.json"
    contract: dict = {}
    if contract_path.is_file():
        try:
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            contract = {}

    config = contract.get("bootstrap") if isinstance(contract.get("bootstrap"), dict) else None
    declared = config is not None
    files = (config or {}).get("files") or [
        rel for rel in HEURISTIC_BOOTSTRAP if (repo / rel).is_file()
    ]
    ceiling = (config or {}).get("ceiling_bytes")

    total = 0
    for rel in files:
        path = repo / rel
        if path.is_file():
            total += path.stat().st_size

    lint = ((contract.get("commands") or {}).get("lint")) or []
    gated = any("bootstrap_budget" in str(cmd) for cmd in lint)

    branch = default_branch(repo, contract)
    merged = [
        line.strip().lstrip("* ").strip()
        for line in git(repo, "branch", "--merged", f"origin/{branch}").splitlines()
        if line.strip() and line.strip().lstrip("* ").strip() not in (branch, "main", "master")
    ]
    worktrees = max(0, len(git(repo, "worktree", "list").splitlines()) - 1)
    tracked = len([line for line in git(repo, "ls-files").splitlines() if line])

    flags = []
    if declared and ceiling and total > ceiling:
        flags.append(f"session-start load {total:,} B over its {ceiling:,} B ceiling")
    elif declared and ceiling and total > ceiling * NEAR_CEILING:
        flags.append(f"session-start load {total:,} B is within 10% of its {ceiling:,} B ceiling")
    if not declared and total >= UNDECLARED_ALERT_BYTES:
        flags.append(f"loads {total:,} B per session with no ceiling declared")
    if len(merged) > STALE_BRANCH_ALERT:
        flags.append(f"{len(merged)} merged local branches never pruned")
    if worktrees:
        flags.append(f"{worktrees} extra git worktree(s) left behind")

    return {
        "repo": repo.name,
        "bootstrap_bytes": total,
        "ceiling_bytes": ceiling,
        "declared": declared,
        "gated": gated,
        "tracked_files": tracked,
        "merged_branches": len(merged),
        "worktrees": worktrees,
        "flags": flags,
    }


def collect(root: Path) -> list[dict]:
    rows = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name in HARD_EXCLUDE:
            continue
        if not (child / ".git").exists():
            continue
        rows.append(survey(child))
    return rows


def render(rows: list[dict]) -> str:
    flagged = [r for r in rows if r["flags"]]
    lines = [
        f"# Fleet bloat report — {date.today().isoformat()}",
        "",
        f"{len(rows)} repositories surveyed, {len(flagged)} flagged. "
        "`mind-state` is excluded by its hard boundary.",
        "",
        "| repo | session-start | ceiling | gated | tracked | merged branches |",
        "|---|---|---|---|---|---|",
    ]
    for r in sorted(rows, key=lambda x: -x["bootstrap_bytes"]):
        ceiling = f"{r['ceiling_bytes']:,}" if r["ceiling_bytes"] else "none"
        lines.append(
            f"| `{r['repo']}` | {r['bootstrap_bytes']:,} B | {ceiling} | "
            f"{'yes' if r['gated'] else 'no'} | {r['tracked_files']} | {r['merged_branches']} |"
        )

    if flagged:
        lines += ["", "## Flagged", ""]
        for r in flagged:
            lines.append(f"- **{r['repo']}**")
            for flag in r["flags"]:
                lines.append(f"  - {flag}")
    else:
        lines += ["", "Nothing flagged this week."]

    lines += [
        "",
        "Slimming is a reviewed change, not something this job performs. Open a branch, "
        "run the repo's own gate, and ship it through consensus.",
    ]
    return "\n".join(lines) + "\n"


def notify(rows: list[dict], env_file: Path | None) -> int:
    flagged = [r for r in rows if r["flags"]]
    if not flagged:
        print("notify: nothing flagged, no message sent")
        return 0

    if env_file and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_USER_ID")
    if not token or not chat:
        print("notify: skipped (no credentials)")
        return 0

    body = [f"Fleet bloat report {date.today().isoformat()} — {len(flagged)} flagged"]
    for r in flagged:
        body.append(f"\n{r['repo']}:")
        for flag in r["flags"]:
            body.append(f"  - {flag}")
    text = "\n".join(body)[:4000]

    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            ok = json.loads(response.read()).get("ok") is True
    except Exception as exc:  # noqa: BLE001 - a failed push must not fail the report
        print(f"notify: push failed ({exc})")
        return 1
    print("notify: pushed" if ok else "notify: Telegram rejected the message")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path.home() / "personal_project"))
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--notify", action="store_true")
    parser.add_argument(
        "--env-file",
        default=str(Path.home() / "personal_project" / "general-personal-agent" / ".env"),
        help="file holding TELEGRAM_BOT_TOKEN and TELEGRAM_USER_ID",
    )
    parser.add_argument("--out", help="also write the markdown report to this path")
    args = parser.parse_args()

    root = Path(args.root).expanduser()
    if not root.is_dir():
        print(f"FAIL: {root} is not a directory")
        return 1

    rows = collect(root)
    if not rows:
        print(f"FAIL: no git repositories found under {root}")
        return 1

    if args.as_json:
        print(json.dumps(rows, indent=2))
    else:
        report = render(rows)
        print(report, end="")
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")

    if args.notify:
        return notify(rows, Path(args.env_file).expanduser())
    return 0


if __name__ == "__main__":
    sys.exit(main())
