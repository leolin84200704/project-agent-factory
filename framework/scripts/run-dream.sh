#!/bin/bash
# Thin compatibility wrapper delegating to the canonical `paf dream` engine
# in project-agent-factory/tools/dream/dream_engine.py.
set -euo pipefail

AGENT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FACTORY_ROOT=""
for cand in \
    "$(cd "$(dirname "$0")/../.." && pwd)" \
    "$HOME/src/project-agent-factory" \
    "$HOME/personal_project/project-agent-factory"; do
    if [[ -f "$cand/bin/paf" && -f "$cand/tools/dream/dream_engine.py" ]]; then
        FACTORY_ROOT="$cand"
        break
    fi
done

if [[ -z "$FACTORY_ROOT" ]]; then
    echo "FATAL: project-agent-factory not found (checked ~/src and ~/personal_project)" >&2
    exit 1
fi

ARGS=(dream --dir "$AGENT_ROOT")
if [[ -n "${DREAM_MODEL:-}" ]]; then
    ARGS+=(--model "$DREAM_MODEL")
fi

for arg in "$@"; do
    if [[ "$arg" == "--dry" ]]; then
        ARGS+=(--dry-run)
    else
        ARGS+=("$arg")
    fi
done

exec python3 "$FACTORY_ROOT/bin/paf" "${ARGS[@]}"
