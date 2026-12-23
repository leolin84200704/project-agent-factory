#!/usr/bin/env python3
"""Unified 6-phase incremental memory consolidation engine (`paf dream`).

Canonical, config-driven runner backed by `.agent-factory/instance.json`, invoked
directly by `paf dream`, `framework/scripts/install-launchd.sh`, and the compatibility
wrapper `framework/scripts/run-dream.sh`.

Usage:
  python3 tools/dream/dream_engine.py --dir /path/to/agent --dry-run
  python3 tools/dream/dream_engine.py --dir /path/to/agent [--force] [--model claude-opus-5-6]
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

TOOL_DIR = Path(__file__).resolve().parent
FACTORY_ROOT = TOOL_DIR.parent.parent
PAF_BIN = FACTORY_ROOT / "bin" / "paf"
BASE_PROMPT_PATH = TOOL_DIR / "base_prompt.md"
COMPRESSION_GATE_PATH = TOOL_DIR / "compression_gate.py"
MEMORY_SCORING_PATH = FACTORY_ROOT / "framework" / "scripts" / "memory_scoring.py"

DEFAULT_DREAM_MODEL = "claude-opus-5-6"
DREAM_MODEL_ALIASES: dict[str, str] = {
    "opus": "claude-opus-5-6",
    "opus[1m]": "claude-opus-5-6",
    "sonnet": "claude-sonnet-5-6",
    "sonnet[1m]": "claude-sonnet-5-6",
    "haiku": "claude-haiku-5-5",
}
DEFAULT_ALLOWED_TOOLS = "Read,Write,Edit,Glob,Grep,Bash"
DEFAULT_MAX_WORKING_SET = 40
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_DELAY_SEC = 30
DEFAULT_RECONCILE_TIMEOUT_SEC = 180
DEFAULT_CLAUDE_TIMEOUT_SEC = 1800
DEFAULT_NETWORK_WAIT_SEC = 60
DEFAULT_COMPRESS_AFTER_DAYS = 7
DEFAULT_MAX_RETENTION_RATIO = 0.25
DEFAULT_MAX_COMPRESS_RETRIES = 2
DEFAULT_LOCK_TIMEOUT_SEC = 300.0
DEFAULT_LOCK_POLL_SEC = 0.1
MEMORY_WRITE_LOCK_NAME = "paf-memory-write.lock"
NETWORK_PROBE_URL = "https://api.anthropic.com/"
DREAM_LOG_DATE_RE = re.compile(r"^dream-(\d{4}-\d{2}-\d{2})\.(?:md|log)$")
HEARTBEAT_REL = Path("logs") / ".dream-heartbeat.json"
GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)


class MemoryWriteLockTimeoutError(RuntimeError):
    """Raised when `<git_common_dir>/paf-memory-write.lock` remains held past timeout."""


def resolve_memory_write_lock_path(agent_root: Path) -> Path:
    """Resolve `<git_common_dir>/paf-memory-write.lock` shared across git worktrees and daemons."""
    root = agent_root.expanduser().resolve()
    clean_env = {k: v for k, v in os.environ.items() if k not in GIT_LOCAL_ENV_VARS}
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = Path(proc.stdout.strip())
            common_dir = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
            return common_dir / MEMORY_WRITE_LOCK_NAME
    except (OSError, subprocess.TimeoutExpired):
        pass

    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git.resolve() / MEMORY_WRITE_LOCK_NAME
    # Non-git directories must not have a synthetic `.git/` folder created inside them,
    # or downstream `(agent_root / ".git").exists()` probes would misclassify them as git repos.
    meta_dir = root / ".agent-factory"
    if meta_dir.is_dir():
        return meta_dir / MEMORY_WRITE_LOCK_NAME
    return root / f".{MEMORY_WRITE_LOCK_NAME}"


@contextlib.contextmanager
def memory_write_lock(
    agent_root: Path,
    *,
    timeout_sec: float = DEFAULT_LOCK_TIMEOUT_SEC,
    poll_sec: float = DEFAULT_LOCK_POLL_SEC,
):
    """Acquire cross-process advisory `fcntl.flock` lock across active memory mutation phases."""
    lock_path = resolve_memory_write_lock_path(agent_root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+", encoding="utf-8")
    acquired = False
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    try:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError as exc:
                now = time.monotonic()
                if now >= deadline:
                    raise MemoryWriteLockTimeoutError(
                        f"timed out after {timeout_sec}s waiting for {lock_path}"
                    ) from exc
                time.sleep(min(max(0.01, poll_sec), max(0.01, deadline - now)))
        yield lock_path
    finally:
        if acquired:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def _load_compression_gate() -> Any:
    name = "paf_dream_compression_gate"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, COMPRESSION_GATE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load compression_gate from {COMPRESSION_GATE_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_memory_scoring() -> Any:
    name = "paf_dream_memory_scoring"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, MEMORY_SCORING_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load memory_scoring from {MEMORY_SCORING_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _read_existing_heartbeat(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _sanitize_applescript_literal(text: str, max_len: int) -> str:
    """Collapse all whitespace to single spaces, truncate, then escape for AppleScript literals.

    Truncating before escaping guarantees a trailing backslash escape is never split in half.
    """
    collapsed = " ".join(text.split())
    truncated = collapsed[:max_len]
    return truncated.replace("\\", "\\\\").replace('"', '\\"')


def _notify_failure(instance: str, message: str, *, enabled: bool) -> None:
    if not enabled or platform.system() != "Darwin":
        return
    if not shutil.which("osascript"):
        return
    safe_msg = _sanitize_applescript_literal(message, 180)
    safe_inst = _sanitize_applescript_literal(instance, 60)
    try:
        subprocess.run(
            [
                "osascript",
                "-e",
                f'display notification "{safe_msg}" with title "{safe_inst}" sound name "Basso"',
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def wait_for_network(max_wait_sec: int, *, probe_url: str = NETWORK_PROBE_URL) -> tuple[bool, str]:
    """Wait after wake-from-sleep until the Anthropic API host is reachable."""
    if max_wait_sec <= 0:
        return True, "skipped"
    deadline = time.monotonic() + max_wait_sec
    attempt = 0
    last_err = ""
    while True:
        attempt += 1
        try:
            req = urllib.request.Request(probe_url, method="HEAD")
            with urllib.request.urlopen(req, timeout=3):
                return True, f"ready (attempt {attempt})"
        except urllib.error.HTTPError:
            # Any HTTP response (including 401/404/405) proves network and TLS reachability.
            return True, f"ready (attempt {attempt})"
        except Exception as exc:  # noqa: BLE001 - network probe reports transport errors cleanly
            last_err = str(exc)
        if time.monotonic() >= deadline:
            return False, f"unreachable after {attempt} attempt(s): {last_err[:200]}"
        time.sleep(min(2.0, max(0.1, deadline - time.monotonic())))


def resolve_dream_model(raw_model: str | None) -> str:
    """Resolve dream model name, upgrading unversioned Claude short aliases to 5.6/5.5."""
    val = (raw_model or "").strip()
    if not val:
        return DEFAULT_DREAM_MODEL
    return DREAM_MODEL_ALIASES.get(val.lower(), val)


def load_dream_config(agent_root: Path) -> dict[str, Any]:
    ms = _load_memory_scoring()
    scoring_cfg = ms.load_instance_config(agent_root)
    raw_path = agent_root / ".agent-factory" / "instance.json"
    raw: dict[str, Any] = {}
    if raw_path.is_file():
        try:
            parsed = json.loads(raw_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                raw = parsed
        except (OSError, ValueError):
            raw = {}

    index_style = str(scoring_cfg.get("index_style") or "code")
    profile = str(raw.get("profile") or "").strip().lower()
    if profile not in ("personal", "engineering"):
        profile = "personal" if (index_style == "personal" or (agent_root / "AGENT.md").is_file()) else "engineering"

    dream_raw = raw.get("dream") if isinstance(raw.get("dream"), dict) else {}
    never_forget_raw = dream_raw.get("never_forget")
    never_forget = (
        [str(x).strip() for x in never_forget_raw if str(x).strip()]
        if isinstance(never_forget_raw, list)
        else []
    )
    domain_hooks_raw = dream_raw.get("domain_hooks")
    domain_hooks = (
        [str(x).strip() for x in domain_hooks_raw if str(x).strip()]
        if isinstance(domain_hooks_raw, list)
        else []
    )

    reconcile_cmd = dream_raw.get("reconcile_cmd")
    reconcile_argv: list[str] | None = None
    if isinstance(reconcile_cmd, list) and reconcile_cmd:
        reconcile_argv = [str(tok) for tok in reconcile_cmd]
    elif isinstance(reconcile_cmd, str) and reconcile_cmd.strip():
        reconcile_argv = shlex.split(reconcile_cmd.strip())

    throttle_raw = dream_raw.get("throttle_hours", dream_raw.get("cadence_hours"))
    throttle_hours: int | None = None
    if isinstance(throttle_raw, int) and not isinstance(throttle_raw, bool) and throttle_raw > 0:
        throttle_hours = throttle_raw

    model = resolve_dream_model(str(dream_raw.get("model") or ""))
    allowed_tools = str(dream_raw.get("allowed_tools") or DEFAULT_ALLOWED_TOOLS).strip() or DEFAULT_ALLOWED_TOOLS
    allow_mcp = bool(dream_raw.get("allow_mcp", False))
    max_ws = dream_raw.get("max_working_set", DEFAULT_MAX_WORKING_SET)
    if not isinstance(max_ws, int) or isinstance(max_ws, bool) or max_ws <= 0:
        max_ws = DEFAULT_MAX_WORKING_SET

    compress_after = dream_raw.get("compress_after_days", DEFAULT_COMPRESS_AFTER_DAYS)
    if not isinstance(compress_after, int) or isinstance(compress_after, bool) or compress_after < 0:
        compress_after = DEFAULT_COMPRESS_AFTER_DAYS

    max_ret = dream_raw.get("max_retention_ratio", DEFAULT_MAX_RETENTION_RATIO)
    if isinstance(max_ret, bool) or not isinstance(max_ret, (int, float)) or not (0.0 < float(max_ret) <= 1.0):
        max_ret = DEFAULT_MAX_RETENTION_RATIO

    dual_verify = bool(dream_raw.get("dual_model_verify", True))
    max_comp_retries = dream_raw.get("max_compress_retries", DEFAULT_MAX_COMPRESS_RETRIES)
    if not isinstance(max_comp_retries, int) or isinstance(max_comp_retries, bool) or max_comp_retries < 0:
        max_comp_retries = DEFAULT_MAX_COMPRESS_RETRIES

    lock_timeout_raw = dream_raw.get("lock_timeout_sec", DEFAULT_LOCK_TIMEOUT_SEC)
    if isinstance(lock_timeout_raw, bool) or not isinstance(lock_timeout_raw, (int, float)) or float(lock_timeout_raw) < 0.0:
        lock_timeout = DEFAULT_LOCK_TIMEOUT_SEC
    else:
        lock_timeout = float(lock_timeout_raw)

    dream_runner = str(dream_raw.get("dream_runner") or "claude").strip().lower() or "claude"
    peer_bin_raw = dream_raw.get("peer_bin")
    peer_bin = str(peer_bin_raw).strip() if isinstance(peer_bin_raw, str) and peer_bin_raw.strip() else None
    peer_model_raw = dream_raw.get("peer_model")
    peer_model = str(peer_model_raw).strip() if isinstance(peer_model_raw, str) and peer_model_raw.strip() else None

    tier_rel: dict[str, str] = {}
    for k, v in scoring_cfg["tier_dirs"].items():
        try:
            tier_rel[k] = Path(v).relative_to(agent_root).as_posix()
        except ValueError:
            tier_rel[k] = str(v)

    return {
        "instance": str(raw.get("instance") or agent_root.name).strip() or agent_root.name,
        "profile": profile,
        "index_style": index_style,
        "tier_dirs": tier_rel,
        "model": model,
        "throttle_hours": throttle_hours,
        "reconcile_argv": reconcile_argv,
        "never_forget": never_forget,
        "domain_hooks": domain_hooks,
        "allowed_tools": allowed_tools,
        "allow_mcp": allow_mcp,
        "max_working_set": max_ws,
        "compress_after_days": int(compress_after),
        "max_retention_ratio": float(max_ret),
        "dual_model_verify": dual_verify,
        "max_compress_retries": int(max_comp_retries),
        "lock_timeout_sec": lock_timeout,
        "dream_runner": dream_runner,
        "peer_bin": peer_bin,
        "peer_model": peer_model,
    }


def find_last_dream_date(agent_root: Path, today: dt.date) -> str:
    logs_dir = agent_root / "logs"
    dates: list[dt.date] = []
    if logs_dir.is_dir():
        for entry in logs_dir.iterdir():
            m = DREAM_LOG_DATE_RE.match(entry.name)
            if not m:
                continue
            try:
                dates.append(dt.date.fromisoformat(m.group(1)))
            except ValueError:
                continue
    if dates:
        return max(dates).isoformat()
    return (today - dt.timedelta(days=30)).isoformat()


def check_throttle(
    agent_root: Path,
    throttle_hours: int | None,
    now_utc: dt.datetime,
) -> tuple[bool, str]:
    if not throttle_hours:
        return False, "no throttle configured"

    hb_path = agent_root / HEARTBEAT_REL
    if hb_path.is_file():
        hb = _read_existing_heartbeat(hb_path)
        # Preserve throttle based on `last_success_at` even if a later manual/forced attempt failed.
        success_ts = hb.get("last_success_at") or (hb.get("ran_at") if hb.get("status") == "ok" else None)
        if isinstance(success_ts, str):
            try:
                last_dt = dt.datetime.fromisoformat(success_ts.replace("Z", "+00:00"))
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=dt.timezone.utc)
                elapsed_hours = (now_utc - last_dt).total_seconds() / 3600.0
                if 0.0 <= elapsed_hours < float(throttle_hours):
                    return (
                        True,
                        f"last successful dream ran {elapsed_hours:.1f}h ago (< {throttle_hours}h throttle)",
                    )
            except ValueError:
                pass
        return False, "throttle window elapsed"

    # Legacy fallback before the first heartbeat exists: inspect newest dream log mtime.
    logs_dir = agent_root / "logs"
    if logs_dir.is_dir():
        dream_logs = [p for p in logs_dir.iterdir() if DREAM_LOG_DATE_RE.match(p.name)]
        if dream_logs:
            newest = max(dream_logs, key=lambda p: p.stat().st_mtime)
            last_dt = dt.datetime.fromtimestamp(newest.stat().st_mtime, tz=dt.timezone.utc)
            elapsed_hours = (now_utc - last_dt).total_seconds() / 3600.0
            if 0.0 <= elapsed_hours < float(throttle_hours):
                return (
                    True,
                    f"legacy dream log {newest.name} updated {elapsed_hours:.1f}h ago (< {throttle_hours}h throttle)",
                )
    return False, "throttle window elapsed"


def compose_prompt(
    agent_root: Path,
    cfg: dict[str, Any],
    *,
    today: dt.date,
    last_dream_date: str,
    phase0_summary: str,
    distillation_candidates: list[str] | None = None,
    retry_feedback: str | None = None,
) -> str:
    template = BASE_PROMPT_PATH.read_text(encoding="utf-8")
    never_forget_str = ", ".join(cfg["never_forget"]) if cfg["never_forget"] else "none"
    tier_str = ", ".join(f"{k}={v}" for k, v in sorted(cfg["tier_dirs"].items()))
    hooks_lines = (
        "\n".join(f"- {h}" for h in cfg["domain_hooks"])
        if cfg["domain_hooks"]
        else "- None declared in `.agent-factory/instance.json`."
    )
    cand_str = ", ".join(distillation_candidates) if distillation_candidates else "none"
    max_ret_pct = f"{int(round(cfg.get('max_retention_ratio', DEFAULT_MAX_RETENTION_RATIO) * 100))}%"
    replacements = {
        "{{INSTANCE}}": cfg["instance"],
        "{{PROFILE}}": cfg["profile"],
        "{{INDEX_STYLE}}": cfg["index_style"],
        "{{AGENT_ROOT}}": str(agent_root),
        "{{TODAY}}": today.isoformat(),
        "{{LAST_DREAM_DATE}}": last_dream_date,
        "{{TIER_DIRS}}": tier_str,
        "{{NEVER_FORGET}}": never_forget_str,
        "{{MAX_WORKING_SET}}": str(cfg["max_working_set"]),
        "{{MAX_RETENTION_PCT}}": max_ret_pct,
        "{{DISTILLATION_CANDIDATES}}": cand_str,
        "{{PHASE0_SUMMARY}}": phase0_summary,
        "{{DOMAIN_HOOKS}}": hooks_lines,
        "{{FACTORY_ROOT}}": str(FACTORY_ROOT),
        "{{PAF_BIN}}": str(PAF_BIN),
    }
    rendered = template
    for key, value in replacements.items():
        rendered = rendered.replace(key, value)
    if retry_feedback:
        rendered += (
            "\n\n## Compression & Verification Retry Feedback\n"
            "The previous consolidation pass failed automated verification. "
            "Fix every item below while staying within the active retention budget:\n"
            f"{retry_feedback}\n"
        )
    return rendered


def run_reconcile(
    agent_root: Path,
    reconcile_argv: list[str] | None,
    timeout_sec: int,
) -> tuple[int | None, str]:
    if not reconcile_argv:
        return None, "No Phase 0 reconcile_cmd configured."
    try:
        proc = subprocess.run(
            reconcile_argv,
            cwd=agent_root,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"reconcile_cmd failed to execute ({exc})"

    combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    tail = "\n".join(combined.splitlines()[-20:]) if combined else "(no output)"
    return proc.returncode, f"exit={proc.returncode}; output:\n{tail}"


def _run_post_hooks(agent_root: Path, today: dt.date) -> dict[str, int]:
    """Run optional instance post-dream hooks (extract-failures, eval) non-fatally."""
    results: dict[str, int] = {}
    extract_script = agent_root / "scripts" / "extract-failures.py"
    if extract_script.is_file():
        try:
            proc = subprocess.run(
                [sys.executable, str(extract_script)],
                cwd=agent_root,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            results["extract-failures.py"] = proc.returncode
        except (OSError, subprocess.TimeoutExpired):
            results["extract-failures.py"] = 1

    eval_script = agent_root / "scripts" / "eval.py"
    if eval_script.is_file():
        try:
            proc = subprocess.run(
                [sys.executable, str(eval_script), "--label", f"dream-{today.isoformat()}"],
                cwd=agent_root,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            results["eval.py"] = proc.returncode
        except (OSError, subprocess.TimeoutExpired):
            results["eval.py"] = 1
    return results


def _parse_claude_envelope(raw_out: str) -> dict[str, Any] | None:
    """Parse a JSON object envelope from stdout (compact single-line, pretty-printed, or trailing)."""
    if not raw_out:
        return None
    if raw_out.startswith("{") and raw_out.endswith("}"):
        try:
            parsed = json.loads(raw_out)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    for line in reversed(raw_out.splitlines()):
        candidate = line.strip()
        if candidate.startswith("{") and candidate.endswith("}"):
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    if raw_out.endswith("}"):
        lines = raw_out.splitlines()
        for idx in range(len(lines) - 1, -1, -1):
            if lines[idx].lstrip().startswith("{"):
                candidate = "\n".join(lines[idx:]).strip()
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return parsed
                except ValueError:
                    continue
    return None


def _evaluate_claude_result(returncode: int, stdout: str, stderr: str) -> tuple[bool, str]:
    """Judge claude -p via its JSON envelope (`is_error`/`api_error_status`); fallback avoids matching prose."""
    raw_out = (stdout or "").strip()
    envelope = _parse_claude_envelope(raw_out)

    if envelope is not None:
        is_err = (
            envelope.get("is_error") is True
            or envelope.get("type") == "error"
            or bool(envelope.get("error"))
        )
        api_status = envelope.get("api_error_status")
        if returncode == 0 and not is_err and api_status is None:
            return True, ""
        err_detail = str(envelope.get("result") or envelope.get("error") or stderr or "").strip()[:300]
        return False, f"exit={returncode} is_error={is_err} api_error_status={api_status} detail={err_detail}"

    # Unparsable/missing JSON envelope fallback: scan combined stdout+stderr for API errors
    # and require non-empty stdout so a silent or errored exit-0 run cannot stamp status=ok.
    combined = ((stderr or "") + "\n" + raw_out).strip()
    if returncode == 0 and raw_out and "API Error" not in combined:
        return True, ""
    tail = combined[-300:] if combined else "(empty output)"
    return False, f"exit={returncode} output={tail}"


def _resolve_executable(binary: str) -> str | None:
    if os.path.sep in binary:
        p = Path(binary).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    return shutil.which(binary)


def _write_verification_failure_log(
    dream_log: Path,
    *,
    today: dt.date,
    cfg: dict[str, Any],
    effective_model: str,
    phase0_summary: str,
    failure_lines: list[str],
) -> None:
    dream_log.parent.mkdir(parents=True, exist_ok=True)
    block = (
        "\n## Compression / Dual-Model Verification Failure\n"
        "- Status: `failed` (changes were NOT auto-committed or pushed)\n"
        + "\n".join(f"- {ln}" for ln in failure_lines)
        + "\n"
    )
    if dream_log.is_file():
        existing = dream_log.read_text(encoding="utf-8")
        dream_log.write_text(existing.rstrip() + "\n" + block, encoding="utf-8")
    else:
        header = (
            f"# Dream Log - {today.isoformat()}\n\n"
            f"- Instance: `{cfg['instance']}` (`profile: {cfg['profile']}`, `model: {effective_model}`)\n"
            f"- Phase 0 reconcile: {phase0_summary}\n"
        )
        dream_log.write_text(header + block, encoding="utf-8")


def run_dream(
    agent_root: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    model_override: str | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    retry_delay_sec: int = DEFAULT_RETRY_DELAY_SEC,
    claude_bin: str = "claude",
    reconcile_timeout_sec: int = DEFAULT_RECONCILE_TIMEOUT_SEC,
    claude_timeout_sec: int = DEFAULT_CLAUDE_TIMEOUT_SEC,
    network_wait_sec: int = DEFAULT_NETWORK_WAIT_SEC,
    skip_network_check: bool = False,
    notify: bool = True,
    as_json: bool = False,
    peer_bin: str | None = None,
    peer_model: str | None = None,
    dual_model_verify: bool | None = None,
    max_compress_retries: int | None = None,
    dream_runner: str | None = None,
    lock_timeout_sec: float | None = None,
) -> int:
    agent_root = agent_root.expanduser().resolve()
    if not agent_root.is_dir():
        print(f"paf dream ERROR: directory does not exist: {agent_root}", file=sys.stderr)
        return 1

    now_utc = dt.datetime.now(dt.timezone.utc)
    today = dt.date.today()
    cfg = load_dream_config(agent_root)
    cg = _load_compression_gate()
    effective_model = resolve_dream_model(model_override or cfg["model"])
    effective_dual_verify = cfg["dual_model_verify"] if dual_model_verify is None else bool(dual_model_verify)
    effective_max_comp_retries = (
        cfg["max_compress_retries"]
        if max_compress_retries is None
        else max(0, int(max_compress_retries))
    )
    effective_lock_timeout = (
        cfg["lock_timeout_sec"]
        if lock_timeout_sec is None
        else max(0.0, float(lock_timeout_sec))
    )
    effective_runner = (dream_runner or cfg["dream_runner"]).strip().lower() or "claude"
    if effective_runner not in ("claude", "agy", "gemini"):
        print(f"paf dream ERROR: unsupported dream_runner: {effective_runner}", file=sys.stderr)
        return 1
    if effective_runner in ("agy", "gemini") and Path(claude_bin).name == "claude":
        print(
            "paf dream ERROR: --dream-runner agy/gemini conflicts with default claude runner binary; "
            "pass --claude-bin pointing to a non-claude wrapper or omit --dream-runner",
            file=sys.stderr,
        )
        return 1
    effective_peer_bin = peer_bin or cfg["peer_bin"]
    effective_peer_model = peer_model or cfg["peer_model"]
    distill_candidates = [
        p.relative_to(agent_root).as_posix()
        for p in cg.select_journals_for_distillation(
            agent_root, today=today, compress_after_days=cfg["compress_after_days"]
        )
    ]
    last_dream_date = find_last_dream_date(agent_root, today)
    throttled, throttle_reason = check_throttle(agent_root, cfg["throttle_hours"], now_utc)

    claude_base_cmd = [
        claude_bin,
        "-p",
        "<composed_prompt>",
        "--model",
        effective_model,
        "--output-format",
        "json",
        "--allowedTools",
        cfg["allowed_tools"],
    ]
    if not cfg["allow_mcp"]:
        claude_base_cmd.extend(["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}'])

    if dry_run:
        phase0_preview = (
            f"Would execute {cfg['reconcile_argv']}"
            if cfg["reconcile_argv"]
            else "No Phase 0 reconcile_cmd configured."
        )
        prompt = compose_prompt(
            agent_root,
            cfg,
            today=today,
            last_dream_date=last_dream_date,
            phase0_summary=phase0_preview,
            distillation_candidates=distill_candidates,
        )
        payload = {
            "status": "dry_run",
            "agent_root": str(agent_root),
            "instance": cfg["instance"],
            "profile": cfg["profile"],
            "index_style": cfg["index_style"],
            "model": effective_model,
            "allow_mcp": cfg["allow_mcp"],
            "env_overrides": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
            "throttled": throttled and not force,
            "throttle_reason": throttle_reason,
            "reconcile_argv": cfg["reconcile_argv"],
            "never_forget": cfg["never_forget"],
            "domain_hooks": cfg["domain_hooks"],
            "compress_after_days": cfg["compress_after_days"],
            "max_retention_ratio": cfg["max_retention_ratio"],
            "dual_model_verify": effective_dual_verify,
            "max_compress_retries": effective_max_comp_retries,
            "memory_write_lock": str(resolve_memory_write_lock_path(agent_root)),
            "distillation_candidates": distill_candidates,
            "command": claude_base_cmd,
            "prompt": prompt,
        }
        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"DRY_RUN_DREAM: instance={cfg['instance']} profile={cfg['profile']} model={effective_model}")
            print(f"  agent_root: {agent_root}")
            print(f"  throttled:  {throttled and not force} ({throttle_reason})")
            print(f"  reconcile:  {cfg['reconcile_argv'] or 'none'}")
            print(f"  prompt_len: {len(prompt)} chars")
        return 0

    if throttled and not force:
        msg = f"SKIPPED_THROTTLED: {cfg['instance']} ({throttle_reason})"
        if as_json:
            print(json.dumps({"status": "skipped_throttled", "instance": cfg["instance"], "reason": throttle_reason}))
        else:
            print(msg)
        return 0

    hb_path = agent_root / HEARTBEAT_REL
    prev_hb = _read_existing_heartbeat(hb_path)
    prev_success_at = prev_hb.get("last_success_at") or (
        prev_hb.get("ran_at") if prev_hb.get("status") == "ok" else None
    )

    def _record_failure(
        error_msg: str,
        attempts_used: int = 0,
        reconcile_rc: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        fail_ts = dt.datetime.now(dt.timezone.utc).isoformat()
        payload: dict[str, Any] = {
            "ran_at": fail_ts,
            "last_failure_at": fail_ts,
            "date": today.isoformat(),
            "instance": cfg["instance"],
            "profile": cfg["profile"],
            "model": effective_model,
            "attempts": attempts_used,
            "reconcile_rc": reconcile_rc,
            "status": "failed",
            "error": error_msg,
        }
        if extra:
            payload.update(extra)
        if isinstance(prev_success_at, str) and prev_success_at:
            payload["last_success_at"] = prev_success_at
        _atomic_write_json(hb_path, payload)
        _notify_failure(cfg["instance"], f"Dream pipeline failed: {error_msg}", enabled=notify)

    resolved_claude = _resolve_executable(claude_bin)
    if resolved_claude is None:
        _record_failure(f"claude_not_found:{claude_bin}")
        print(f"paf dream FATAL: claude CLI not found ({claude_bin})", file=sys.stderr)
        return 1

    if not skip_network_check:
        net_ok, net_msg = wait_for_network(network_wait_sec)
        if not net_ok:
            _record_failure(f"network_unreachable:{net_msg}")
            print(f"paf dream FAILED: network {net_msg}", file=sys.stderr)
            return 1

    try:
        with memory_write_lock(agent_root, timeout_sec=effective_lock_timeout):
            return _execute_locked_dream_phases(
                agent_root,
                cfg=cfg,
                cg=cg,
                today=today,
                last_dream_date=last_dream_date,
                distill_candidates=distill_candidates,
                resolved_claude=resolved_claude,
                effective_model=effective_model,
                effective_dual_verify=effective_dual_verify,
                effective_max_comp_retries=effective_max_comp_retries,
                effective_runner=effective_runner,
                effective_peer_bin=effective_peer_bin,
                effective_peer_model=effective_peer_model,
                max_attempts=max_attempts,
                retry_delay_sec=retry_delay_sec,
                reconcile_timeout_sec=reconcile_timeout_sec,
                claude_timeout_sec=claude_timeout_sec,
                hb_path=hb_path,
                record_failure=_record_failure,
                as_json=as_json,
            )
    except MemoryWriteLockTimeoutError as exc:
        _record_failure(f"memory_write_lock_timeout:{exc}")
        print(f"paf dream FAILED: {exc}", file=sys.stderr)
        return 1


def _execute_locked_dream_phases(
    agent_root: Path,
    *,
    cfg: dict[str, Any],
    cg: Any,
    today: dt.date,
    last_dream_date: str,
    distill_candidates: list[str],
    resolved_claude: str,
    effective_model: str,
    effective_dual_verify: bool,
    effective_max_comp_retries: int,
    effective_runner: str,
    effective_peer_bin: str | None,
    effective_peer_model: str | None,
    max_attempts: int,
    retry_delay_sec: int,
    reconcile_timeout_sec: int,
    claude_timeout_sec: int,
    hb_path: Path,
    record_failure: Any,
    as_json: bool,
) -> int:
    reconcile_rc, phase0_summary = run_reconcile(
        agent_root,
        cfg["reconcile_argv"],
        timeout_sec=reconcile_timeout_sec,
    )
    before_snapshot = cg.snapshot_repo_memory(agent_root, cfg["tier_dirs"])

    # Disable Claude Code's native auto-memory store so headless dreams never diverge
    # into ~/.claude/projects/*/memory/ outside the instance git repository.
    child_env = dict(os.environ)
    child_env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"

    attempts = max(1, int(max_attempts))
    total_attempts_used = 0
    retry_feedback: str | None = None
    gate_summary: dict[str, Any] = {"skipped": True, "reason": "0 journals distilled"}
    peer_summary: dict[str, Any] = {"skipped": True, "reason": "0 journals distilled"}

    for compress_round in range(effective_max_comp_retries + 1):
        prompt = compose_prompt(
            agent_root,
            cfg,
            today=today,
            last_dream_date=last_dream_date,
            phase0_summary=phase0_summary,
            distillation_candidates=distill_candidates,
            retry_feedback=retry_feedback,
        )
        exec_cmd = [
            resolved_claude,
            "-p",
            prompt,
            "--model",
            effective_model,
            "--output-format",
            "json",
            "--allowedTools",
            cfg["allowed_tools"],
        ]
        if not cfg["allow_mcp"]:
            exec_cmd.extend(["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}'])

        succeeded = False
        last_error = ""
        for attempt in range(1, attempts + 1):
            total_attempts_used += 1
            try:
                proc = subprocess.run(
                    exec_cmd,
                    cwd=agent_root,
                    env=child_env,
                    capture_output=True,
                    text=True,
                    timeout=claude_timeout_sec,
                    check=False,
                )
                ok_turn, err_detail = _evaluate_claude_result(proc.returncode, proc.stdout, proc.stderr)
                if ok_turn:
                    succeeded = True
                    break
                last_error = f"attempt {attempt}: {err_detail}"
            except subprocess.TimeoutExpired:
                last_error = f"attempt {attempt}: claude timed out after {claude_timeout_sec}s"
            except OSError as exc:
                last_error = f"attempt {attempt}: os error ({exc})"

            if attempt < attempts and retry_delay_sec > 0:
                time.sleep(retry_delay_sec)

        if not succeeded:
            record_failure(last_error, attempts_used=total_attempts_used, reconcile_rc=reconcile_rc)
            print(f"paf dream FAILED after {total_attempts_used} attempt(s): {last_error}", file=sys.stderr)
            return 1

        after_snapshot = cg.snapshot_repo_memory(agent_root, cfg["tier_dirs"])
        distilled_journals = cg.find_distilled_journals(before_snapshot, after_snapshot)
        if not distilled_journals:
            break

        gate_res = cg.evaluate_compression_gate(
            distilled_journals,
            before_snapshot,
            after_snapshot,
            max_retention_ratio=cfg["max_retention_ratio"],
        )
        gate_summary = gate_res.to_dict()
        peer_res = None
        failure_lines: list[str] = []

        if not gate_res.passed:
            failure_lines.extend(f"Deterministic gate: {r}" for r in gate_res.reasons)
            peer_summary = {"skipped": True, "reason": "deterministic gate failed"}
        elif effective_dual_verify:
            diff_text = cg.build_diff_text(agent_root, before_snapshot, after_snapshot)
            peer_res = cg.verify_dream_with_peer_model(
                agent_root,
                diff_text=diff_text,
                hard_entities=gate_res.extracted_entities,
                gate_result=gate_res,
                dream_runner=effective_runner,
                peer_bin=effective_peer_bin,
                peer_model=effective_peer_model,
            )
            peer_summary = peer_res.to_dict()
            if not peer_res.approved:
                failure_lines.append(f"Peer model ({peer_res.peer_family}) rejected: {peer_res.reason}")
                if peer_res.missing_invariants:
                    failure_lines.append("Peer missing invariants: " + ", ".join(peer_res.missing_invariants))
                if peer_res.distortions:
                    failure_lines.append("Peer distortions: " + ", ".join(peer_res.distortions))
        else:
            peer_summary = {"skipped": True, "reason": "dual_model_verify disabled"}

        if not failure_lines:
            break

        retry_feedback = "\n".join(f"- {ln}" for ln in failure_lines)
        if compress_round >= effective_max_comp_retries:
            dream_log = agent_root / "logs" / f"dream-{today.isoformat()}.md"
            _write_verification_failure_log(
                dream_log,
                today=today,
                cfg=cfg,
                effective_model=effective_model,
                phase0_summary=phase0_summary,
                failure_lines=failure_lines,
            )
            err_msg = "compression_verification_failed: " + "; ".join(failure_lines)
            record_failure(
                err_msg,
                attempts_used=total_attempts_used,
                reconcile_rc=reconcile_rc,
                extra={
                    "compression_gate": gate_summary,
                    "peer_verdict": peer_summary,
                    "compress_retries": compress_round,
                },
            )
            print(f"paf dream FAILED compression/peer verification: {err_msg}", file=sys.stderr)
            return 1

    # Phase 4: deterministic score and index rebuild, plus optional post-dream hooks.
    ms = _load_memory_scoring()
    score_stats = ms.run_for_agent(agent_root, write=True)
    post_hooks = _run_post_hooks(agent_root, today)

    # Phase 5: guarantee a truthful dream log and atomic heartbeat.
    dream_log = agent_root / "logs" / f"dream-{today.isoformat()}.md"
    dream_log.parent.mkdir(parents=True, exist_ok=True)
    if not dream_log.is_file():
        dream_log.write_text(
            f"# Dream Log - {today.isoformat()}\n\n"
            f"- Instance: `{cfg['instance']}` (`profile: {cfg['profile']}`, `model: {effective_model}`)\n"
            f"- Phase 0 reconcile: {phase0_summary}\n"
            "- Note: LLM consolidation turn succeeded without writing a custom dream log; "
            "fallback log generated by `paf dream`.\n"
            f"- Score stats: `{json.dumps(score_stats, sort_keys=True)}`\n",
            encoding="utf-8",
        )

    ok_ts = dt.datetime.now(dt.timezone.utc).isoformat()
    hb_payload = {
        "ran_at": ok_ts,
        "last_success_at": ok_ts,
        "date": today.isoformat(),
        "instance": cfg["instance"],
        "profile": cfg["profile"],
        "model": effective_model,
        "attempts": total_attempts_used,
        "reconcile_rc": reconcile_rc,
        "post_hooks": post_hooks,
        "compression_gate": gate_summary,
        "peer_verdict": peer_summary,
        "status": "ok",
        "score_stats": score_stats,
    }
    _atomic_write_json(hb_path, hb_payload)

    if as_json:
        print(json.dumps(hb_payload, indent=2))
    else:
        print(
            f"DREAM_OK: instance={cfg['instance']} model={effective_model} "
            f"attempts={total_attempts_used} log={dream_log.name}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=Path.cwd(), help="target agent root directory")
    parser.add_argument("--dry-run", action="store_true", help="render config and prompt without running")
    parser.add_argument("--force", action="store_true", help="ignore throttle_hours window")
    parser.add_argument("--model", default=None, help="override pinned dream model")
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--retry-delay-sec", type=int, default=DEFAULT_RETRY_DELAY_SEC)
    parser.add_argument("--claude-bin", default="claude")
    parser.add_argument("--peer-bin", default=None, help="override peer verifier CLI binary")
    parser.add_argument("--peer-model", default=None, help="override peer verifier model")
    parser.add_argument("--dream-runner", default=None, help="runner family executing dream (claude or agy)")
    parser.add_argument("--no-dual-model-verify", action="store_true", help="skip peer-model verification")
    parser.add_argument("--max-compress-retries", type=int, default=None)
    parser.add_argument("--lock-timeout-sec", type=float, default=None, help="max wait for paf-memory-write.lock")
    parser.add_argument("--reconcile-timeout-sec", type=int, default=DEFAULT_RECONCILE_TIMEOUT_SEC)
    parser.add_argument("--claude-timeout-sec", type=int, default=DEFAULT_CLAUDE_TIMEOUT_SEC)
    parser.add_argument("--network-wait-sec", type=int, default=DEFAULT_NETWORK_WAIT_SEC)
    parser.add_argument("--skip-network-check", action="store_true")
    parser.add_argument("--no-notify", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_dream(
        args.dir,
        dry_run=args.dry_run,
        force=args.force,
        model_override=args.model,
        max_attempts=args.max_attempts,
        retry_delay_sec=args.retry_delay_sec,
        claude_bin=args.claude_bin,
        reconcile_timeout_sec=args.reconcile_timeout_sec,
        claude_timeout_sec=args.claude_timeout_sec,
        network_wait_sec=args.network_wait_sec,
        skip_network_check=args.skip_network_check,
        notify=not args.no_notify,
        as_json=args.as_json,
        peer_bin=args.peer_bin,
        peer_model=args.peer_model,
        dual_model_verify=False if args.no_dual_model_verify else None,
        max_compress_retries=args.max_compress_retries,
        dream_runner=args.dream_runner,
        lock_timeout_sec=args.lock_timeout_sec,
    )


if __name__ == "__main__":
    sys.exit(main())
