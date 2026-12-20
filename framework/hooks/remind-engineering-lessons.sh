#!/bin/bash
# PreToolUse reminder: pause once per session before DB/prod commands (heredoc bodies checked for writes only).

INPUT=$(cat)
COMMAND=$(echo "$INPUT" | jq -r '.tool_input.command // empty')
SESSION=$(echo "$INPUT" | jq -r '.session_id // "nosession"')
[ -z "$COMMAND" ] && exit 0

. "$(dirname "$0")/lib/command-text.sh"

SHELL_TEXT=$(command_shell_text "$COMMAND")
BODY_TEXT=$(command_heredoc_bodies "$COMMAND")

# Command-position prefix (portable across BSD/GNU grep; avoids non-portable \b).
CMD_POS='(^|[|;&`(]|\$\()[[:space:]]*(sudo[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*'
DB_CLI="${CMD_POS}(sqlite3|psql|mysql|mysqldump|mongosh|mongo|redis-cli)([[:space:]]|$)"
INFRA="${CMD_POS}(gcloud[[:space:]]+(run|sql|scheduler)|kubectl[[:space:]]+(apply|delete|rollout)|(npx[[:space:]]+)?prisma[[:space:]]+migrate)([[:space:]]|$)"
WRITE_RE='(UPDATE[[:space:]]+.+[[:space:]]+SET|DELETE[[:space:]]+FROM|INSERT[[:space:]]+INTO|DROP[[:space:]]+TABLE|ALTER[[:space:]]+TABLE|TRUNCATE[[:space:]]+TABLE)'

RISKY=0
printf '%s\n' "$SHELL_TEXT" | grep -qiE "$DB_CLI" && RISKY=1
printf '%s\n' "$SHELL_TEXT" | grep -qiE "$INFRA"  && RISKY=1
printf '%s\n' "$BODY_TEXT"  | grep -qiE "$WRITE_RE" && RISKY=1
[ "$RISKY" = 0 ] && exit 0

# Allow read-only sqlite3 (psql/mysql still trigger once per session).
OTHER_CLI="${CMD_POS}(psql|mysql|mysqldump|mongosh|mongo|redis-cli)([[:space:]]|$)"
if printf '%s\n' "$SHELL_TEXT" | grep -qiE "${CMD_POS}sqlite3([[:space:]]|$)" \
   && ! printf '%s\n' "$SHELL_TEXT" | grep -qiE "$OTHER_CLI" \
   && ! printf '%s\n' "$SHELL_TEXT" | grep -qiE "$INFRA" \
   && ! printf '%s\n%s\n' "$SHELL_TEXT" "$BODY_TEXT" | grep -qiE '(UPDATE|DELETE|INSERT|DROP|ALTER|REPLACE|VACUUM)'; then
  exit 0
fi

MARKER="${TMPDIR:-/tmp}/lessons-reminded-${SESSION}"
[ -f "$MARKER" ] && exit 0
touch "$MARKER"

FACTORY_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

cat >&2 <<EOF
PAUSED (once per session): this command touches a DB / prod surface.
Before re-running it, read the matching sections of
${FACTORY_ROOT}/framework/ENGINEERING-LESSONS.md (驗證紀律 / 變更範圍紀律 /
設計判斷 — e.g. batch verify 100% never sample; DELETE WHERE bound to this
operation's scope; schema migration before deploy) and state which lessons
apply to what you are about to do. Then re-run the command — it will pass.
EOF
exit 2
