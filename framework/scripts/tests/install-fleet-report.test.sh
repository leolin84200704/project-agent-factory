#!/bin/bash
# Tests for install-fleet-report.sh. Nothing here touches launchd: --dry generates the
# plist to stdout, and the rejection path exits before any install step.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
INSTALLER="$SCRIPT_DIR/install-fleet-report.sh"
FACTORY_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
FLEET_ROOT="$(dirname "$FACTORY_ROOT")"

fails=0
ok()   { echo "  ok    $1"; }
bad()  { echo "  FAIL  $1 — $2"; fails=$((fails + 1)); }

echo "install-fleet-report.test:"

# --- the generated plist ------------------------------------------------------------
PLIST_OUT=$(bash "$INSTALLER" --dry 2>&1)
rc=$?
if [ $rc -eq 0 ]; then ok "--dry exits 0"; else bad "--dry exits 0" "exit $rc"; fi

# The survey root must be passed explicitly. Without it the script falls back to a
# hardcoded ~/personal_project, and on a ~/src checkout every scheduled run fails.
if grep -q "<string>--root</string>" <<<"$PLIST_OUT"; then
    ok "the plist passes --root"
else
    bad "the plist passes --root" "flag absent"
fi
if grep -q "<string>$FLEET_ROOT</string>" <<<"$PLIST_OUT"; then
    ok "--root is derived from the checkout, not hardcoded"
else
    bad "--root is derived from the checkout, not hardcoded" "expected $FLEET_ROOT"
fi
if ! grep -q 'personal_project</string>' <<<"$PLIST_OUT" || [ "$FLEET_ROOT" = "$HOME/personal_project" ]; then
    ok "no stray hardcoded layout path"
else
    bad "no stray hardcoded layout path" "found personal_project on a different layout"
fi
for needle in "--notify" "--out" "$FACTORY_ROOT/framework/scripts/fleet-bloat-report.py"; do
    if grep -qF -- "$needle" <<<"$PLIST_OUT"; then
        ok "the plist references $needle"
    else
        bad "the plist references $needle" "absent"
    fi
done
if grep -q "<key>Weekday</key>" <<<"$PLIST_OUT"; then
    ok "the plist schedules a weekday"
else
    bad "the plist schedules a weekday" "no StartCalendarInterval"
fi

# --- the plist actually parses ------------------------------------------------------
TMP_PLIST=$(mktemp)
printf '%s\n' "$PLIST_OUT" > "$TMP_PLIST"
if plutil -lint "$TMP_PLIST" >/dev/null 2>&1; then
    ok "the generated plist is valid"
else
    bad "the generated plist is valid" "$(plutil -lint "$TMP_PLIST" 2>&1 | head -1)"
fi
rm -f "$TMP_PLIST"

# --- unknown flags must not install -------------------------------------------------
OUT=$(bash "$INSTALLER" --help 2>&1)
rc=$?
if [ $rc -eq 2 ]; then
    ok "an unknown flag exits 2 instead of installing"
else
    bad "an unknown flag exits 2 instead of installing" "exit $rc"
fi
if grep -qi "unknown option" <<<"$OUT"; then
    ok "an unknown flag explains itself"
else
    bad "an unknown flag explains itself" "no message"
fi

OUT=$(bash "$INSTALLER" --status 2>&1)
rc=$?
if [ $rc -eq 0 ]; then ok "--status exits 0"; else bad "--status exits 0" "exit $rc"; fi

if [ $fails -gt 0 ]; then
    echo
    echo "FAILED $fails case(s)"
    exit 1
fi
echo
echo "OK"
