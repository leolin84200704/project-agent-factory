#!/bin/bash
# PreToolUse guard: validate new or modified journal/*.md files via journal_hygiene.py.

set -euo pipefail

HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECKER="${HOOK_DIR}/../checks/journal_hygiene.py"
if [ ! -f "$CHECKER" ] && [ -n "${PAF_FACTORY_ROOT:-}" ]; then
  CHECKER="${PAF_FACTORY_ROOT}/framework/checks/journal_hygiene.py"
fi
[ -f "$CHECKER" ] || exit 0

exec python3 -c '
import importlib.util
import json
import os
import sys
from pathlib import Path

checker_path = Path(sys.argv[1]).resolve()
raw = sys.stdin.read()
if not raw.strip():
    sys.exit(0)
try:
    payload = json.loads(raw)
except ValueError:
    sys.exit(0)

if not isinstance(payload, dict):
    sys.exit(0)

tool_name = str(payload.get("tool_name") or "").strip()
tool_input = payload.get("tool_input")
if not isinstance(tool_input, dict):
    sys.exit(0)

file_raw = tool_input.get("file_path") or tool_input.get("path") or ""
if not isinstance(file_raw, str) or not file_raw.strip():
    sys.exit(0)

cwd = str(payload.get("cwd") or os.getcwd())
target = Path(file_raw)
if not target.is_absolute():
    target = Path(cwd) / target
target = Path(os.path.abspath(str(target)))

if target.suffix.lower() != ".md" or target.name.startswith("_"):
    sys.exit(0)
if target.parent.name != "journal":
    sys.exit(0)
if target.parent.parent.name == "archive":
    sys.exit(0)

repo = target.parent.parent
cur = repo
while True:
    if (cur / ".agent-verify.json").is_file() or (cur / ".git").exists() or (cur / ".agent-factory").is_dir():
        repo = cur
        break
    if cur.parent == cur:
        break
    cur = cur.parent

candidate = None
is_existing_edit = False

if "content" in tool_input and isinstance(tool_input["content"], str):
    candidate = tool_input["content"]
elif tool_name == "Edit" or ("old_string" in tool_input and "new_string" in tool_input):
    if not target.is_file():
        sys.exit(0)
    existing = target.read_text(encoding="utf-8")
    old_s = tool_input.get("old_string")
    new_s = tool_input.get("new_string")
    if not isinstance(old_s, str) or not isinstance(new_s, str) or old_s not in existing:
        sys.exit(0)
    candidate = existing.replace(old_s, new_s) if tool_input.get("replace_all") else existing.replace(old_s, new_s, 1)
    is_existing_edit = True
elif tool_name == "MultiEdit" or isinstance(tool_input.get("edits"), list):
    if not target.is_file():
        sys.exit(0)
    buf = target.read_text(encoding="utf-8")
    for item in tool_input.get("edits") or []:
        if not isinstance(item, dict):
            sys.exit(0)
        old_s = item.get("old_string")
        new_s = item.get("new_string")
        if not isinstance(old_s, str) or not isinstance(new_s, str) or old_s not in buf:
            sys.exit(0)
        buf = buf.replace(old_s, new_s) if item.get("replace_all") else buf.replace(old_s, new_s, 1)
    candidate = buf
    is_existing_edit = True
elif target.is_file():
    candidate = target.read_text(encoding="utf-8")
    is_existing_edit = True

if candidate is None:
    sys.exit(0)

spec = importlib.util.spec_from_file_location("paf_journal_hygiene_hook", checker_path)
if spec is None or spec.loader is None:
    sys.exit(0)
jh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jh)

ok, findings = jh.check_journal_content(
    repo,
    target,
    candidate,
    respect_enforce_since=is_existing_edit,
)
if ok:
    sys.exit(0)

sys.stderr.write(f"BLOCKED (journal_hygiene): {target} failed {len(findings)} check(s):\n")
for item in findings:
    rule = item["rule"]
    msg = item["message"]
    sys.stderr.write(f"  - [{rule}] {msg}\n")
sys.exit(2)
' "$CHECKER"
