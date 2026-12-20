#!/usr/bin/env python3
"""Weekly read-only health report across the agent fleet.

This measures and reports. It never deletes, never edits, and never opens a PR. A
recurring job whose purpose is deletion creates pressure to find something to delete,
and the irreversible class is real: distilled dream reports and ingest state live only
on disk, outside git. So the cadence detects, and slimming stays a reviewed change.

What it flags per repository:
  - session-start load over, or close to, the ceiling declared in `.agent-verify.json`
  - a large always-loaded set with no ceiling declared at all
  - local branches already merged into the default branch and never pruned
  - extra git worktrees left behind
  - a consolidation pipeline that has stopped producing dream logs
  - a local checkout far behind its remote, or carrying many uncommitted changes
  - lesson pull requests queued against a factory repository and never consumed

Everything that can be is measured against `origin/<default-branch>` after an explicit
fetch. A survey of local working trees reports the state of the clone rather than the
state of the fleet: this job once reported an agent as four weeks stale when its remote
carried a dream log from three days earlier and the local checkout was 1,292 commits
behind. Where a repository gitignores the evidence a check needs, the row says `unknown`
and never `clean`, because a survey that reads absence of evidence as health inverts its
own purpose.

`mind-state` is excluded unconditionally. Its contents are off limits to every other
agent, and that includes a size survey.

Usage:
  python3 fleet-bloat-report.py                      # markdown to stdout
  python3 fleet-bloat-report.py --json
  python3 fleet-bloat-report.py --notify             # Telegram, only if something is flagged
  python3 fleet-bloat-report.py --no-fetch           # skip network, mark remote reads unknown
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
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

# A dream that runs every N hours is not late until it has missed two full runs. The floor
# raises the limit for fast cadences so a single skipped night is not an alert: a 24-hour
# cadence would otherwise fire at 60 hours, and 72 hours is three missed nights. A 72-hour
# cadence lands at 156 hours, which is two missed runs, as intended.
DEFAULT_DREAM_CADENCE_HOURS = 24
DREAM_STALE_FLOOR_HOURS = 72

# A checkout this far behind is no longer a copy of the thing being surveyed, so every
# other measurement taken from its working tree is suspect.
CLONE_BEHIND_ALERT = 50
CLONE_DIRTY_ALERT = 25

# Two Sunday consolidation opportunities, plus a week for the consolidation itself to land.
LESSON_PR_AGE_ALERT_DAYS = 21
LESSON_PR_COUNT_ALERT = 10

# A run that surveys almost nothing has usually found the wrong root or lost `git`, and it
# would otherwise report a clean fleet. Below this the run fails instead.
MIN_SURVEYED_REPOS = 3

HEARTBEAT = Path.home() / ".local" / "state" / "paf" / "fleet-health-heartbeat.json"
DEFAULT_OUTBOX_DIR = Path.home() / ".local" / "state" / "paf" / "outbox"
LEGACY_SCRIPT_NAMES = (
    "dream.md",
    "eval.py",
    "extract-failures.py",
    "extract-rules.py",
    "agent-metrics.py",
    "run-regression.py",
    "sweep-urgency.py",
)
HOT_LESSONS_RE = re.compile(
    r"<!--\s*hot-lessons:begin\s*-->(.*?)<!--\s*hot-lessons:end\s*-->",
    re.DOTALL | re.IGNORECASE,
)
ENFORCED_BY_RE = re.compile(r"\benforced-by\s*:", re.IGNORECASE)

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
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        # `git` missing from launchd's PATH used to raise out of the repository walk, before
        # the run reached the floor check that would have reported the problem.
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def git_ok(repo: Path, *args: str, timeout: int = 60) -> tuple[bool, str]:
    """Like `git`, but says whether the command succeeded.

    The plain helper collapses "the command failed" into "the output was empty", which is
    the shape that turns a broken run into a clean-looking report. Checks whose answer
    depends on telling those two apart use this one.

    `GIT_TERMINAL_PROMPT=0` turns a credential prompt into an error. Without it a scheduled
    run against a remote whose credentials expired blocks on stdin forever.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False, ""
    return proc.returncode == 0, proc.stdout


def fetch_origin(repo: Path, branch: str) -> bool:
    if not git(repo, "remote").strip():
        return False
    ok, _ = git_ok(repo, "fetch", "--quiet", "origin", branch, timeout=120)
    return ok


def parse_iso_date(text: str) -> date | None:
    """A malformed date must cost one row, never the whole report.

    `logs/dream-2026-99-99.md` is a plausible typo and `date.fromisoformat` raises on it,
    which would abort the survey of every remaining repository.
    """
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def remote_file(repo: Path, branch: str, rel: str) -> str | None:
    """Contents of a file as `origin/<branch>` has it, or None if it cannot be read there.

    None covers both "not tracked on the remote" and "the read failed", which every caller
    resolves the same way: fall back to the working tree. Several repositories gitignore
    `.agent-factory/`, so on those the local copy is the only copy there is.
    """
    ok, body = git_ok(repo, "show", f"origin/{branch}:{rel}")
    return body if ok else None


def cadence_from_instance(text: str) -> int | None:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    dream = data.get("dream")
    if not isinstance(dream, dict):
        return None
    hours = dream.get("cadence_hours")
    if isinstance(hours, int) and not isinstance(hours, bool) and hours > 0:
        return hours
    return None


def declared_dream_cadence(repo: Path, branch: str, remote_ok: bool) -> int | None:
    """Hours between consolidation runs, as the repository declares them.

    Read from `origin/<branch>` first: a clone that has not pulled for a month would
    otherwise be measured against a cadence the fleet has since changed. The working tree
    is the fallback, not the authority.

    The cadence currently lives in bash inside each `run-dream.sh`, where no other process
    can read it, so most repositories return None and are measured against the default.
    """
    sources: list[str] = []
    if remote_ok:
        remote = remote_file(repo, branch, ".agent-factory/instance.json")
        if remote is not None:
            sources.append(remote)
    instance = repo / ".agent-factory" / "instance.json"
    if instance.is_file():
        try:
            sources.append(instance.read_text(encoding="utf-8"))
        except OSError:
            pass
    for text in sources:
        hours = cadence_from_instance(text)
        if hours is not None:
            return hours
    return None


def runs_dream_pipeline(repo: Path, branch: str, remote_ok: bool) -> bool:
    """Whether this repository has a consolidation pipeline at all.

    Checks both legacy `scripts/run-dream.sh` and declarative `dream` config in
    `.agent-factory/instance.json` (on `origin/<branch>` first, falling back to working tree).
    """
    if remote_ok:
        ok, listing = git_ok(
            repo, "ls-tree", "--name-only", f"origin/{branch}", "scripts/run-dream.sh"
        )
        if ok and listing.strip():
            return True
    if (repo / "scripts" / "run-dream.sh").is_file():
        return True
    inst_text = read_repo_text(repo, branch, remote_ok, ".agent-factory/instance.json")
    if inst_text is not None:
        try:
            data = json.loads(inst_text)
            if isinstance(data, dict) and isinstance(data.get("dream"), dict) and data["dream"]:
                return True
        except json.JSONDecodeError:
            pass
    return False


def read_repo_text(repo: Path, branch: str, remote_ok: bool, rel: str) -> str | None:
    if remote_ok:
        remote = remote_file(repo, branch, rel)
        if remote is not None:
            return remote
    local = repo / rel
    if local.is_file():
        try:
            return local.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    return None


def profile_declaration(repo: Path, branch: str, remote_ok: bool) -> dict:
    raw = read_repo_text(repo, branch, remote_ok, ".agent-factory/instance.json")
    if raw is None:
        return {"has_instance_cfg": False, "profile": None, "missing_profile": False}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"has_instance_cfg": True, "profile": None, "missing_profile": True}
    prof = data.get("profile") if isinstance(data, dict) else None
    valid = isinstance(prof, str) and prof.strip() in ("personal", "engineering")
    return {
        "has_instance_cfg": True,
        "profile": prof.strip() if valid else None,
        "missing_profile": not valid,
    }


def legacy_script_copies(repo: Path, branch: str, remote_ok: bool) -> list[str]:
    """Detect copied factory scripts under `scripts/` in non-factory instance repositories."""
    if is_factory(repo):
        return []
    script_modes: dict[str, str] = {}
    if remote_ok:
        ok, listing = git_ok(repo, "ls-tree", f"origin/{branch}", "scripts/")
        if ok:
            for line in listing.splitlines():
                parts = line.split("\t", 1)
                if len(parts) != 2:
                    continue
                meta_parts = parts[0].split()
                mode = meta_parts[0] if meta_parts else ""
                name = Path(parts[1].strip()).name
                script_modes[name] = mode
    if not script_modes and (repo / "scripts").is_dir():
        for entry in sorted((repo / "scripts").iterdir()):
            if entry.is_file() or entry.is_symlink():
                script_modes[entry.name] = "120000" if entry.is_symlink() else "100644"

    found: list[str] = []
    for name in sorted(script_modes):
        mode = script_modes[name]
        if mode == "120000":
            continue
        if name in LEGACY_SCRIPT_NAMES:
            found.append(name)
        elif name == "run-dream.sh":
            txt = read_repo_text(repo, branch, remote_ok, "scripts/run-dream.sh") or ""
            if "paf" not in txt and "dream_engine.py" not in txt:
                found.append(name)
        elif name == "memory_scoring.py":
            txt = read_repo_text(repo, branch, remote_ok, "scripts/memory_scoring.py") or ""
            if "project-agent-factory/framework/scripts/memory_scoring.py" not in txt:
                found.append(name)
    return found


def demotion_candidates(repo: Path, branch: str, remote_ok: bool) -> list[dict]:
    """Find always-on rules carrying `enforced-by:` that can be demoted out of L1 / hot-lessons."""
    hits: list[dict] = []
    claude_txt = read_repo_text(repo, branch, remote_ok, "CLAUDE.md")
    if claude_txt:
        m = HOT_LESSONS_RE.search(claude_txt)
        if m:
            prefix_lines = claude_txt[: m.start(1)].count("\n")
            for offset, line in enumerate(m.group(1).splitlines(), 1):
                if ENFORCED_BY_RE.search(line):
                    hits.append(
                        {
                            "file": "CLAUDE.md",
                            "line": prefix_lines + offset,
                            "snippet": line.strip()[:120],
                        }
                    )
    if is_factory(repo):
        for rel in ("profiles/personal.md", "profiles/engineering.md"):
            prof_txt = read_repo_text(repo, branch, remote_ok, rel)
            if not prof_txt:
                continue
            for idx, line in enumerate(prof_txt.splitlines(), 1):
                if ENFORCED_BY_RE.search(line):
                    hits.append(
                        {
                            "file": rel,
                            "line": idx,
                            "snippet": line.strip()[:120],
                        }
                    )
    return hits


def inspect_host_drift(
    repo: Path,
    home_dir: Path,
    outbox_dir: Path,
    *,
    timeout: float = 30.0,
) -> dict | None:
    """Check dual-harness sync drift and offline lesson outbox depth when surveying project-agent-factory."""
    sync_script = repo / "framework" / "harness" / "sync_harnesses.py"
    core_md = repo / "CORE.md"
    if repo.name != "project-agent-factory" or not sync_script.is_file() or not core_md.is_file():
        return None
    harness_error: str | None = None
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(sync_script),
                "--factory-root",
                str(repo),
                "--home",
                str(home_dir),
                "--check",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        harness_in_sync = False
        drifted = []
        harness_error = f"sync_harnesses check failed: {exc}"
    else:
        harness_in_sync = proc.returncode == 0
        drifted = [
            line.strip().lstrip("- ").strip()
            for line in (proc.stdout + "\n" + proc.stderr).splitlines()
            if line.strip().startswith("- ")
        ]
    resolved_ob = outbox_dir.expanduser().resolve()
    pending = len(list(resolved_ob.glob("*.json"))) if resolved_ob.is_dir() else 0
    q_dir = resolved_ob / "quarantine"
    quarantined = len(list(q_dir.glob("*.json"))) if q_dir.is_dir() else 0
    return {
        "harness_in_sync": harness_in_sync,
        "harness_drifted": drifted,
        "harness_error": harness_error,
        "outbox_pending": pending,
        "outbox_quarantined": quarantined,
    }


def dream_state(repo: Path, branch: str, remote_ok: bool) -> dict:
    """Days since the newest dream log, and how much of that this host can actually see.

    Visibility is part of the answer. Several repositories gitignore `logs/`, so their dream
    history exists only on the machine that produced it and a survey from anywhere else can
    say nothing about them.
    """
    if not runs_dream_pipeline(repo, branch, remote_ok):
        return {"runs_dream": False, "visibility": "n/a", "days": None, "cadence": None}

    declared = declared_dream_cadence(repo, branch, remote_ok)
    cadence = declared or DEFAULT_DREAM_CADENCE_HOURS
    newest: date | None = None
    visibility = "unknown"

    if remote_ok:
        ok, listing = git_ok(repo, "ls-tree", "-r", "--name-only", f"origin/{branch}", "logs/")
        if ok:
            dates = sorted(
                d
                for line in listing.splitlines()
                if (m := re.search(r"logs/dream-(\d{4}-\d{2}-\d{2})", line))
                and (d := parse_iso_date(m.group(1))) is not None
            )
            if dates:
                newest = dates[-1]
                visibility = "remote"

    if newest is None:
        local = sorted((repo / "logs").glob("dream-*")) if (repo / "logs").is_dir() else []
        local_dates = sorted(
            d
            for p in local
            if (m := re.search(r"dream-(\d{4}-\d{2}-\d{2})", p.name))
            and (d := parse_iso_date(m.group(1))) is not None
        )
        if local_dates:
            newest = local_dates[-1]
            # Present only on disk means this is the producing host, or a copy of it. Either
            # way the number cannot be confirmed from anywhere else.
            visibility = "local-only"

    days = (date.today() - newest).days if newest else None
    return {
        "runs_dream": True,
        "visibility": visibility,
        "days": days,
        "cadence": cadence,
        "declared_cadence": declared is not None,
    }


def clone_divergence(repo: Path, branch: str, remote_ok: bool) -> dict:
    status_ok, status = git_ok(repo, "status", "--porcelain")
    dirty = len([line for line in status.splitlines() if line]) if status_ok else None
    behind: int | None = None
    if remote_ok:
        ok, counts = git_ok(
            repo, "rev-list", "--count", f"HEAD..origin/{branch}"
        )
        if ok and counts.strip().isdigit():
            behind = int(counts.strip())
    return {"behind": behind, "dirty": dirty}


def is_factory(repo: Path) -> bool:
    manifest = repo / ".agent-factory" / "manifest.json"
    if not manifest.is_file():
        return False
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    return isinstance(data, dict) and "factory" in data


UNREACHABLE_BACKLOG = {"reachable": False, "count": None, "oldest_days": None}


def lesson_backlog(repo: Path) -> dict:
    """Open `lesson/*` pull requests queued against a factory repository.

    Producers emit these continuously; a consumer runs weekly. The depth and the age of the
    oldest are the two numbers that say whether the consumer is keeping up, and they used to
    be visible to nobody.

    Every way this can fail returns `reachable: False` rather than raising. A missing `gh` on
    launchd's PATH or a stalled network must cost this one column, not the whole survey.
    """
    try:
        proc = subprocess.run(
            ["gh", "pr", "list", "--state", "open", "--limit", "200",
             "--json", "number,headRefName,createdAt"],
            cwd=repo, capture_output=True, text=True, timeout=60,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return dict(UNREACHABLE_BACKLOG)
    if proc.returncode != 0:
        return dict(UNREACHABLE_BACKLOG)
    try:
        prs = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return dict(UNREACHABLE_BACKLOG)
    if not isinstance(prs, list):
        return dict(UNREACHABLE_BACKLOG)
    lessons = [
        p for p in prs
        if isinstance(p, dict) and str(p.get("headRefName", "")).startswith("lesson/")
    ]
    oldest = None
    for pr in lessons:
        created = parse_iso_date(str(pr.get("createdAt", ""))[:10])
        if created is None:
            continue
        age = (date.today() - created).days
        oldest = age if oldest is None else max(oldest, age)
    return {"reachable": True, "count": len(lessons), "oldest_days": oldest}


def default_branch(repo: Path, contract: dict) -> str:
    declared = contract.get("default_branch")
    if declared:
        return declared
    for candidate in ("main", "master"):
        if git(repo, "rev-parse", "--verify", f"origin/{candidate}").strip():
            return candidate
    return "main"


def survey(
    repo: Path,
    fetch: bool = True,
    *,
    home_dir: Path | None = None,
    outbox_dir: Path | None = None,
    host_drift_timeout: float = 30.0,
) -> dict:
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
    remote_ok = fetch_origin(repo, branch) if fetch else False
    dream = dream_state(repo, branch, remote_ok)
    clone = clone_divergence(repo, branch, remote_ok)
    # The backlog is read over the network, so `--no-fetch` must suppress it too. A flag
    # documented as "skip network" that still issues `gh pr list` is a lie about the run.
    lessons = lesson_backlog(repo) if (fetch and is_factory(repo)) else None
    profile_state = profile_declaration(repo, branch, remote_ok)
    legacy_scripts = legacy_script_copies(repo, branch, remote_ok)
    demotions = demotion_candidates(repo, branch, remote_ok)
    host_drift = inspect_host_drift(
        repo,
        home_dir or Path.home(),
        outbox_dir or DEFAULT_OUTBOX_DIR,
        timeout=host_drift_timeout,
    )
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

    if dream["runs_dream"]:
        limit = max(2 * dream["cadence"] + 12, DREAM_STALE_FLOOR_HOURS) / 24
        if dream["days"] is None:
            flags.append("runs a dream pipeline and no dream log is visible from this host")
        elif dream["days"] > limit:
            seen = "on its remote" if dream["visibility"] == "remote" else "on this host only"
            flags.append(
                f"last dream log is {dream['days']} days old ({seen}), "
                f"past the {limit:.1f}-day limit for its {dream['cadence']}h cadence"
            )

    if clone["behind"] is not None and clone["behind"] > CLONE_BEHIND_ALERT:
        flags.append(
            f"local checkout is {clone['behind']:,} commits behind origin/{branch}, "
            "so anything measured from its working tree is unreliable"
        )
    if clone["dirty"] is not None and clone["dirty"] > CLONE_DIRTY_ALERT:
        flags.append(f"{clone['dirty']} uncommitted changes in the working tree")

    if lessons is not None:
        if not lessons["reachable"]:
            flags.append("factory repository whose pull requests could not be read")
        elif lessons["count"] and (
            lessons["count"] > LESSON_PR_COUNT_ALERT
            or (lessons["oldest_days"] or 0) > LESSON_PR_AGE_ALERT_DAYS
        ):
            # Every `createdAt` can be missing or malformed while the count still trips the
            # depth threshold, and "oldest None days" reads as a bug in the report rather
            # than as a backlog worth draining.
            oldest = lessons["oldest_days"]
            age = f"oldest {oldest} days" if oldest is not None else "oldest age unreadable"
            flags.append(
                f"{lessons['count']} lesson pull requests waiting, {age}"
                " — the consolidator is not keeping up"
            )

    anti_drift: list[str] = []
    if profile_state["missing_profile"]:
        anti_drift.append(
            ".agent-factory/instance.json is missing valid 'profile' ('personal' or 'engineering')"
        )
    if legacy_scripts:
        anti_drift.append(
            f"{len(legacy_scripts)} copied legacy script(s) under scripts/: "
            + ", ".join(legacy_scripts)
        )
    if demotions:
        msg = f"{len(demotions)} always-on rule(s) carrying 'enforced-by:' are demotion candidates"
        flags.append(msg)
        anti_drift.append(msg)
    if host_drift is not None:
        if host_drift.get("harness_error"):
            msg = f"dual-harness sync check failed ({host_drift['harness_error']})"
            flags.append(msg)
            anti_drift.append(msg)
        elif not host_drift["harness_in_sync"]:
            msg = "dual-harness bootstrap drifted from project-agent-factory; run `paf sync`"
            flags.append(msg)
            anti_drift.append(msg)
        if host_drift["outbox_pending"] > 0:
            msg = (
                f"{host_drift['outbox_pending']} pending offline lesson(s) in outbox; "
                "run `paf propose-lesson --flush-outbox`"
            )
            flags.append(msg)
            anti_drift.append(msg)
        if host_drift["outbox_quarantined"] > 0:
            msg = f"{host_drift['outbox_quarantined']} quarantined offline lesson(s) in outbox/quarantine"
            flags.append(msg)
            anti_drift.append(msg)

    return {
        "repo": repo.name,
        "bootstrap_bytes": total,
        "ceiling_bytes": ceiling,
        "declared": declared,
        "gated": gated,
        "tracked_files": tracked,
        "merged_branches": len(merged),
        "worktrees": worktrees,
        "remote_read": remote_ok,
        "dream": dream,
        "clone": clone,
        "lessons": lessons,
        "profile_state": profile_state,
        "legacy_scripts": legacy_scripts,
        "demotion_candidates": demotions,
        "host_drift": host_drift,
        "anti_drift": anti_drift,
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


def collect(
    root: Path,
    fetch: bool = True,
    *,
    home_dir: Path | None = None,
    outbox_dir: Path | None = None,
    host_drift_timeout: float = 30.0,
) -> list[dict]:
    rows = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.lower() in HARD_EXCLUDE:
            continue
        if not is_repository_root(child):
            continue
        rows.append(
            survey(
                child,
                fetch=fetch,
                home_dir=home_dir,
                outbox_dir=outbox_dir,
                host_drift_timeout=host_drift_timeout,
            )
        )
    return rows


def dream_cell(row: dict) -> str:
    dream = row["dream"]
    if not dream["runs_dream"]:
        return "-"
    if dream["days"] is None:
        return "unknown"
    suffix = "" if dream["visibility"] == "remote" else " (local)"
    return f"{dream['days']}d{suffix}"


def render(rows: list[dict]) -> str:
    flagged = [r for r in rows if r["flags"]]
    unreadable = [r for r in rows if not r["remote_read"]]
    lines = [
        f"# Fleet health report — {date.today().isoformat()}",
        "",
        f"{len(rows)} repositories surveyed, {len(flagged)} flagged. "
        "`mind-state` is excluded by its hard boundary.",
        "",
        "| repo | session-start | ceiling | gated | tracked | merged branches | last dream | behind |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in sorted(rows, key=lambda x: -x["bootstrap_bytes"]):
        ceiling = f"{r['ceiling_bytes']:,}" if r["ceiling_bytes"] else "none"
        behind = "?" if r["clone"]["behind"] is None else f"{r['clone']['behind']:,}"
        lines.append(
            f"| `{r['repo']}` | {r['bootstrap_bytes']:,} B | {ceiling} | "
            f"{'yes' if r['gated'] else 'no'} | {r['tracked_files']} | {r['merged_branches']} | "
            f"{dream_cell(r)} | {behind} |"
        )

    if unreadable:
        lines += [
            "",
            f"{len(unreadable)} repositories could not be read from their remote, so their "
            "dream recency and divergence columns describe this machine only: "
            + ", ".join(f"`{r['repo']}`" for r in unreadable)
            + ".",
        ]

    if flagged:
        lines += ["", "## Flagged", ""]
        for r in flagged:
            lines.append(f"- **{r['repo']}**")
            for flag in r["flags"]:
                lines.append(f"  - {flag}")
    else:
        lines += ["", "Nothing flagged this week."]

    drift_rows = [r for r in rows if r.get("anti_drift")]
    if drift_rows:
        lines += ["", "## Anti-drift & rule-demotion audit", ""]
        for r in drift_rows:
            lines.append(f"- **{r['repo']}**")
            for note in r["anti_drift"]:
                lines.append(f"  - {note}")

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


def notify(rows: list[dict], env_file: Path | None, api_base: str) -> bool | None:
    """Push if anything is flagged, and report what actually happened.

    The return value feeds the heartbeat, so it has to distinguish three outcomes: True for a
    confirmed delivery, False for a failure, rejection or missing credentials, and None for a
    quiet week where nothing was sent. Collapsing those is how a heartbeat ends up recording
    a healthy push through the exact network outage it exists to surface.
    """
    flagged = [r for r in rows if r["flags"]]
    if not flagged:
        print("notify: nothing flagged, no message sent")
        return None

    if env_file and env_file.is_file():
        load_env_file(env_file)

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_USER_ID")
    if not token or not chat:
        print("notify: skipped (no credentials)")
        return False

    body = [f"Fleet health report {date.today().isoformat()} — {len(flagged)} flagged"]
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
        return False
    print("notify: pushed" if ok else "notify: Telegram rejected the message")
    return ok


def write_heartbeat(path: str, **fields: object) -> None:
    """Record that this run happened, for a witness outside launchd and Telegram.

    When the job dies on a machine that woke with no network, nothing reports it: the push
    is best effort and the logs are only read when someone suspects a problem. An
    interactive session reading this file's age is the one observer independent of both.
    """
    target = Path(path).expanduser()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {"ran_at": dt.datetime.now(dt.timezone.utc).isoformat(), **fields}, indent=2
            ),
            encoding="utf-8",
        )
    except OSError as exc:  # noqa: BLE001 - the report is the product; the heartbeat is not
        # stderr, not stdout: under `--json` the report *is* stdout, and a note about an
        # unwritable heartbeat mixed into it makes the whole run unparseable downstream.
        print(f"heartbeat: could not write {target} ({exc})", file=sys.stderr)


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
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="skip the per-repository fetch; remote-derived columns then read unknown",
    )
    parser.add_argument(
        "--heartbeat",
        default=str(HEARTBEAT),
        help="state file an interactive session reads to notice this job stopped running",
    )
    parser.add_argument(
        "--min-repos",
        type=int,
        default=MIN_SURVEYED_REPOS,
        help="fail rather than report a clean fleet when fewer than this were surveyed",
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=Path.home(),
        help="home directory for dual-harness sync drift check",
    )
    parser.add_argument(
        "--outbox-dir",
        type=Path,
        default=DEFAULT_OUTBOX_DIR,
        help="offline lesson outbox directory to inspect for pending items",
    )
    parser.add_argument(
        "--host-drift-timeout",
        type=float,
        default=30.0,
        help=argparse.SUPPRESS,
    )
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
        # Same reason as the empty-root branch below: a wrong or unmounted --root must not
        # leave last week's `vacuous: false` heartbeat on disk for a session to read as
        # proof that the last run was fine.
        write_heartbeat(args.heartbeat, repos_checked=0, vacuous=True)
        return 1

    rows = collect(
        root,
        fetch=not args.no_fetch,
        home_dir=args.home.expanduser().resolve(),
        outbox_dir=args.outbox_dir.expanduser().resolve(),
        host_drift_timeout=args.host_drift_timeout,
    )
    if not rows:
        print(f"FAIL: no git repositories found under {root}")
        # Without this the previous week's `vacuous: false` heartbeat stays on disk and a
        # session reading it concludes the last run was fine.
        write_heartbeat(args.heartbeat, repos_checked=0, vacuous=True)
        return 1

    # A run that surveyed two repositories has usually lost `git` or been pointed at the
    # wrong root, and its empty flag list would otherwise read as a healthy week.
    if len(rows) < args.min_repos:
        print(
            f"FAIL: surveyed only {len(rows)} repositories under {root}, "
            f"expected at least {args.min_repos}"
        )
        write_heartbeat(args.heartbeat, repos_checked=len(rows), vacuous=True)
        return 1

    if args.as_json:
        print(json.dumps(rows, indent=2))
    else:
        report = render(rows)
        print(report, end="")
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")

    pushed: bool | None = None
    if args.notify:
        pushed = notify(rows, env_file, args.api_base)

    write_heartbeat(
        args.heartbeat,
        repos_checked=len(rows),
        flagged=len([r for r in rows if r["flags"]]),
        remote_unreadable=[r["repo"] for r in rows if not r["remote_read"]],
        notify_ok=pushed,
        vacuous=False,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
