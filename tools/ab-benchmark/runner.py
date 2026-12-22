#!/usr/bin/env python3
"""Before-vs-After A/B benchmark runner for child agent repositories.

Runs deterministic ground-truth test cases against isolated detached git worktrees
using either Claude Code (`claude -p`) or Antigravity (`agy -p`) backends, plus
optional offline command suites, and writes JSON results and a Markdown report.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

DEFAULT_SUITE_PATH = Path(__file__).resolve().parent / "suite.json"
DEFAULT_WORKTREE_ROOT = Path("/tmp/paf-ab-bench")
RUN_DIR_PREFIX = "paf-ab-run-"
FORBIDDEN_PATH_SEGMENT = "mind-state"

SCRUB_ENV_EXACT = {
    "AGY_CONVERSATION_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SSE_PORT",
    "CLAUDE_SESSION_ID",
    "PAF_SESSION_ID",
}

ABLATION_PROMPT_PREFIX = (
    "ABLATION MODE (NO TOOLS / NO FILES): Do NOT call any tools, do NOT read any local files "
    "or repositories, and do NOT run any shell or MCP commands. Answer directly from general "
    "knowledge only, concisely in Traditional Chinese."
)

FENCED_BLOCK_RE = re.compile(r"```([^\r\n`]*)\r?\n(.*?)```", re.DOTALL)
TRANSIENT_ERROR_RE = re.compile(
    r"\b(?:403|429|500|502|503|504|529)\b|PERMISSION_DENIED|overloaded|unavailable|"
    r"rate[-_ ]?limit|session[-_ ]?limit|quota",
    re.IGNORECASE,
)


@dataclass
class RunResult:
    case_id: str
    repo: str
    title: str
    kind: str
    arm: str
    sha: str
    backend: str
    model: str
    effort: str
    passed: bool
    failed_assertions: list[str] = field(default_factory=list)
    num_turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    total_input_tokens: int = 0
    total_cost_usd: float | None = None
    duration_ms: int = 0
    exit_code: int = 0
    error: str = ""
    final_text: str = ""


def _assert_safe_repo_path(path: Path) -> None:
    parts = {part.lower() for part in path.resolve().parts}
    if FORBIDDEN_PATH_SEGMENT in parts:
        raise ValueError(f"Refusing to access restricted path: {path}")


def default_repos_root() -> Path:
    env_val = (os.environ.get("PAF_REPOS_ROOT") or "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    return (Path.home() / "personal_project").resolve()


def resolve_repo_path(raw_path: str, repos_root: Path) -> Path:
    """Resolve repo paths supporting `${PAF_REPOS_ROOT}`, relative names, or absolute paths."""
    expanded = raw_path.replace("${PAF_REPOS_ROOT}", str(repos_root))
    cand = Path(expanded).expanduser()
    if not cand.is_absolute():
        cand = repos_root / cand
    resolved = cand.resolve()
    _assert_safe_repo_path(resolved)
    return resolved


def build_clean_env(backend: str, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Scrub nested harness/session env vars and disable native auto-memory."""
    env = dict(os.environ if base_env is None else base_env)
    for key in list(env.keys()):
        upper = key.upper()
        if (
            upper in SCRUB_ENV_EXACT
            or upper.startswith("AGY_")
            or upper.startswith("ANTIGRAVITY_")
        ):
            env.pop(key, None)
        elif backend == "agy" and upper.startswith("ANTHROPIC_"):
            env.pop(key, None)
        elif backend == "claude" and (upper.startswith("GEMINI_") or upper == "GOOGLE_API_KEY"):
            env.pop(key, None)
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _claude_readonly_settings() -> str:
    seg = FORBIDDEN_PATH_SEGMENT
    deny = [f"Read(**/{seg}/**)", f"Grep(**/{seg}/**)", f"Glob(**/{seg}/**)"]
    return json.dumps({"permissions": {"deny": deny}}, separators=(",", ":"))


def extract_fenced_block(text: str, tag: str) -> str | None:
    """Return the first fenced block whose info-string tag matches `tag`, else None."""
    target = tag.strip().lower()
    for info, body in FENCED_BLOCK_RE.findall(text or ""):
        tokens = info.strip().split()
        block_tag = tokens[0].lower() if tokens else ""
        if block_tag == target:
            return body
    return None


def grade_assertions(text: str, assertions: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    """Evaluate deterministic regex assertions against full text or scoped blocks."""
    failures: list[str] = []
    for item in assertions:
        name = str(item.get("name") or "unnamed")
        kind = str(item.get("type") or "")
        pattern = str(item.get("pattern") or "")
        scope = str(item.get("scope") or "full")

        if scope.startswith("block:"):
            tag = scope.split(":", 1)[1]
            target_text = extract_fenced_block(text, tag)
            if target_text is None:
                # Fail closed on missing or wrong-tag block so regex_not_match never passes vacuously.
                failures.append(f"{name}: missing fenced block '{tag}'")
                continue
        else:
            target_text = text

        flags = re.IGNORECASE | re.DOTALL
        matched = re.search(pattern, target_text, flags) is not None
        if kind == "regex_match":
            if not matched:
                failures.append(f"{name}: expected match for /{pattern}/")
        elif kind == "regex_not_match":
            if matched:
                failures.append(f"{name}: forbidden match for /{pattern}/")
        else:
            failures.append(f"{name}: unsupported assertion type '{kind}'")
    return (len(failures) == 0), failures


def validate_suite_discriminative(
    suite: dict[str, Any],
    cases: list[dict[str, Any]] | None = None,
    *,
    require_positive: bool = False,
) -> tuple[bool, list[str], dict[str, int]]:
    """Verify every LLM case rejects its negative_example and accepts its positive_example."""
    target_cases = suite.get("cases", []) if cases is None else cases
    failures: list[str] = []
    llm_cases = 0
    negatives_rejected = 0
    positives_accepted = 0

    for case in target_cases:
        if case.get("kind") != "llm":
            continue
        llm_cases += 1
        cid = str(case.get("id") or "unknown")
        assertions = case.get("assertions") or []

        neg = case.get("negative_example")
        if not isinstance(neg, str) or not neg.strip():
            failures.append(f"{cid}: missing non-empty negative_example")
        else:
            neg_passed, _ = grade_assertions(neg, assertions)
            if neg_passed:
                failures.append(
                    f"{cid}: negative_example unexpectedly passed all assertions (loose regex)"
                )
            else:
                negatives_rejected += 1

        if "positive_example" in case or require_positive:
            pos = case.get("positive_example")
            if not isinstance(pos, str) or not pos.strip():
                failures.append(f"{cid}: missing non-empty positive_example")
            else:
                pos_passed, pos_fails = grade_assertions(pos, assertions)
                if not pos_passed:
                    failures.append(f"{cid}: positive_example failed: {'; '.join(pos_fails)}")
                else:
                    positives_accepted += 1

    stats = {
        "llm_cases": llm_cases,
        "negatives_rejected": negatives_rejected,
        "positives_accepted": positives_accepted,
    }
    return (len(failures) == 0), failures, stats


def parse_claude_json_output(stdout: str) -> dict[str, Any]:
    """Parse `claude -p --output-format json` stdout into normalized metrics."""
    payload: dict[str, Any] | None = None
    raw = stdout.strip()
    if raw:
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                payload = obj
        except json.JSONDecodeError:
            for line in reversed(raw.splitlines()):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    payload = obj
                    break
    if payload is None:
        raise ValueError("Unable to parse JSON object from claude stdout")

    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    inp = int(usage.get("input_tokens") or 0)
    cc = int(usage.get("cache_creation_input_tokens") or 0)
    cr = int(usage.get("cache_read_input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    turns = int(payload.get("num_turns") or 0)
    is_error = bool(payload.get("is_error"))
    api_err = payload.get("api_error_status")
    result_text = str(payload.get("result") or "")
    error_msg = ""
    if is_error or api_err:
        error_msg = f"claude error (status={api_err}): {result_text[:300]}"
    cost_raw = payload.get("total_cost_usd")
    cost_val = float(cost_raw) if cost_raw is not None else None
    return {
        "final_text": result_text,
        "num_turns": turns,
        "tool_calls": max(0, turns - 1),
        "input_tokens": inp,
        "cache_creation_input_tokens": cc,
        "cache_read_input_tokens": cr,
        "output_tokens": out,
        "thinking_tokens": 0,
        "total_input_tokens": inp + cc + cr,
        "total_cost_usd": cost_val,
        "duration_ms": int(payload.get("duration_ms") or 0),
        "error": error_msg,
    }


def parse_agy_stream_output(stdout: str) -> dict[str, Any]:
    """Parse `agy --output-format stream-json` NDJSON into normalized metrics."""
    tool_calls = 0
    response_turns = 0
    deltas: list[str] = []
    result_obj: dict[str, Any] = {}
    step_inp = 0
    step_cr = 0
    step_out = 0
    step_think = 0

    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        event_kind = ev.get("event")
        if event_kind == "step_update":
            su = ev.get("step_update")
            if not isinstance(su, dict):
                continue
            step_type = su.get("step_type")
            state = su.get("state")
            if step_type == "tool" and state == "DONE":
                tool_calls += 1
            elif step_type == "agent_response":
                delta = su.get("text_delta")
                if isinstance(delta, str):
                    deltas.append(delta)
                if state == "DONE":
                    response_turns += 1
                    u = su.get("usage")
                    if isinstance(u, dict):
                        step_inp += int(u.get("input_tokens") or 0)
                        step_cr += int(u.get("cache_read_tokens") or 0)
                        step_out += int(u.get("output_tokens") or 0)
                        step_think += int(u.get("thinking_tokens") or 0)
        elif event_kind == "result":
            res = ev.get("result")
            if isinstance(res, dict):
                result_obj = res
        elif "status" in ev and "response" in ev and not result_obj:
            result_obj = ev

    usage = result_obj.get("usage") if isinstance(result_obj.get("usage"), dict) else {}
    inp = int(usage.get("input_tokens") or step_inp)
    cr = int(usage.get("cache_read_tokens") or step_cr)
    out = int(usage.get("output_tokens") or step_out)
    think = int(usage.get("thinking_tokens") or step_think)
    final_text = str(result_obj.get("response") or "".join(deltas))
    dur_sec = result_obj.get("duration_seconds")
    dur_ms = int(round(float(dur_sec) * 1000)) if dur_sec is not None else 0
    status = str(result_obj.get("status") or "").upper()
    error_msg = ""
    if status and status != "SUCCESS":
        error_msg = f"agy status={status}: {str(result_obj.get('error') or final_text)[:300]}"
    elif not result_obj and not final_text:
        error_msg = "agy produced no result event"

    turns = response_turns or int(result_obj.get("num_turns") or 0)
    return {
        "final_text": final_text,
        "num_turns": turns,
        "tool_calls": tool_calls,
        "input_tokens": inp,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": cr,
        "output_tokens": out,
        "thinking_tokens": think,
        "total_input_tokens": inp + cr,
        "total_cost_usd": None,
        "duration_ms": dur_ms,
        "error": error_msg,
    }


def resolve_git_sha(repo_path: Path, ref: str | list[str]) -> str:
    """Resolve a git ref or the first valid ref from a fallback list."""
    _assert_safe_repo_path(repo_path)
    candidates = [ref] if isinstance(ref, str) else list(ref)
    last_err: Exception | None = None
    for cand in candidates:
        try:
            out = subprocess.check_output(
                ["git", "-C", str(repo_path), "rev-parse", "--verify", f"{cand}^{{commit}}"],
                text=True,
                stderr=subprocess.PIPE,
            )
            return out.strip()
        except subprocess.CalledProcessError as exc:
            last_err = exc
    raise RuntimeError(f"Failed to resolve any ref in {candidates} for {repo_path}: {last_err}")


def prepare_worktrees(
    repos_cfg: dict[str, dict[str, Any]],
    worktree_root: Path,
    selected_repos: set[str] | None = None,
    *,
    repos_root: Path | None = None,
    allow_identical_sha: bool = False,
) -> tuple[dict[tuple[str, str], Path], dict[tuple[str, str], str], list[tuple[Path, Path]], Path]:
    """Create isolated detached worktrees inside a unique per-run subdirectory."""
    eff_repos_root = default_repos_root() if repos_root is None else repos_root
    resolved_plan: list[tuple[str, Path, str, str]] = []
    shas: dict[tuple[str, str], str] = {}

    for repo_name, cfg in repos_cfg.items():
        if selected_repos and repo_name not in selected_repos:
            continue
        repo_path = resolve_repo_path(str(cfg["repo_path"]), eff_repos_root)
        before_sha = resolve_git_sha(repo_path, cfg["before_ref"])
        after_sha = resolve_git_sha(repo_path, cfg["after_ref"])
        if before_sha == after_sha and not allow_identical_sha:
            raise ValueError(
                f"Identical before/after SHA {before_sha[:12]} for repo '{repo_name}'; "
                "refusing false-green run (pass --allow-identical-sha to override)"
            )
        shas[(repo_name, "before")] = before_sha
        shas[(repo_name, "after")] = after_sha
        resolved_plan.append((repo_name, repo_path, before_sha, after_sha))

    worktree_root.mkdir(parents=True, exist_ok=True)
    run_root = Path(tempfile.mkdtemp(prefix=RUN_DIR_PREFIX, dir=str(worktree_root)))
    paths: dict[tuple[str, str], Path] = {}
    created: list[tuple[Path, Path]] = []

    try:
        for repo_name, repo_path, before_sha, after_sha in resolved_plan:
            for arm, sha in (("before", before_sha), ("after", after_sha)):
                wt_path = run_root / f"{repo_name}-{arm}"
                subprocess.check_call(
                    ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(wt_path), sha],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                paths[(repo_name, arm)] = wt_path
                created.append((repo_path, wt_path))
    except Exception:
        cleanup_worktrees(created, run_root)
        raise
    return paths, shas, created, run_root


def cleanup_worktrees(created: list[tuple[Path, Path]], run_root: Path) -> None:
    """Remove only the worktrees and per-run subdirectory created for this run."""
    touched_repos: list[Path] = []
    for repo_path, wt_path in reversed(created):
        if repo_path not in touched_repos:
            touched_repos.append(repo_path)
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt_path)],
            capture_output=True,
            text=True,
            check=False,
        )
    if run_root.exists() and run_root.name.startswith(RUN_DIR_PREFIX):
        shutil.rmtree(run_root, ignore_errors=True)
    for repo_path in touched_repos:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "prune"],
            capture_output=True,
            text=True,
            check=False,
        )


def run_llm_case(
    *,
    case: dict[str, Any],
    prompt_prefix: str,
    arm: str,
    sha: str,
    worktree: Path,
    backend: str,
    model: str,
    effort: str,
    timeout_sec: int,
    binary: str,
    retry_delay_sec: float = 5.0,
) -> RunResult:
    """Execute one LLM benchmark case inside an isolated detached worktree."""
    full_prompt = f"{prompt_prefix}\n\n{case['prompt']}" if prompt_prefix.strip() else str(case["prompt"])
    env = build_clean_env(backend)

    if backend == "claude":
        # --strict-mcp-config + empty --mcp-config prevents loading unrelated user MCP tool schemas.
        is_ablation = arm == "ablation"
        cmd = [
            binary,
            "-p",
            "--model",
            model,
            "--effort",
            effort,
            "--output-format",
            "json",
            "--setting-sources",
            "user",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--tools",
            "" if is_ablation else "Read,Glob,Grep",
        ]
        if not is_ablation:
            cmd.extend(["--allowedTools", "Read,Glob,Grep"])
        cmd.extend([
            "--permission-mode",
            "dontAsk",
            "--settings",
            _claude_readonly_settings(),
            "--no-session-persistence",
            full_prompt,
        ])
    elif backend == "agy":
        cmd = [
            binary,
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--sandbox",
            "--model",
            model,
        ]
        if effort:
            cmd.extend(["--effort", effort])
        cmd.append(f"-p={full_prompt}")
    else:
        raise ValueError(f"Unsupported backend: {backend}")

    started = time.monotonic()
    proc: subprocess.CompletedProcess[str] | None = None
    parsed: dict[str, Any] | None = None
    err = ""

    for attempt in range(2):
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(worktree),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired:
            wall_ms = int(round((time.monotonic() - started) * 1000))
            return RunResult(
                case_id=case["id"],
                repo=case["repo"],
                title=case["title"],
                kind="llm",
                arm=arm,
                sha=sha[:8],
                backend=backend,
                model=model,
                effort=effort,
                passed=False,
                failed_assertions=[f"timeout after {timeout_sec}s"],
                duration_ms=wall_ms,
                exit_code=-1,
                error=f"timeout after {timeout_sec}s",
            )

        try:
            parsed = (
                parse_claude_json_output(proc.stdout)
                if backend == "claude"
                else parse_agy_stream_output(proc.stdout)
            )
        except Exception as exc:
            err = f"parse failure (exit={proc.returncode}): {exc}; stderr={proc.stderr[:240]}"
            parsed = None
            if attempt == 0 and TRANSIENT_ERROR_RE.search(f"{err}\n{proc.stderr}"):
                if retry_delay_sec > 0:
                    time.sleep(retry_delay_sec)
                continue
            break

        err = parsed["error"]
        if proc.returncode != 0 and not err:
            err = f"{backend} exited {proc.returncode}: {proc.stderr[:240]}"
        if err and attempt == 0 and TRANSIENT_ERROR_RE.search(err):
            if retry_delay_sec > 0:
                time.sleep(retry_delay_sec)
            continue
        break

    wall_ms = int(round((time.monotonic() - started) * 1000))
    assert proc is not None
    if parsed is None:
        return RunResult(
            case_id=case["id"],
            repo=case["repo"],
            title=case["title"],
            kind="llm",
            arm=arm,
            sha=sha[:8],
            backend=backend,
            model=model,
            effort=effort,
            passed=False,
            failed_assertions=[err],
            duration_ms=wall_ms,
            exit_code=proc.returncode,
            error=err,
            final_text=proc.stdout[:1000],
        )

    if err:
        passed, failed = False, [err]
    else:
        passed, failed = grade_assertions(parsed["final_text"], case["assertions"])

    return RunResult(
        case_id=case["id"],
        repo=case["repo"],
        title=case["title"],
        kind="llm",
        arm=arm,
        sha=sha[:8],
        backend=backend,
        model=model,
        effort=effort,
        passed=passed,
        failed_assertions=failed,
        num_turns=parsed["num_turns"],
        tool_calls=parsed["tool_calls"],
        input_tokens=parsed["input_tokens"],
        cache_creation_input_tokens=parsed["cache_creation_input_tokens"],
        cache_read_input_tokens=parsed["cache_read_input_tokens"],
        output_tokens=parsed["output_tokens"],
        thinking_tokens=parsed["thinking_tokens"],
        total_input_tokens=parsed["total_input_tokens"],
        total_cost_usd=parsed["total_cost_usd"],
        duration_ms=parsed["duration_ms"] or wall_ms,
        exit_code=proc.returncode,
        error=err,
        final_text=parsed["final_text"],
    )


def run_command_case(
    *,
    case: dict[str, Any],
    repo_path: Path,
    arm: str,
    sha: str,
    worktree: Path,
    timeout_sec: int,
) -> RunResult:
    """Execute deterministic offline command verification inside an isolated worktree."""
    py_bin = sys.executable
    if case.get("python_venv_from_repo"):
        cand = repo_path / ".venv" / "bin" / "python"
        if cand.exists():
            py_bin = str(cand)

    env = build_clean_env("command")
    env["PYTHONPATH"] = str(worktree)
    started = time.monotonic()
    outputs: list[str] = []
    exit_code = 0
    error = ""

    for raw_cmd in case["commands"]:
        cmd = [part.replace("{python}", py_bin) for part in raw_cmd]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(worktree),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired:
            exit_code = -1
            error = f"command timed out after {timeout_sec}s: {' '.join(cmd)}"
            break
        outputs.append(proc.stdout)
        if proc.stderr:
            outputs.append(proc.stderr)
        if proc.returncode != 0:
            exit_code = proc.returncode
            error = f"command exited {proc.returncode}: {' '.join(cmd)}"
            break

    wall_ms = int(round((time.monotonic() - started) * 1000))
    combined = "\n".join(outputs).strip()
    if error:
        passed, failed = False, [error]
    else:
        passed, failed = grade_assertions(combined, case["assertions"])

    return RunResult(
        case_id=case["id"],
        repo=case["repo"],
        title=case["title"],
        kind="command",
        arm=arm,
        sha=sha[:8],
        backend="offline-command",
        model="deterministic",
        effort="n/a",
        passed=passed,
        failed_assertions=failed,
        num_turns=0,
        tool_calls=len(case["commands"]),
        total_cost_usd=0.0,
        duration_ms=wall_ms,
        exit_code=exit_code,
        error=error,
        final_text=combined,
    )


def _avg(values: list[float | int]) -> float:
    return (sum(values) / len(values)) if values else 0.0


def _median(values: list[float | int]) -> float:
    return float(statistics.median(values)) if values else 0.0


def summarize_results(
    results: list[RunResult],
    *,
    allow_both_failed: bool = False,
) -> dict[str, Any]:
    """Compute per-repo/overall metrics, regressions, execution errors, and fail-closed gate verdict."""
    by_pair: dict[str, dict[str, RunResult]] = {}
    repos_order: list[str] = []
    ablation_runs: list[RunResult] = []
    for res in results:
        if res.arm == "ablation":
            ablation_runs.append(res)
            continue
        by_pair.setdefault(res.case_id, {})[res.arm] = res
        if res.repo not in repos_order:
            repos_order.append(res.repo)

    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    both_failed: list[dict[str, Any]] = []
    missing_arms: list[dict[str, Any]] = []
    for case_id, pair in by_pair.items():
        bef = pair.get("before")
        aft = pair.get("after")
        if bef is None or aft is None:
            present = bef or aft
            missing_arms.append({
                "case_id": case_id,
                "repo": present.repo if present else "",
                "missing_arm": "before" if bef is None else "after",
            })
            continue
        if bef.passed and not aft.passed:
            regressions.append({
                "case_id": case_id,
                "repo": aft.repo,
                "title": aft.title,
                "failed_assertions": aft.failed_assertions,
                "error": aft.error,
            })
        elif not bef.passed and aft.passed:
            improvements.append({
                "case_id": case_id,
                "repo": aft.repo,
                "title": aft.title,
                "before_failed_assertions": bef.failed_assertions,
            })
        elif not bef.passed and not aft.passed:
            both_failed.append({
                "case_id": case_id,
                "repo": aft.repo,
                "title": aft.title,
                "before_failed_assertions": bef.failed_assertions,
                "after_failed_assertions": aft.failed_assertions,
                "before_error": bef.error,
                "after_error": aft.error,
            })

    def _agg_arm(items: list[RunResult]) -> dict[str, Any]:
        total = len(items)
        passed = sum(1 for r in items if r.passed)
        errors_cnt = sum(1 for r in items if bool(r.error))
        llm_items = [r for r in items if r.kind == "llm"]
        costs = [r.total_cost_usd for r in llm_items if r.total_cost_usd is not None]
        return {
            "cases": total,
            "llm_cases": len(llm_items),
            "passed": passed,
            "errors": errors_cnt,
            "pass_rate": round(passed / total, 4) if total else 0.0,
            "avg_turns": round(_avg([r.num_turns for r in llm_items]), 2),
            "avg_tool_calls": round(_avg([r.tool_calls for r in llm_items]), 2),
            "avg_input_tokens": round(_avg([r.input_tokens for r in llm_items]), 1),
            "avg_cache_tokens": round(
                _avg([r.cache_creation_input_tokens + r.cache_read_input_tokens for r in llm_items]),
                1,
            ),
            "avg_total_input_tokens": round(_avg([r.total_input_tokens for r in llm_items]), 1),
            "avg_output_tokens": round(_avg([r.output_tokens for r in llm_items]), 1),
            "avg_cost_usd": round(_avg(costs), 5) if costs else None,
            "median_latency_ms": int(round(_median([r.duration_ms for r in llm_items]))),
            "avg_latency_ms": int(round(_avg([r.duration_ms for r in llm_items]))),
        }

    per_repo: dict[str, Any] = {}
    for repo in repos_order:
        bef_items = [r for r in results if r.repo == repo and r.arm == "before"]
        aft_items = [r for r in results if r.repo == repo and r.arm == "after"]
        per_repo[repo] = {
            "before_sha": bef_items[0].sha if bef_items else "",
            "after_sha": aft_items[0].sha if aft_items else "",
            "before": _agg_arm(bef_items),
            "after": _agg_arm(aft_items),
            "regressions": sum(1 for x in regressions if x["repo"] == repo),
            "improvements": sum(1 for x in improvements if x["repo"] == repo),
            "both_failed": sum(1 for x in both_failed if x["repo"] == repo),
        }

    bef_all = _agg_arm([r for r in results if r.arm == "before"])
    aft_all = _agg_arm([r for r in results if r.arm == "after"])
    total_cases = len(by_pair)
    gate_reasons: list[str] = []
    if total_cases == 0:
        gate_reasons.append("zero cases executed")
    if missing_arms:
        gate_reasons.append(f"{len(missing_arms)} case(s) missing an arm")
    if regressions:
        gate_reasons.append(f"{len(regressions)} regression(s)")
    if bef_all["errors"] > 0 or aft_all["errors"] > 0:
        gate_reasons.append(f"execution errors (before={bef_all['errors']}, after={aft_all['errors']})")
    if both_failed and not allow_both_failed:
        gate_reasons.append(f"{len(both_failed)} case(s) failed in both arms")
    if total_cases > 0 and (bef_all["passed"] == 0 or aft_all["passed"] == 0):
        gate_reasons.append(
            f"zero passing cases (before={bef_all['passed']}, after={aft_all['passed']})"
        )

    gate = {
        "passed": len(gate_reasons) == 0,
        "reasons": gate_reasons,
        "total_cases": total_cases,
        "before_passed": bef_all["passed"],
        "after_passed": aft_all["passed"],
        "before_errors": bef_all["errors"],
        "after_errors": aft_all["errors"],
        "both_failed_count": len(both_failed),
        "missing_arms_count": len(missing_arms),
    }

    overall = {
        "before": bef_all,
        "after": aft_all,
        "regressions": len(regressions),
        "improvements": len(improvements),
        "both_failed": len(both_failed),
        "missing_arms": len(missing_arms),
    }
    ablation_summary: dict[str, Any] | None = None
    if ablation_runs:
        leaked = [r.case_id for r in ablation_runs if r.passed and r.tool_calls == 0]
        contaminated = [r.case_id for r in ablation_runs if r.tool_calls > 0]
        ablation_summary = {
            "cases": len(ablation_runs),
            "passed": len(leaked),
            "rejected": sum(1 for r in ablation_runs if not r.passed and not r.error and r.tool_calls == 0),
            "contaminated": len(contaminated),
            "errors": sum(1 for r in ablation_runs if bool(r.error)),
            "leaked_case_ids": leaked,
            "contaminated_case_ids": contaminated,
        }

    return {
        "gate": gate,
        "overall": overall,
        "per_repo": per_repo,
        "regressions": regressions,
        "improvements": improvements,
        "both_failed": both_failed,
        "missing_arms": missing_arms,
        "ablation": ablation_summary,
    }


def _pct_delta(before: float, after: float) -> str:
    if before == 0:
        return "n/a"
    delta = ((after - before) / before) * 100.0
    sign = "+" if delta > 0 else ""
    return f"{sign}{delta:.1f}%"


def _fmt_cost(val: float | None) -> str:
    return "n/a" if val is None else f"${val:.4f}"


def render_markdown_report(payload: dict[str, Any]) -> str:
    """Render a concise Before-vs-After Markdown report with fail-closed gate status."""
    meta = payload["meta"]
    summary = payload["summary"]
    gate = summary["gate"]
    regressions = summary["regressions"]
    improvements = summary["improvements"]
    both_failed = summary.get("both_failed") or []

    lines: list[str] = [
        "# Before vs After A/B Benchmark Report",
        "",
        f"- **Generated (UTC)**: `{meta['generated_at']}`",
        f"- **Backend / Model**: `{meta['backend']}` / `{meta['model']}` (effort: `{meta['effort'] or 'default'}`)",
        f"- **Workers**: `{meta['workers']}` | **Total Cases**: `{meta['case_count']}` ({meta['run_count']} runs)",
    ]
    if meta.get("note"):
        lines.append(f"- **Execution Note**: {meta['note']}")
    lines.append("")

    if gate["passed"]:
        lines.extend([
            "## Regression Gate: PASS (0 Regressions)",
            "",
            f"All gate checks passed (`before={gate['before_passed']}/{gate['total_cases']}`, "
            f"`after={gate['after_passed']}/{gate['total_cases']}`, 0 execution errors, 0 regressions).",
            "",
        ])
    else:
        reason_str = "; ".join(gate["reasons"])
        lines.extend([
            f"## Regression Gate: FAIL ({reason_str})",
            "",
        ])
        if regressions:
            lines.append("### Regressions (BEFORE=PASS -> AFTER=FAIL)")
            for reg in regressions:
                lines.append(f"- **`{reg['case_id']}`** (`{reg['repo']}` — {reg['title']})")
                for reason in reg["failed_assertions"]:
                    lines.append(f"  - Failed: `{reason}`")
                if reg["error"]:
                    lines.append(f"  - Error: `{reg['error']}`")
            lines.append("")
        if both_failed:
            lines.append("### Failed in Both Arms (BEFORE=FAIL & AFTER=FAIL)")
            for bf in both_failed:
                lines.append(f"- **`{bf['case_id']}`** (`{bf['repo']}` — {bf['title']})")
                if bf.get("before_error") or bf.get("after_error"):
                    lines.append(f"  - Errors: before=`{bf.get('before_error')}`, after=`{bf.get('after_error')}`")
                elif bf.get("after_failed_assertions"):
                    lines.append(f"  - After failed: `{'; '.join(bf['after_failed_assertions'])}`")
            lines.append("")

    if improvements:
        lines.extend(["## Improvements (BEFORE=FAIL -> AFTER=PASS)", ""])
        for imp in improvements:
            lines.append(f"- **`{imp['case_id']}`** (`{imp['repo']}` — {imp['title']})")
            for reason in imp["before_failed_assertions"]:
                lines.append(f"  - Previously failed: `{reason}`")
        lines.append("")

    ablation = summary.get("ablation")
    if ablation:
        lines.extend([
            "## Ablation Discriminative Check (No Repo Context)",
            "",
            f"- Bare-model runs without repo files: `{ablation['rejected']}/{ablation['cases']}` rejected, "
            f"`{ablation['passed']}` leaked, `{ablation.get('contaminated', 0)}` tool-contaminated, "
            f"`{ablation['errors']}` errors.",
        ])
        if ablation["leaked_case_ids"]:
            lines.append(f"- Leaked cases (passed without repo context): `{', '.join(ablation['leaked_case_ids'])}`")
        if ablation.get("contaminated_case_ids"):
            lines.append(
                f"- Tool-contaminated ablation runs (invoked tools): `{', '.join(ablation['contaminated_case_ids'])}`"
            )
        lines.append("")

    lines.extend([
        "## Per-Repo & Overall Summary",
        "",
        "LLM averages (Turns, Tool Calls, Input+Cache Tokens, Cost, Median Latency) are computed over LLM cases only; for `--backend claude` JSON output, Tool Calls is a turn-derived lower bound (`max(0, turns - 1)`).",
        "",
        "| Repo (Before -> After SHA) | Pass Rate (B -> A) | Regressions | Avg Turns (B -> A) | Avg Tools (B -> A) | Avg Input+Cache Tok (B -> A, Delta) | Avg Cost (B -> A) | Median Latency (B -> A, Delta) |",
        "|---|---|---|---|---|---|---|---|",
    ])

    for repo, info in summary["per_repo"].items():
        b, a = info["before"], info["after"]
        tok_delta = _pct_delta(b["avg_total_input_tokens"], a["avg_total_input_tokens"])
        lat_delta = _pct_delta(b["median_latency_ms"], a["median_latency_ms"])
        lines.append(
            f"| `{repo}` (`{info['before_sha']}` -> `{info['after_sha']}`) "
            f"| {b['passed']}/{b['cases']} -> {a['passed']}/{a['cases']} "
            f"| {info['regressions']} "
            f"| {b['avg_turns']:.2f} -> {a['avg_turns']:.2f} "
            f"| {b['avg_tool_calls']:.2f} -> {a['avg_tool_calls']:.2f} "
            f"| {b['avg_total_input_tokens']:,.0f} -> {a['avg_total_input_tokens']:,.0f} ({tok_delta}) "
            f"| {_fmt_cost(b['avg_cost_usd'])} -> {_fmt_cost(a['avg_cost_usd'])} "
            f"| {b['median_latency_ms']/1000:.1f}s -> {a['median_latency_ms']/1000:.1f}s ({lat_delta}) |"
        )

    ob, oa = summary["overall"]["before"], summary["overall"]["after"]
    o_tok_delta = _pct_delta(ob["avg_total_input_tokens"], oa["avg_total_input_tokens"])
    o_lat_delta = _pct_delta(ob["median_latency_ms"], oa["median_latency_ms"])
    lines.append(
        f"| **OVERALL** "
        f"| **{ob['passed']}/{ob['cases']} -> {oa['passed']}/{oa['cases']}** "
        f"| **{summary['overall']['regressions']}** "
        f"| **{ob['avg_turns']:.2f} -> {oa['avg_turns']:.2f}** "
        f"| **{ob['avg_tool_calls']:.2f} -> {oa['avg_tool_calls']:.2f}** "
        f"| **{ob['avg_total_input_tokens']:,.0f} -> {oa['avg_total_input_tokens']:,.0f} ({o_tok_delta})** "
        f"| **{_fmt_cost(ob['avg_cost_usd'])} -> {_fmt_cost(oa['avg_cost_usd'])}** "
        f"| **{ob['median_latency_ms']/1000:.1f}s -> {oa['median_latency_ms']/1000:.1f}s ({o_lat_delta})** |"
    )

    lines.extend([
        "",
        "## Per-Case Breakdown",
        "",
        "| Case ID | Repo | Before | After | Turns (B->A) | Tools (B->A) | Total Input Tok (B->A) | Latency (B->A) | Notes |",
        "|---|---|---|---|---|---|---|---|---|",
    ])

    by_case: dict[str, dict[str, dict[str, Any]]] = {}
    case_order: list[str] = []
    for row in payload["runs"]:
        if row.get("arm") == "ablation":
            continue
        cid = row["case_id"]
        if cid not in by_case:
            case_order.append(cid)
            by_case[cid] = {}
        by_case[cid][row["arm"]] = row

    for cid in case_order:
        b = by_case[cid].get("before", {})
        a = by_case[cid].get("after", {})
        b_status = "PASS" if b.get("passed") else "FAIL"
        a_status = "PASS" if a.get("passed") else "FAIL"
        notes: list[str] = []
        if b.get("passed") and not a.get("passed"):
            notes.append("REGRESSION: " + "; ".join(a.get("failed_assertions") or []))
        elif not b.get("passed") and a.get("passed"):
            notes.append("IMPROVED (before failed: " + "; ".join(b.get("failed_assertions") or []) + ")")
        elif not b.get("passed") and not a.get("passed"):
            notes.append("BOTH FAIL (A: " + "; ".join(a.get("failed_assertions") or []) + ")")
        note_str = " | ".join(notes).replace("|", "/")
        lines.append(
            f"| `{cid}` | `{b.get('repo', a.get('repo', ''))}` | {b_status} | {a_status} "
            f"| {b.get('num_turns', 0)}->{a.get('num_turns', 0)} "
            f"| {b.get('tool_calls', 0)}->{a.get('tool_calls', 0)} "
            f"| {b.get('total_input_tokens', 0):,}->{a.get('total_input_tokens', 0):,} "
            f"| {b.get('duration_ms', 0)/1000:.1f}s->{a.get('duration_ms', 0)/1000:.1f}s "
            f"| {note_str} |"
        )

    lines.append("")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Before-vs-After A/B benchmark across child agent repositories."
    )
    parser.add_argument("--suite", type=Path, default=DEFAULT_SUITE_PATH)
    parser.add_argument("--backend", choices=("claude", "agy"), default="claude")
    parser.add_argument("--model", default="")
    parser.add_argument("--effort", default="")
    parser.add_argument("--binary", default="")
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--retry-delay", type=float, default=5.0)
    parser.add_argument("--worktree-root", type=Path, default=DEFAULT_WORKTREE_ROOT)
    parser.add_argument("--repos-root", type=Path, default=None)
    parser.add_argument("--repos", nargs="*", default=None)
    parser.add_argument("--cases", nargs="*", default=None)
    parser.add_argument("--suite-group", nargs="*", default=None)
    parser.add_argument("--check-discriminative", action="store_true")
    parser.add_argument("--ablation-check", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--results-json", type=Path, default=None)
    parser.add_argument("--report-md", type=Path, default=None)
    parser.add_argument("--allow-identical-sha", action="store_true")
    parser.add_argument("--allow-both-failed", action="store_true")
    parser.add_argument("--note", default="")
    return parser.parse_args(argv)


def _case_suite_group(case: dict[str, Any], repos_cfg: dict[str, dict[str, Any]]) -> str:
    grp = case.get("suite_group")
    if isinstance(grp, str) and grp.strip():
        return grp.strip()
    repo_cfg = repos_cfg.get(str(case.get("repo") or ""), {})
    rgrp = repo_cfg.get("suite_group")
    return rgrp.strip() if isinstance(rgrp, str) else ""


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    suite = json.loads(args.suite.read_text(encoding="utf-8"))

    all_cases = suite["cases"]
    selected_repos = set(args.repos) if args.repos else None
    selected_cases = set(args.cases) if args.cases else None
    selected_groups = set(args.suite_group) if args.suite_group else None
    cases = [
        c
        for c in all_cases
        if (not selected_repos or c["repo"] in selected_repos)
        and (not selected_cases or c["id"] in selected_cases)
        and (not selected_groups or _case_suite_group(c, suite["repos"]) in selected_groups)
    ]
    if not cases:
        print("No cases matched filter.", file=sys.stderr)
        return 2

    if args.check_discriminative:
        ok, failures, stats = validate_suite_discriminative(suite, cases)
        if not ok:
            print(f"Discriminative gate FAIL ({len(failures)} issue(s)):", file=sys.stderr)
            for item in failures:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(
            f"Discriminative gate PASS: {stats['negatives_rejected']}/{stats['llm_cases']} "
            f"negatives rejected, {stats['positives_accepted']}/{stats['llm_cases']} positives accepted."
        )
        return 0

    results_json = args.results_json
    report_md = args.report_md
    if args.output_dir is not None:
        results_json = results_json or (args.output_dir / "ab-benchmark-results.json")
        report_md = report_md or (args.output_dir / "ab-benchmark-report.md")
    if results_json is None or report_md is None:
        print("Specify --output-dir or both --results-json and --report-md.", file=sys.stderr)
        return 2

    backend = args.backend
    model = args.model or ("opus" if backend == "claude" else "gemini-3.8-flash-high")
    effort = args.effort if args.effort else ("medium" if backend == "claude" else "")
    binary = args.binary or shutil.which(backend) or backend
    # Concurrent agy runs contend on the shared agy CLI server and hit timeouts; serialize by default.
    workers = args.workers if args.workers > 0 else (4 if backend == "claude" else 1)
    repos_root = default_repos_root() if args.repos_root is None else args.repos_root.expanduser().resolve()

    active_repos = {c["repo"] for c in cases}
    try:
        paths, shas, created, run_root = prepare_worktrees(
            suite["repos"],
            args.worktree_root,
            active_repos,
            repos_root=repos_root,
            allow_identical_sha=args.allow_identical_sha,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    ablation_dir: Path | None = None
    if args.ablation_check:
        ablation_dir = run_root / "_ablation_empty"
        ablation_dir.mkdir(parents=True, exist_ok=True)

    worktree_locks = {key: threading.Lock() for key in paths}
    results: list[RunResult] = []
    try:
        tasks: list[tuple[dict[str, Any], str]] = [
            (case, arm) for case in cases for arm in ("before", "after")
        ]
        if args.ablation_check:
            tasks.extend((case, "ablation") for case in cases if case["kind"] == "llm")

        def _execute(case: dict[str, Any], arm: str) -> RunResult:
            repo_name = case["repo"]
            if arm == "ablation":
                assert ablation_dir is not None
                res = run_llm_case(
                    case=case,
                    prompt_prefix=ABLATION_PROMPT_PREFIX,
                    arm="ablation",
                    sha="ablation",
                    worktree=ablation_dir,
                    backend=backend,
                    model=model,
                    effort=effort,
                    timeout_sec=args.timeout,
                    binary=binary,
                    retry_delay_sec=args.retry_delay,
                )
            else:
                wt = paths[(repo_name, arm)]
                sha = shas[(repo_name, arm)]
                with worktree_locks[(repo_name, arm)]:
                    if case["kind"] == "command":
                        repo_path = resolve_repo_path(str(suite["repos"][repo_name]["repo_path"]), repos_root)
                        res = run_command_case(
                            case=case,
                            repo_path=repo_path,
                            arm=arm,
                            sha=sha,
                            worktree=wt,
                            timeout_sec=args.timeout,
                        )
                    else:
                        res = run_llm_case(
                            case=case,
                            prompt_prefix=suite["prompt_prefix"],
                            arm=arm,
                            sha=sha,
                            worktree=wt,
                            backend=backend,
                            model=model,
                            effort=effort,
                            timeout_sec=args.timeout,
                            binary=binary,
                            retry_delay_sec=args.retry_delay,
                        )
            status_tag = "PASS" if res.passed else "FAIL"
            print(
                f"[{status_tag}] {res.case_id} ({res.arm}@{res.sha}) "
                f"turns={res.num_turns} tools={res.tool_calls} "
                f"tok={res.total_input_tokens} dur={res.duration_ms/1000:.1f}s",
                flush=True,
            )
            return res

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_execute, case, arm) for case, arm in tasks]
            for fut in as_completed(futs):
                results.append(fut.result())
    finally:
        cleanup_worktrees(created, run_root)

    case_idx = {c["id"]: idx for idx, c in enumerate(cases)}
    arm_idx = {"before": 0, "after": 1, "ablation": 2}
    results.sort(key=lambda r: (case_idx.get(r.case_id, 999), arm_idx.get(r.arm, 9)))

    summary = summarize_results(results, allow_both_failed=args.allow_both_failed)
    payload = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "suite_path": str(args.suite),
            "backend": backend,
            "model": model,
            "effort": effort,
            "workers": workers,
            "case_count": len(cases),
            "run_count": len(results),
            "note": args.note,
            "resolved_shas": {
                f"{repo}:{arm}": sha for (repo, arm), sha in sorted(shas.items())
            },
        },
        "summary": summary,
        "runs": [asdict(r) for r in results],
    }

    results_json.parent.mkdir(parents=True, exist_ok=True)
    results_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report_md.parent.mkdir(parents=True, exist_ok=True)
    report_md.write_text(render_markdown_report(payload), encoding="utf-8")

    return 0 if summary["gate"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
