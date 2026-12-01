#!/bin/bash
# PreToolUse guard for Bash: a command that only waits must not hold the conversation.
#
# Measured on the LIS instance (494 sessions, 2026-11-10 to 2026-12-01): 34% of all
# foreground Bash time was sleep and polling loops, and 19% was dual-model review and
# fact-check runs. While such a command runs in the foreground the session cannot answer
# the user. Run in the background, the harness re-invokes the session when it exits.
#
# Blocks (exit 2) a foreground Bash call that is one of:
#   - sleeps adding up to 30 seconds or more
#   - a for/while/until loop that contains a sleep of 5 seconds or more
#   - a known waiter: gh run watch, gh pr checks --watch, kubectl rollout status,
#     kubectl wait, paf ship / drive-consensus / merge-consensus / watch-prs,
#     paf factcheck with --tier standard or high
#
# Passes when the call already has run_in_background, when the command carries
# PAF_FOREGROUND_WAIT=1, and in a headless run (`claude -p`), where no later turn
# exists to receive the result. Receives the PreToolUse JSON on stdin.

INPUT=$(cat)
COMMAND=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // empty')
[ -z "$COMMAND" ] && exit 0
BACKGROUND=$(printf '%s' "$INPUT" | jq -r '.tool_input.run_in_background // false')
[ "$BACKGROUND" = "true" ] && exit 0
printf '%s' "$COMMAND" | grep -q 'PAF_FOREGROUND_WAIT=1' && exit 0

# Headless: the claude process that spawned this hook was started with -p / --print.
# PAF_HOOK_PARENT_ARGS lets the test state the parent's arguments.
if [ -n "${PAF_HOOK_PARENT_ARGS+x}" ]; then
  ARGS="$PAF_HOOK_PARENT_ARGS"
else
  ARGS=""
  pid=$PPID
  for _ in 1 2 3 4; do
    [ -z "$pid" ] || [ "$pid" -le 1 ] 2>/dev/null && break
    a=$(ps -o args= -p "$pid" 2>/dev/null)
    ARGS="$ARGS
$a"
    pid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
  done
fi
printf '%s' "$ARGS" | grep -qE '(^|[[:space:]])(-p|--print)([[:space:]=]|$)' && exit 0

REASON=$(python3 - "$COMMAND" <<'PY'
import re
import sys

cmd = sys.argv[1]
# Text inside heredocs and quotes is data, not something this shell runs.
cmd = re.sub(r"<<-?\s*['\"]?(\w+)['\"]?.*?\n\1\b", " ", cmd, flags=re.S)
cmd = re.sub(r"'[^']*'", " ", cmd)
cmd = re.sub(r'"[^"]*"', " ", cmd)

UNIT = {"": 1, "s": 1, "m": 60, "h": 3600}
sleeps = [float(n) * UNIT[u] for n, u in re.findall(r"(?:^|[\s;&|(])sleep\s+(\d+(?:\.\d+)?)([smh]?)\b", cmd)]
loop = re.search(r"(?:^|[\s;&|(])(for|while|until)\s", cmd) is not None

waiters = [
    (r"\bgh\s+run\s+watch\b", "gh run watch"),
    (r"\bgh\s+pr\s+checks\b[^;&|]*--watch", "gh pr checks --watch"),
    (r"\bkubectl\b[^;&|]*\brollout\s+status\b", "kubectl rollout status"),
    (r"\bkubectl\b[^;&|]*\swait\s", "kubectl wait"),
    (r"\bpaf\s+(ship|drive-consensus|merge-consensus|watch-prs)\b", "a paf consensus run"),
    (r"\bpaf\s+factcheck\b[^;&|]*--tier[ =](standard|high)", "a dual-model paf factcheck"),
]
for pattern, name in waiters:
    if re.search(pattern, cmd):
        print(name)
        sys.exit(0)
if loop and any(s >= 5 for s in sleeps):
    print("a polling loop with sleep")
elif sum(sleeps) >= 30:
    print(f"sleep for {int(sum(sleeps))} seconds")
PY
)
[ -z "$REASON" ] && exit 0

cat >&2 <<EOF
BLOCKED: this command is $REASON, and in the foreground it holds the conversation until it ends.
Run the same command with run_in_background: true. You are re-invoked when it exits, so do not
poll it. Until then, carry on with work that does not depend on it, or answer the user.
If this wait really has to be in the foreground, put PAF_FOREGROUND_WAIT=1 in front of the command.
EOF
exit 2
