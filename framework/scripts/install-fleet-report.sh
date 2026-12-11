#!/bin/bash
# Install the weekly fleet bloat report as a launchd job on THIS machine.
#
# The plist is generated here from $FACTORY_ROOT rather than committed, for the same
# reason install-launchd.sh does it: a committed plist hardcodes one machine's absolute
# path, so on any other machine the job silently never exists. That is how the dream
# pipeline died unnoticed once already.
#
# The job is read-only. It measures the fleet and pushes a Telegram message only when
# something is flagged, so a quiet week produces no notification.
#
# Usage: bash framework/scripts/install-fleet-report.sh            # install or refresh
#        bash framework/scripts/install-fleet-report.sh --status
#        bash framework/scripts/install-fleet-report.sh --uninstall
set -euo pipefail

LABEL="com.project-agent-factory.fleet-report"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
FACTORY_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REPORT="$FACTORY_ROOT/framework/scripts/fleet-bloat-report.py"
LOG_DIR="$FACTORY_ROOT/logs"

# Instance weekly routines run Sunday 11:00; keep this clear of them.
HOUR="${FLEET_REPORT_HOUR:-12}"
MINUTE="${FLEET_REPORT_MINUTE:-0}"

usage() {
    sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
    "")
        ;;
    --status)
        launchctl list | grep "$LABEL" || echo "not loaded"
        [ -f "$PLIST" ] && echo "plist: $PLIST" || echo "plist: absent"
        exit 0
        ;;
    --uninstall)
        launchctl unload "$PLIST" 2>/dev/null || true
        rm -f "$PLIST"
        echo "uninstalled $LABEL"
        exit 0
        ;;
    --dry)
        # Print the plist that would be written without touching launchd, so the
        # generation path is checkable in a test.
        DRY=1
        ;;
    *)
        # Falling through on an unknown flag would silently install the job, which is the
        # opposite of what someone typing --help expects.
        echo "error: unknown option '$1'" >&2
        usage >&2
        exit 2
        ;;
esac

if [ ! -f "$REPORT" ]; then
    echo "error: $REPORT not found" >&2
    exit 1
fi

DRY="${DRY:-0}"

# The repositories live beside the factory checkout, so the survey root is derived from
# it rather than assumed. On a ~/src layout a hardcoded ~/personal_project default would
# make every scheduled run fail with "not a directory".
FLEET_ROOT="$(dirname "$FACTORY_ROOT")"

# A dry run prints what would be written and must leave the host untouched, so no
# directory is created and the real plist path is never opened.
if [ "$DRY" = "1" ]; then
    PLIST=$(mktemp)
else
    mkdir -p "$LOG_DIR" "$HOME/Library/LaunchAgents"
fi

cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/env</string>
        <string>python3</string>
        <string>$REPORT</string>
        <string>--root</string>
        <string>$FLEET_ROOT</string>
        <string>--notify</string>
        <string>--out</string>
        <string>$LOG_DIR/fleet-bloat-latest.md</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Weekday</key>
        <integer>0</integer>
        <key>Hour</key>
        <integer>$HOUR</integer>
        <key>Minute</key>
        <integer>$MINUTE</integer>
    </dict>
    <key>WorkingDirectory</key>
    <string>$FACTORY_ROOT</string>
    <key>StandardOutPath</key>
    <string>$LOG_DIR/launchd-$LABEL-stdout.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG_DIR/launchd-$LABEL-stderr.log</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin</string>
    </dict>
</dict>
</plist>
PLISTEOF

if [ "$DRY" = "1" ]; then
    cat "$PLIST"
    rm -f "$PLIST"
    exit 0
fi

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

echo "installed $LABEL (Sunday ${HOUR}:$(printf '%02d' "$MINUTE"))"
echo "  report: $REPORT"
echo "  survey root: $FLEET_ROOT"
echo "  output: $LOG_DIR/fleet-bloat-latest.md"
launchctl list | grep "$LABEL" || true
