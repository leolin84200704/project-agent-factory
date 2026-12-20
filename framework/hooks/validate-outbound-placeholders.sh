#!/bin/bash
# PreToolUse guard: pause once per distinct outbound text containing unfilled placeholders (TBD/TODO/[...]).

INPUT=$(cat)
SESSION=$(echo "$INPUT" | jq -r '.session_id // "nosession"')
TEXT=$(echo "$INPUT" | jq -r '
  .tool_input // {} | paths(scalars) as $p
  | select(($p[-1] | tostring | test("(?i)(^|_)(id|ids|cloudId|messageId|channel|channel_id|thread_ts|issueIdOrKey|uri|url)$")) | not)
  | getpath($p) | strings')
[ -z "$TEXT" ] && exit 0

HIT=$(printf '%s\n' "$TEXT" | perl -ne '
  if (/\bTBD\b|\bTODO\b|\bFIXME\b|\bXXX+\b|\[\s*(\.\.\.|…)\s*\]|\[(insert|fill|placeholder|your |name of|date of|tbc)[^\]]*\]|<<[^>]*>>|\{\{[^}]*\}\}/i) {
    s/^\s+//; print substr($_, 0, 160); exit 0 }
  END { exit 1 }')
[ -z "$HIT" ] && exit 0

KEY=$(printf '%s' "$TEXT" | shasum | cut -c1-12)
MARKER="${TMPDIR:-/tmp}/outbound-placeholder-ok-${SESSION}-${KEY}"
[ -f "$MARKER" ] && exit 0
touch "$MARKER"

cat >&2 <<MSG
PAUSED: this text is about to reach other people and contains what looks like
an unfilled placeholder:
  ${HIT}
Open decisions go in the report to Leo, not inside the outgoing text
(INCIDENT-20261013 R7). Either resolve it (fill it in, or drop the sentence),
or, if the literal is intentional, say so and re-run the same call; it will pass.
MSG
exit 2
