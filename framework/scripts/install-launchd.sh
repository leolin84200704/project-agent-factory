#!/bin/bash
# Generate and install the machine-local dream launchd job derived from $AGENT_ROOT.
set -euo pipefail

STATUS_ONLY=0
DRY_RUN=0
PRUNE_WEEKLY=0
EXPLICIT_AGENT_DIR=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --status)
            STATUS_ONLY=1
            shift
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --prune-weekly)
            PRUNE_WEEKLY=1
            shift
            ;;
        --agent-dir)
            EXPLICIT_AGENT_DIR="${2:-}"
            if [[ -z "$EXPLICIT_AGENT_DIR" ]]; then
                echo "error: --agent-dir requires a directory path" >&2
                exit 2
            fi
            shift 2
            ;;
        *)
            echo "usage: bash install-launchd.sh [--agent-dir /path/to/instance] [--status] [--dry-run] [--prune-weekly]" >&2
            exit 2
            ;;
    esac
done

SCRIPT_PARENT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -n "$EXPLICIT_AGENT_DIR" ]]; then
    AGENT_ROOT="$(cd "$EXPLICIT_AGENT_DIR" && pwd)"
elif [[ "$(basename "$SCRIPT_PARENT")" == "framework" && -f "$PWD/CLAUDE.md" ]]; then
    AGENT_ROOT="$PWD"
else
    AGENT_ROOT="$SCRIPT_PARENT"
fi
if [[ "$(basename "$AGENT_ROOT")" == "framework" ]]; then
    echo "error: refusing to install launchd jobs for factory 'framework/' directory; pass --agent-dir /path/to/instance" >&2
    exit 1
fi

INSTANCE="$(basename "$AGENT_ROOT")"
LAUNCH_DIR="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"
DREAM_LABEL="com.$INSTANCE.dream"
DREAM_PLIST="$LAUNCH_DIR/$DREAM_LABEL.plist"
WEEKLY_LABEL="com.$INSTANCE.weekly"
WEEKLY_PLIST="$LAUNCH_DIR/$WEEKLY_LABEL.plist"

FACTORY_ROOT=""
CANDIDATES=()
if [[ -n "${PAF_FACTORY_ROOT:-}" ]]; then
    CANDIDATES+=("$PAF_FACTORY_ROOT")
fi
CANDIDATES+=(
    "$(cd "$(dirname "$0")/../.." && pwd)"
    "$HOME/src/project-agent-factory"
    "$HOME/personal_project/project-agent-factory"
)
for cand in "${CANDIDATES[@]}"; do
    if [[ -f "$cand/bin/paf" && -f "$cand/tools/dream/dream_engine.py" ]]; then
        FACTORY_ROOT="$cand"
        break
    fi
done
if [[ -z "$FACTORY_ROOT" ]]; then
    echo "error: project-agent-factory not found for paf dream installation" >&2
    exit 1
fi

PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "$PYTHON_BIN" ]]; then
    PYTHON_BIN="/usr/bin/python3"
fi

DREAM_HOUR="${DREAM_HOUR:-18}"
DREAM_MINUTE="${DREAM_MINUTE:-30}"
if ! [[ "$DREAM_HOUR" =~ ^[0-9]+$ ]] || (( 10#$DREAM_HOUR < 0 || 10#$DREAM_HOUR > 23 )); then
    echo "error: DREAM_HOUR must be an integer between 0 and 23 (got '$DREAM_HOUR')" >&2
    exit 2
fi
if ! [[ "$DREAM_MINUTE" =~ ^[0-9]+$ ]] || (( 10#$DREAM_MINUTE < 0 || 10#$DREAM_MINUTE > 59 )); then
    echo "error: DREAM_MINUTE must be an integer between 0 and 59 (got '$DREAM_MINUTE')" >&2
    exit 2
fi
DREAM_HOUR=$((10#$DREAM_HOUR))
DREAM_MINUTE=$((10#$DREAM_MINUTE))

if [[ "$STATUS_ONLY" -eq 1 ]]; then
    echo "== $DREAM_LABEL =="
    if ! launchctl print "$DOMAIN/$DREAM_LABEL" 2>/dev/null; then
        launchctl list "$DREAM_LABEL" 2>/dev/null || echo "  not loaded"
    fi
    if [[ -f "$WEEKLY_PLIST" ]]; then
        echo "note: retired weekly plist still present on disk: $WEEKLY_PLIST (re-run with --prune-weekly to remove)"
    fi
    exit 0
fi

render_dream_plist() {
    cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$DREAM_LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PYTHON_BIN</string>
        <string>$FACTORY_ROOT/bin/paf</string>
        <string>dream</string>
        <string>--dir</string>
        <string>$AGENT_ROOT</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>$DREAM_HOUR</integer>
        <key>Minute</key>
        <integer>$DREAM_MINUTE</integer>
    </dict>
    <key>StandardOutPath</key>
    <string>$AGENT_ROOT/logs/launchd-$DREAM_LABEL-stdout.log</string>
    <key>StandardErrorPath</key>
    <string>$AGENT_ROOT/logs/launchd-$DREAM_LABEL-stderr.log</string>
    <key>WorkingDirectory</key>
    <string>$AGENT_ROOT</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin</string>
    </dict>
</dict>
</plist>
EOF
}

if [[ "$DRY_RUN" -eq 1 ]]; then
    render_dream_plist
    exit 0
fi

mkdir -p "$LAUNCH_DIR" "$AGENT_ROOT/logs"
render_dream_plist > "$DREAM_PLIST"

# Modern launchctl requires enable before bootstrap to clear persistent disabled flags.
launchctl bootout "$DOMAIN/$DREAM_LABEL" 2>/dev/null \
    || launchctl bootout "$DOMAIN" "$DREAM_PLIST" 2>/dev/null \
    || true
launchctl enable "$DOMAIN/$DREAM_LABEL" 2>/dev/null || true
if ! launchctl bootstrap "$DOMAIN" "$DREAM_PLIST" 2>/dev/null \
    || ! launchctl print "$DOMAIN/$DREAM_LABEL" >/dev/null 2>&1; then
    launchctl unload "$DREAM_PLIST" 2>/dev/null || true
    launchctl load "$DREAM_PLIST"
    if ! launchctl print "$DOMAIN/$DREAM_LABEL" >/dev/null 2>&1 \
        && ! launchctl list "$DREAM_LABEL" >/dev/null 2>&1; then
        echo "error: failed to verify launchd registration for $DREAM_LABEL" >&2
        exit 1
    fi
fi
echo "installed + loaded: $DREAM_PLIST"

if [[ -f "$WEEKLY_PLIST" ]]; then
    SHOULD_PRUNE=0
    if [[ "$PRUNE_WEEKLY" -eq 1 ]]; then
        SHOULD_PRUNE=1
    elif [[ ! -f "$AGENT_ROOT/scripts/weekly-routine.sh" ]] && grep -q "weekly-routine\.sh" "$WEEKLY_PLIST"; then
        SHOULD_PRUNE=1
    fi
    if [[ "$SHOULD_PRUNE" -eq 1 ]]; then
        launchctl bootout "$DOMAIN/$WEEKLY_LABEL" 2>/dev/null \
            || launchctl bootout "$DOMAIN" "$WEEKLY_PLIST" 2>/dev/null \
            || launchctl unload "$WEEKLY_PLIST" 2>/dev/null \
            || true
        rm -f "$WEEKLY_PLIST"
        echo "pruned stale weekly plist: $WEEKLY_PLIST"
    fi
fi

echo
echo "Verify: launchctl print $DOMAIN/$DREAM_LABEL"
