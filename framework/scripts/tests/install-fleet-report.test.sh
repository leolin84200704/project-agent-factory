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
# Run the installer from a checkout under a different parent. On the real machine the
# layout happens to be ~/personal_project, so asserting the absence of that string here
# proves nothing; copying it elsewhere is what actually tests layout independence.
ALT_PARENT=$(mktemp -d)
ALT_FACTORY="$ALT_PARENT/project-agent-factory"
mkdir -p "$ALT_FACTORY/framework/scripts"
cp "$INSTALLER" "$ALT_FACTORY/framework/scripts/"
cp "$SCRIPT_DIR/fleet-bloat-report.py" "$ALT_FACTORY/framework/scripts/"
ALT_OUT=$(bash "$ALT_FACTORY/framework/scripts/install-fleet-report.sh" --dry 2>&1)
if grep -qF -- "<string>$ALT_PARENT</string>" <<<"$ALT_OUT"; then
    ok "--root follows the checkout to a different layout"
else
    bad "--root follows the checkout to a different layout" "expected $ALT_PARENT in the plist"
fi
if ! grep -qF -- "personal_project" <<<"$ALT_OUT"; then
    ok "no hardcoded layout path leaks into the alternate checkout"
else
    bad "no hardcoded layout path leaks into the alternate checkout" "found personal_project"
fi
# A dry run must not create anything on the host.
if [ ! -d "$ALT_FACTORY/logs" ]; then
    ok "--dry creates no directories"
else
    bad "--dry creates no directories" "logs/ was created"
fi
rm -rf "$ALT_PARENT"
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
# plistlib rather than plutil: CI runs on ubuntu-latest, where plutil does not exist and
# a `|| true` style skip would quietly stop checking the thing this test is for.
TMP_PLIST=$(mktemp)
printf '%s\n' "$PLIST_OUT" > "$TMP_PLIST"
if python3 -c "import plistlib,sys; plistlib.load(open(sys.argv[1],'rb'))" "$TMP_PLIST" 2>/dev/null; then
    ok "the generated plist parses"
else
    bad "the generated plist parses" "plistlib rejected it"
fi
# The label and schedule must survive parsing, not just appear as text.
PARSED=$(python3 - "$TMP_PLIST" <<'PY'
import plistlib, sys
d = plistlib.load(open(sys.argv[1], "rb"))
print(d.get("Label", ""), d.get("StartCalendarInterval", {}).get("Weekday", ""))
PY
)
if [ "$PARSED" = "com.project-agent-factory.fleet-report 0" ]; then
    ok "the parsed plist carries the right label and weekday"
else
    bad "the parsed plist carries the right label and weekday" "got '$PARSED'"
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
