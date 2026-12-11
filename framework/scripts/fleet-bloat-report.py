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
# Compared case-insensitively: APFS is case-insensitive by default, so a directory named
# `Mind-State` is the same directory and must be excluded too.
HARD_EXCLUDE = {"mind-state"}

TELEGRAM_API_BASE = "https://api.telegram.org"

# Worktrees `paf` creates for the two consensus sessions of an open PR. They are managed
# transient state torn down when the PR merges, so counting them would flag every repo
# that merely has a review in flight.
MANAGED_WORKTREE_MARKERS = ("/.local/state/paf/sessions/",)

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
    ceiling = (config or {}).get("ceiling_bytes")
    # A `bootstrap` object with no usable ceiling is not a declaration. Counting it as one
    # would skip both the over-ceiling flag and the undeclared-load flag, so a half-written
    # contract would be quieter than no contract at all.
    declared = config is not None and isinstance(ceiling, int) and not isinstance(ceiling, bool) and ceiling > 0
    if not declared:
        ceiling = None
    files = (config or {}).get("files") or [
        rel for rel in HEURISTIC_BOOTSTRAP if (repo / rel).is_file()
    ]

    total = 0
    for rel in files:
        path = repo / rel
        if path.is_file():
            total += path.stat().st_size

    lint = ((contract.get("commands") or {}).get("lint")) or []
    gated = any("bootstrap_budget" in str(cmd) for cmd in lint)

    branch = default_branch(repo, contract)
    # for-each-ref returns bare ref names. Parsing `git branch --merged` instead would
    # miscount two standard outputs: a branch checked out in a linked worktree is prefixed
    # `+ `, and a detached HEAD prints `* (HEAD detached at <sha>)`. Both survive a
    # `lstrip("* ")` and would be reported as stale branches that do not exist.
    merged = [
        name
        for name in git(
            repo,
            "for-each-ref",
            "--format=%(refname:short)",
            f"--merged=origin/{branch}",
            "refs/heads",
        ).split()
        if name not in (branch, "main", "master")
    ]
    # git reports resolved real paths, and on macOS /tmp is a symlink to /private/tmp, so
    # an unresolved comparison counts the repository's own main worktree.
    own = repo.resolve()
    worktrees = sum(
        1
        for line in git(repo, "worktree", "list", "--porcelain").splitlines()
        if line.startswith("worktree ")
        and Path(line[len("worktree ") :].strip()).resolve() != own
        and not any(marker in line for marker in MANAGED_WORKTREE_MARKERS)
    )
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


def is_repository_root(child: Path) -> bool:
    """True only for a real repository root, never a linked worktree or submodule.

    A linked worktree carries `.git` as a *file* pointing into its parent repository, so
    treating one as a repository would survey the same repo twice under a different
    directory name. That also defeats the hard boundary: a linked worktree of an excluded
    repository lives under whatever name it was created with.
    """
    dot_git = child / ".git"
    if not dot_git.is_dir():
        return False
    toplevel = git(child, "rev-parse", "--show-toplevel").strip()
    return bool(toplevel) and Path(toplevel).resolve() == child.resolve()


def collect(root: Path) -> list[dict]:
    rows = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.lower() in HARD_EXCLUDE:
            continue
        if not is_repository_root(child):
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


def load_env_file(env_file: Path) -> None:
    """Read KEY=VALUE pairs, tolerating the shapes a real .env uses.

    `export KEY="value"` is standard in a file meant to be sourced, and leaving the
    quotes attached produces a Telegram URL with a quote inside the token.
    """
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def notify(rows: list[dict], env_file: Path | None, api_base: str) -> int:
    flagged = [r for r in rows if r["flags"]]
    if not flagged:
        print("notify: nothing flagged, no message sent")
        return 0

    if env_file and env_file.is_file():
        load_env_file(env_file)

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
    request = urllib.request.Request(f"{api_base}/bot{token}/sendMessage", data=data)
    # The report is the product; the push is best effort. A dropped Wi-Fi connection on a
    # Sunday must not make the job look broken, so delivery problems print and exit 0.
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            ok = json.loads(response.read()).get("ok") is True
    except Exception as exc:  # noqa: BLE001 - any transport error is reported, not raised
        print(f"notify: push failed ({exc})")
        return 0
    print("notify: pushed" if ok else "notify: Telegram rejected the message")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        default=str(Path.home() / "personal_project"),
        help="directory holding the agent repositories (the installer passes the real one)",
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--notify", action="store_true")
    parser.add_argument(
        "--env-file",
        help="file holding TELEGRAM_BOT_TOKEN and TELEGRAM_USER_ID; "
        "defaults to general-personal-agent/.env under --root",
    )
    parser.add_argument("--api-base", default=TELEGRAM_API_BASE, help=argparse.SUPPRESS)
    parser.add_argument("--out", help="also write the markdown report to this path")
    args = parser.parse_args()

    root = Path(args.root).expanduser()
    # Derived from --root, not from a hardcoded layout: repos live under ~/personal_project
    # on one machine and ~/src on another, and a fixed default silently points at neither.
    env_file = (
        Path(args.env_file).expanduser()
        if args.env_file
        else root / "general-personal-agent" / ".env"
    )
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
        return notify(rows, env_file, args.api_base)
    return 0


if __name__ == "__main__":
    sys.exit(main())
