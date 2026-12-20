#!/bin/bash
# PreToolUse guard for human-only files and verification assets (eval tasks, hooks, githooks, graders).
#
# Policy:
# 1. HUMAN-ONLY FILES (`human_only_files` in `.agent-verify.json`, such as L0 `CORE.md`):
#    Unconditionally hard-blocked (exit 2, no retry marker) in both interactive and autonomous
#    sessions. Only the repository owner may edit these files directly outside agent tools.
# 2. VERIFICATION ASSETS:
#    Adding a new asset is free. Modifying an existing asset pauses once per session+file (exit 2)
#    and requires explicit human approval before retrying. Under PAF_AUTONOMOUS=1, modifying
#    existing verification assets is hard-blocked.

INPUT=$(cat)
FILE=$(echo "$INPUT" | jq -r '.tool_input.file_path // .tool_input.path // .tool_input.notebook_path // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
SESSION=$(echo "$INPUT" | jq -r '.session_id // "nosession"')
[ -z "$FILE" ] && exit 0

BASE_DIR="${CWD:-$PWD}"
ABS_FILE=$(python3 -c 'import os, sys; base, p = sys.argv[1], sys.argv[2]; print(os.path.abspath(p if os.path.isabs(p) else os.path.join(base, p)))' "$BASE_DIR" "$FILE")

# 1. Check whether the target file is declared in `human_only_files` (working tree or HEAD).
if python3 - "$ABS_FILE" <<'PY'
import json, os, re, subprocess, sys
from pathlib import Path

target_abs = Path(os.path.abspath(sys.argv[1]))
target_real = Path(os.path.realpath(sys.argv[1]))

def find_root(start: Path) -> Path | None:
    cur = start if start.is_dir() else start.parent
    while True:
        if (cur / ".agent-verify.json").is_file() or (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent

def extract_human_only(raw_text: str) -> set[str] | None:
    try:
        data = json.loads(raw_text)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    items = data.get("human_only_files")
    if items is None:
        return set()
    if not isinstance(items, list):
        return None
    out: set[str] = set()
    for item in items:
        if not isinstance(item, str) or not item.strip():
            return None
        out.add(re.sub(r"^(?:\./)+", "", item.strip()))
    return out

for candidate in {target_abs, target_real}:
    root = find_root(candidate)
    if root is None:
        continue
    root_real = Path(os.path.realpath(root))
    try:
        rel = candidate.relative_to(root).as_posix()
    except ValueError:
        try:
            rel = Path(os.path.realpath(candidate)).relative_to(root_real).as_posix()
        except ValueError:
            continue

    protected: set[str] = set()
    malformed = False
    cfg_file = root / ".agent-verify.json"
    if cfg_file.is_file():
        try:
            parsed_wt = extract_human_only(cfg_file.read_text(encoding="utf-8"))
        except OSError:
            parsed_wt = None
        if parsed_wt is None:
            malformed = True
        else:
            protected |= parsed_wt
    if (root / ".git").exists():
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_INDEX_FILE",
                "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_PREFIX",
            }
        }
        res = subprocess.run(
            ["git", "-C", str(root), "show", "HEAD:.agent-verify.json"],
            capture_output=True,
            text=True,
            env=env,
        )
        if res.returncode == 0:
            parsed_head = extract_human_only(res.stdout)
            if parsed_head is None:
                malformed = True
            else:
                protected |= parsed_head

    # macOS APFS is case-insensitive by default, so `core.md` overwrites `CORE.md` on disk.
    if sys.platform == "darwin":
        is_protected = rel.lower() in {p.lower() for p in protected}
        is_verify_cfg = rel.lower() == ".agent-verify.json"
    else:
        is_protected = rel in protected
        is_verify_cfg = rel == ".agent-verify.json"

    if is_protected or (malformed and not is_verify_cfg):
        sys.exit(0)

sys.exit(1)
PY
then
  echo "BLOCKED (human-only file): $ABS_FILE is declared in human_only_files and may only be edited directly by Leo outside agent sessions." >&2
  exit 2
fi

PROTECTED_RE='(/eval-tasks/[^/]+\.md$|/hooks/[^/]+\.sh$|/githooks/(pre-commit|pre-push|install\.sh|lib/[^/]+\.sh)$|/run-regression\.py$|/\.agent-verify\.json$|/\.github/workflows/[^/]+\.ya?ml$|/bin/paf$|/dune_lint\.py$|/paf_watcher\.py$|/\.config/paf/consensus\.key$)'
echo "$ABS_FILE" | grep -qE "$PROTECTED_RE" || exit 0

# New file -> allowed. What needs protection is mutation of existing assertions.
[ ! -e "$ABS_FILE" ] && exit 0

# In unattended autonomous loops (PAF_AUTONOMOUS=1), never allow self-modifying
# verification contracts, workflows, or hooks to turn red gates green.
if [ "${PAF_AUTONOMOUS:-0}" = "1" ]; then
  echo "BLOCKED (PAF_AUTONOMOUS=1): autonomous loops may not modify existing verification asset $ABS_FILE." >&2
  exit 2
fi

KEY=$(printf '%s' "$ABS_FILE" | shasum | cut -c1-12)
MARKER="${TMPDIR:-/tmp}/verif-asset-ok-${SESSION}-${KEY}"
[ -f "$MARKER" ] && exit 0
touch "$MARKER"

cat >&2 <<EOF
PAUSED (once per file per session): $ABS_FILE is a verification asset — part of
the reward signal that judges the agent's own work (eval task / hook / grader).
Modifying existing assertions weakens the evidence unless a human approved it.
If Leo explicitly approved this exact change, state so and re-run — it will
pass. Otherwise stop and propose the change instead of applying it.
After any eval-task/grader edit, re-validate the grader:
  python3 scripts/run-regression.py --check {task-id} --answer "{known-good}"
EOF
exit 2
