#!/bin/bash
# PreToolUse guard for `git push`: block force-push, `--no-verify`, and protected branches.
# Fail-safe: defaults to strict product-repo policy whenever origin repo identity is unknown.

INPUT=$(cat)
COMMAND=$(echo "$INPUT" | jq -r '.tool_input.command // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')
[ -z "$COMMAND" ] && exit 0

# Origin repo names allowed to push `main` directly (override/extend via AGENT_PERSONAL_REPOS).
PERSONAL_REPOS='project-agent-factory|agent-waves|vibrant-america-working-agent|industry-intel-code-agent|job-applier-code-agent|vibrant-america-auto'
[ -n "${AGENT_PERSONAL_REPOS:-}" ] && PERSONAL_REPOS="$PERSONAL_REPOS|$AGENT_PERSONAL_REPOS"
EXTRA_PROTECTED='stage_test'

# Inspect only executable `git push` segments (drop heredoc bodies via command-text.sh).
. "$(dirname "$0")/lib/command-text.sh"
PUSH_SEGS=$(command_shell_text "$COMMAND" | tr ';&|\n' '\n\n\n\n' \
  | grep -E '(^|[[:space:]])git([[:space:]]|$)' \
  | grep -E '(^|[[:space:]])push([[:space:]]|$)')

if [ -n "$PUSH_SEGS" ]; then
  if echo "$PUSH_SEGS" | grep -qE '(--force-with-lease|--force|[[:space:]]-f([[:space:]]|$))' \
     || echo "$PUSH_SEGS" | grep -qE '[[:space:]]\+[A-Za-z0-9_./*-]+(:[A-Za-z0-9_./*-]+)?([[:space:]]|$)'; then
    echo "BLOCKED: force push 不允許（含 --force / --force-with-lease / -f / +refspec）。" >&2
    exit 2
  fi
  if echo "$PUSH_SEGS" | grep -qE '(^|[[:space:]])--no-verify([[:space:]]|$)'; then
    echo "BLOCKED: git push --no-verify 會跳過 pre-push 守門（build + Nest DI smoke）。守門失敗就修好再推；真要跳過請 Leo 自己在終端執行。" >&2
    exit 2
  fi
fi

# Target dir precedence: `git -C` on push > last `cd` before push > session cwd.
PUSH_C=$(echo "$PUSH_SEGS" | grep -oE 'git[[:space:]]+-C[[:space:]]+[^[:space:]]+' | head -1 | awk '{print $3}')
if [ -n "$PUSH_C" ]; then
  REPO_DIR="$PUSH_C"
else
  REPO_DIR=$(command_shell_text "$COMMAND" | tr ';&|\n' '\n\n\n\n' \
    | awk '/(^|[[:space:]])git([[:space:]]|$)/ && /(^|[[:space:]])push([[:space:]]|$)/ {exit} {print}' \
    | grep -oE '^[[:space:]]*cd[[:space:]]+[^[:space:]]+' | tail -1 | awk '{print $NF}')
fi
[ -z "$REPO_DIR" ] && REPO_DIR="$CWD"
REPO_DIR="${REPO_DIR/#\~/$HOME}"

ORIGIN=$(git -C "$REPO_DIR" remote get-url origin 2>/dev/null)
REPO_NAME=$(basename "${ORIGIN%.git}" 2>/dev/null)

STRICT_NAMES="main|master|staging|develop${EXTRA_PROTECTED:+|$EXTRA_PROTECTED}"
PERSONAL_NAMES="master|staging|develop${EXTRA_PROTECTED:+|$EXTRA_PROTECTED}"
PERSONAL_BLOCK="push([[:space:]]+[^[:space:]]+)*[[:space:]]+($PERSONAL_NAMES)([[:space:]]|$|:)"
WORKREPO_BLOCK="push([[:space:]]+[^[:space:]]+)*[[:space:]]+($STRICT_NAMES)([[:space:]]|$|:)"

if [ -n "$REPO_NAME" ] && echo "$REPO_NAME" | grep -qE "^($PERSONAL_REPOS)$"; then
  if echo "$PUSH_SEGS" | grep -qE "$PERSONAL_BLOCK"; then
    echo "BLOCKED: 不能直接 push 到 master/staging/develop。" >&2
    exit 2
  fi
else
  if echo "$PUSH_SEGS" | grep -qE "$WORKREPO_BLOCK"; then
    echo "BLOCKED: 產品 repo 不允許直接 push main/master/staging（改開 PR，只能 push 自己的 feature/bugfix 分支）。" >&2
    exit 2
  fi
fi

exit 0
