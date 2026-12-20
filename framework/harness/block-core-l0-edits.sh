#!/bin/bash
# Global PreToolUse guard preventing any agent session from editing or overwriting
# the L0 human-only constitution at project-agent-factory/CORE.md.

INPUT=$(cat)

jqr() { printf '%s' "$INPUT" | jq -r "$1" 2>/dev/null; }

TOOL=$(jqr '.tool_name // empty')
CWD=$(jqr '.cwd // empty')
[ -z "$CWD" ] && CWD="$PWD"

deny() {
  jq -cn --arg r "$1" \
    '{hookSpecificOutput:{hookEventName:"PreToolUse",permissionDecision:"deny",permissionDecisionReason:$r}}' \
    2>/dev/null \
    || printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}' "$1"
  exit 0
}

REASON="BLOCKED: project-agent-factory/CORE.md is Leo's immutable L0 baseline and may only be modified directly by Leo outside agent sessions."

case "$TOOL" in
  Edit|Write|MultiEdit|NotebookEdit)
    FILE=$(jqr '.tool_input.file_path // .tool_input.path // .tool_input.notebook_path // empty')
    if [ -n "$FILE" ]; then
      if python3 - "$CWD" "$FILE" <<'PY'
import os, sys
cwd, fp = sys.argv[1], sys.argv[2]
joined = fp if os.path.isabs(fp) else os.path.join(cwd, fp)
for cand in (os.path.normpath(joined), os.path.realpath(joined)):
    if cand.lower().endswith("/project-agent-factory/core.md"):
        sys.exit(0)
sys.exit(1)
PY
      then
        deny "$REASON"
      fi
    fi
    ;;
  Bash)
    CMD=$(jqr '.tool_input.command // empty')
    if [ -n "$CMD" ]; then
      if python3 - "$CWD" "$CMD" <<'PY'
import os, re, sys
cwd, cmd = os.path.realpath(sys.argv[1]), sys.argv[2]
in_paf = cwd.lower().endswith("/project-agent-factory") or "/project-agent-factory/" in cwd.lower()
mentions_core = ("project-agent-factory/core.md" in cmd.lower()) or (
    in_paf and bool(re.search(r"(^|[\s\"'=/])core\.md($|[\s\"';)|&])", cmd, re.IGNORECASE))
)
if not mentions_core:
    sys.exit(1)
write_ops = (
    r"(?:>|>>)\s*[^\n;|&]*core\.md",
    r"\b(?:tee|rm|mv|cp)\b[^\n;|&]*core\.md",
    r"\b(?:sed|perl)\b[^\n;|&]*\s-[a-zA-Z]*i[^\n;|&]*core\.md",
)
if any(re.search(pat, cmd, re.IGNORECASE) for pat in write_ops):
    sys.exit(0)
sys.exit(1)
PY
      then
        deny "$REASON"
      fi
    fi
    ;;
esac

exit 0
