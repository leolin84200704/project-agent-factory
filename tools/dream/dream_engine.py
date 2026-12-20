#!/usr/bin/env python3
"""Unified 6-phase incremental memory consolidation engine (`paf dream`).

Replaces per-instance copied `run-dream.sh` and `dream.md` scripts with one canonical,
config-driven runner backed by `.agent-factory/instance.json`.

Usage:
  python3 tools/dream/dream_engine.py --dir /path/to/agent --dry-run
  python3 tools/dream/dream_engine.py --dir /path/to/agent [--force] [--model opus]
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

TOOL_DIR = Path(__file__).resolve().parent
FACTORY_ROOT = TOOL_DIR.parent.parent
PAF_BIN = FACTORY_ROOT / "bin" / "paf"
BASE_PROMPT_PATH = TOOL_DIR / "base_prompt.md"
MEMORY_SCORING_PATH = FACTORY_ROOT / "framework" / "scripts" / "memory_scoring.py"

DEFAULT_DREAM_MODEL = "opus"
DEFAULT_ALLOWED_TOOLS = "Read,Write,Edit,Glob,Grep,Bash"
DEFAULT_MAX_WORKING_SET = 40
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_DELAY_SEC = 30
DEFAULT_RECONCILE_TIMEOUT_SEC = 180
DEFAULT_CLAUDE_TIMEOUT_SEC = 1800
DREAM_LOG_DATE_RE = re.compile(r"^dream-(\d{4}-\d{2}-\d{2})\.(?:md|log)$")
HEARTBEAT_REL = Path("logs") / ".dream-heartbeat.json"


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

    model = str(dream_raw.get("model") or DEFAULT_DREAM_MODEL).strip() or DEFAULT_DREAM_MODEL
    allowed_tools = str(dream_raw.get("allowed_tools") or DEFAULT_ALLOWED_TOOLS).strip() or DEFAULT_ALLOWED_TOOLS
    max_ws = dream_raw.get("max_working_set", DEFAULT_MAX_WORKING_SET)
    if not isinstance(max_ws, int) or isinstance(max_ws, bool) or max_ws <= 0:
        max_ws = DEFAULT_MAX_WORKING_SET

    tier_rel = {
        k: Path(v).relative_to(agent_root).as_posix()
        for k, v in scoring_cfg["tier_dirs"].items()
    }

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
        "max_working_set": max_ws,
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
        try:
            hb = json.loads(hb_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            hb = {}
        if isinstance(hb, dict) and hb.get("status") == "ok" and isinstance(hb.get("ran_at"), str):
            try:
                last_dt = dt.datetime.fromisoformat(hb["ran_at"].replace("Z", "+00:00"))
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
        # A recorded failed heartbeat never suppresses retries via log mtime fallback.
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
) -> str:
    template = BASE_PROMPT_PATH.read_text(encoding="utf-8")
    never_forget_str = ", ".join(cfg["never_forget"]) if cfg["never_forget"] else "none"
    tier_str = ", ".join(f"{k}={v}" for k, v in sorted(cfg["tier_dirs"].items()))
    hooks_lines = (
        "\n".join(f"- {h}" for h in cfg["domain_hooks"])
        if cfg["domain_hooks"]
        else "- None declared in `.agent-factory/instance.json`."
    )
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
        "{{PHASE0_SUMMARY}}": phase0_summary,
        "{{DOMAIN_HOOKS}}": hooks_lines,
        "{{FACTORY_ROOT}}": str(FACTORY_ROOT),
        "{{PAF_BIN}}": str(PAF_BIN),
    }
    rendered = template
    for key, value in replacements.items():
        rendered = rendered.replace(key, value)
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


def _resolve_executable(binary: str) -> str | None:
    if os.path.sep in binary:
        p = Path(binary).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    return shutil.which(binary)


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
    as_json: bool = False,
) -> int:
    agent_root = agent_root.expanduser().resolve()
    if not agent_root.is_dir():
        print(f"paf dream ERROR: directory does not exist: {agent_root}", file=sys.stderr)
        return 1

    now_utc = dt.datetime.now(dt.timezone.utc)
    today = dt.date.today()
    cfg = load_dream_config(agent_root)
    effective_model = (model_override or cfg["model"]).strip() or DEFAULT_DREAM_MODEL
    last_dream_date = find_last_dream_date(agent_root, today)
    throttled, throttle_reason = check_throttle(agent_root, cfg["throttle_hours"], now_utc)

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
        )
        payload = {
            "status": "dry_run",
            "agent_root": str(agent_root),
            "instance": cfg["instance"],
            "profile": cfg["profile"],
            "index_style": cfg["index_style"],
            "model": effective_model,
            "env_overrides": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
            "throttled": throttled and not force,
            "throttle_reason": throttle_reason,
            "reconcile_argv": cfg["reconcile_argv"],
            "never_forget": cfg["never_forget"],
            "domain_hooks": cfg["domain_hooks"],
            "command": [
                claude_bin,
                "-p",
                "<composed_prompt>",
                "--model",
                effective_model,
                "--allowedTools",
                cfg["allowed_tools"],
            ],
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
    resolved_claude = _resolve_executable(claude_bin)
    if resolved_claude is None:
        _atomic_write_json(
            hb_path,
            {
                "ran_at": now_utc.isoformat(),
                "date": today.isoformat(),
                "instance": cfg["instance"],
                "profile": cfg["profile"],
                "model": effective_model,
                "status": "failed",
                "error": f"claude_not_found:{claude_bin}",
            },
        )
        print(f"paf dream FATAL: claude CLI not found ({claude_bin})", file=sys.stderr)
        return 1

    reconcile_rc, phase0_summary = run_reconcile(
        agent_root,
        cfg["reconcile_argv"],
        timeout_sec=reconcile_timeout_sec,
    )
    prompt = compose_prompt(
        agent_root,
        cfg,
        today=today,
        last_dream_date=last_dream_date,
        phase0_summary=phase0_summary,
    )

    # Disable Claude Code's native auto-memory store so headless dreams never diverge
    # into ~/.claude/projects/*/memory/ outside the instance git repository.
    child_env = dict(os.environ)
    child_env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"

    attempts = max(1, int(max_attempts))
    succeeded = False
    last_error = ""
    attempts_used = 0

    for attempt in range(1, attempts + 1):
        attempts_used = attempt
        try:
            proc = subprocess.run(
                [
                    resolved_claude,
                    "-p",
                    prompt,
                    "--model",
                    effective_model,
                    "--allowedTools",
                    cfg["allowed_tools"],
                ],
                cwd=agent_root,
                env=child_env,
                capture_output=True,
                text=True,
                timeout=claude_timeout_sec,
                check=False,
            )
            combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
            if proc.returncode == 0 and "API Error" not in combined:
                succeeded = True
                break
            last_error = f"attempt {attempt}: exit={proc.returncode} output={combined.strip()[-300:]}"
        except subprocess.TimeoutExpired:
            last_error = f"attempt {attempt}: claude timed out after {claude_timeout_sec}s"
        except OSError as exc:
            last_error = f"attempt {attempt}: os error ({exc})"

        if attempt < attempts and retry_delay_sec > 0:
            time.sleep(retry_delay_sec)

    if not succeeded:
        _atomic_write_json(
            hb_path,
            {
                "ran_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "date": today.isoformat(),
                "instance": cfg["instance"],
                "profile": cfg["profile"],
                "model": effective_model,
                "attempts": attempts_used,
                "reconcile_rc": reconcile_rc,
                "status": "failed",
                "error": last_error,
            },
        )
        print(f"paf dream FAILED after {attempts_used} attempt(s): {last_error}", file=sys.stderr)
        return 1

    # Phase 4: deterministic score and index rebuild.
    ms = _load_memory_scoring()
    score_stats = ms.run_for_agent(agent_root, write=True)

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

    hb_payload = {
        "ran_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "date": today.isoformat(),
        "instance": cfg["instance"],
        "profile": cfg["profile"],
        "model": effective_model,
        "attempts": attempts_used,
        "reconcile_rc": reconcile_rc,
        "status": "ok",
        "score_stats": score_stats,
    }
    _atomic_write_json(hb_path, hb_payload)

    if as_json:
        print(json.dumps(hb_payload, indent=2))
    else:
        print(
            f"DREAM_OK: instance={cfg['instance']} model={effective_model} "
            f"attempts={attempts_used} log={dream_log.name}"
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
    parser.add_argument("--reconcile-timeout-sec", type=int, default=DEFAULT_RECONCILE_TIMEOUT_SEC)
    parser.add_argument("--claude-timeout-sec", type=int, default=DEFAULT_CLAUDE_TIMEOUT_SEC)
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
        as_json=args.as_json,
    )


if __name__ == "__main__":
    sys.exit(main())
