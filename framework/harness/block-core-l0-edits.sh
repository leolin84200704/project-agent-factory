#!/bin/bash
# Global PreToolUse guard preventing any agent session from editing or overwriting
# the L0 human-only constitution at project-agent-factory/CORE.md.
#
# Uses python3 directly (no jq dependency) and fails closed if python3 is unavailable
# or the hook payload is malformed JSON.

REASON="BLOCKED: project-agent-factory/CORE.md is Leo's immutable L0 baseline and may only be modified directly by Leo outside agent sessions."

PYTHON_BIN=$(command -v python3 2>/dev/null || true)
if [ -z "$PYTHON_BIN" ] && [ -x /usr/bin/python3 ]; then
  PYTHON_BIN=/usr/bin/python3
fi

if [ -z "$PYTHON_BIN" ]; then
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s (python3 unavailable; failing closed)"}}\n' "$REASON"
  exit 0
fi

IFS= read -r -d '' SCRIPT <<'PY' || true
import json
import os
import re
import sys

reason = sys.argv[1]


def deny(msg: str) -> None:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": msg,
                }
            }
        )
    )
    sys.exit(0)


raw = sys.stdin.read()
if not raw.strip():
    sys.exit(0)

try:
    payload = json.loads(raw)
except ValueError:
    deny(f"{reason} (malformed PreToolUse JSON; failing closed)")

if not isinstance(payload, dict):
    deny(f"{reason} (non-object PreToolUse JSON; failing closed)")

tool = str(payload.get("tool_name") or "").strip()
tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
cwd = str(payload.get("cwd") or "").strip() or os.getcwd()


def is_protected_core_path(fp: str, base_dir: str) -> bool:
    joined = fp if os.path.isabs(fp) else os.path.join(base_dir, fp)
    for cand in (os.path.normpath(joined), os.path.realpath(joined)):
        if cand.lower().endswith("/project-agent-factory/core.md"):
            return True
    return False


if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
    for key in ("file_path", "path", "notebook_path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip() and is_protected_core_path(val.strip(), cwd):
            deny(reason)
    sys.exit(0)

if tool == "Bash":
    cmd = str(tool_input.get("command") or "")
    if not cmd.strip():
        sys.exit(0)

    cwd_real = os.path.realpath(cwd).lower()
    in_paf = cwd_real.endswith("/project-agent-factory") or "/project-agent-factory/" in cwd_real
    cmd_lower = cmd.lower()
    mentions_core_token = bool(
        re.search(r"(^|[\s\"'=/(\[,:])core\.md($|[\s\"';)|&\]])", cmd, re.IGNORECASE)
    )
    mentions_paf = "project-agent-factory" in cmd_lower
    targets_paf_core = ("project-agent-factory/core.md" in cmd_lower) or (
        mentions_core_token and (in_paf or mentions_paf)
    )
    if not targets_paf_core:
        sys.exit(0)

    write_ops = (
        r"(?:>>?|<>)\s*[^\n;|&]*core\.md",
        r"\b(?:tee|rm|mv|cp|truncate|dd|install|ln|chmod|chown|touch|ed|ex|vi|vim|nano|patch)\b",
        r"\b(?:sed|perl|awk|ruby)\b[^\n;|&]*(?:\s-[a-zA-Z]*i|\s--in-place)",
        r"\b(?:python|python3|node|ruby|perl|php)\b.*(?:\bopen\s*\([^)]*['\"](?:[wax]|r\+)|\.write\s*\(|write_text|write_bytes|unlink|rename|replace|truncate|shutil\.|os\.remove|os\.replace|fs\.write|File\.write)",
        r"\bgit\b[^\n;|&]*\b(?:checkout|restore|apply|reset|rm|mv|revert|am|cherry-pick)\b",
    )
    if any(re.search(pat, cmd, re.IGNORECASE | re.DOTALL) for pat in write_ops):
        deny(reason)

sys.exit(0)
PY

exec "$PYTHON_BIN" -c "$SCRIPT" "$REASON"
