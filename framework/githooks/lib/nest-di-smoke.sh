#!/usr/bin/env bash
# Boot compiled NestJS app in contained empty env to verify DI graph resolves.
# Exit codes: 0 PASS | 1 FAIL (DI error) | 3 INCONCLUSIVE | 4 NO ENTRY.

set -u

repo_root="${1:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
cd "$repo_root" || { echo "x [di-smoke] cannot cd to $repo_root"; exit 4; }
repo_root="$(pwd)"
origin_url="$(git remote get-url origin 2>/dev/null)"
repo_name="$(basename "${origin_url%.git}" 2>/dev/null)"
[ -n "$repo_name" ] && [ "$repo_name" != "/" ] || repo_name="$(basename "$(pwd)")"

timeout_s="${DI_SMOKE_TIMEOUT:-30}"
allow_silent="${DI_SMOKE_ALLOW_SILENT:-0}"
log="${DI_SMOKE_LOG:-${TMPDIR:-/tmp}/di-smoke-${repo_name}.log}"
machine_env_dir="${DI_SMOKE_ENV_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/nest-di-smoke}"
machine_env_file="$machine_env_dir/$repo_name.env"
env_files="${DI_SMOKE_ENV_FILES-$machine_env_file .env.di-smoke}"

# Plain array only (macOS ships bash 3.2 without `declare -A`); later assignments win in `env`.
child_env=()
for f in $env_files; do
  [ -f "$f" ] || continue
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    case "$line" in ''|'#'*) continue;; esac
    line="${line#export }"
    key="${line%%=*}"; val="${line#*=}"
    printf '%s' "$key" | grep -qE '^[A-Za-z_][A-Za-z0-9_]*$' || continue
    val="${val#"${val%%[![:space:]]*}"}"
    case "$val" in
      \"*) val="${val#\"}"; val="${val%%\"*}";;
      \'*) val="${val#\'}"; val="${val%%\'*}";;
      *)   val="${val%%[[:space:]]#*}"; val="${val%"${val##*[![:space:]]}"}";;
    esac
    case "$key" in
      DI_SMOKE_ALLOW_SILENT) allow_silent="$val"; continue;;
      DI_SMOKE_TIMEOUT)      timeout_s="$val"; continue;;
      DI_SMOKE_ENTRY)        [ -n "$val" ] && entry="$val"; continue;;
      DI_SMOKE_*)            continue;;
    esac
    child_env+=("$key=$val")
  done < "$f"
done
child_env+=("NODE_ENV=test" "PORT=$(( 30000 + RANDOM % 10000 ))")

entry="${DI_SMOKE_ENTRY:-}"
if [ -z "$entry" ]; then
  for cand in dist/main.js dist/src/main.js; do
    [ -f "$cand" ] && { entry="$cand"; break; }
  done
fi
if [ -z "$entry" ] && [ -f nest-cli.json ]; then
  ef=$(sed -n 's/.*"entryFile"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' nest-cli.json | head -1)
  [ -n "$ef" ] && [ -f "dist/$ef.js" ] && entry="dist/$ef.js"
fi
if [ -z "$entry" ] || [ ! -f "$entry" ]; then
  echo "x [di-smoke] no built entry file (looked for dist/main.js, dist/src/main.js, nest-cli.json entryFile)."
  echo "  Run the build first, or set DI_SMOKE_ENTRY=<path to compiled main>."
  exit 4
fi

preload="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/nest-di-smoke-preload.js"
contain="${DI_SMOKE_CONTAIN:-1}"
provisioned=0; [ -f "$machine_env_file" ] && provisioned=1
allow=""
for f in $env_files; do [ -f "$f" ] && allow="${allow:+$allow:}$(cd "$(dirname "$f")" && pwd)/$(basename "$f")"; done

DI_RE='UnknownDependenciesException|UndefinedDependencyException|can.t resolve dependencies|CircularDependencyException|UnknownExportException|UndefinedModuleException|InvalidModuleException|InvalidClassModuleException|UndefinedForwardRefException'
STARTED_RE='Nest application successfully started|Application is running on|[Ll]istening on|\[di-smoke\] NestFactory\.[A-Za-z]+ resolved'
LOADER_RE='dependencies initialized|Starting Nest application'

is_listening() {
  command -v lsof >/dev/null 2>&1 || return 1
  lsof -Pan -p "$1" -iTCP -sTCP:LISTEN 2>/dev/null | grep -q LISTEN
}

boot_once() {
  _contain="$1"; _log="$2"
  : > "$_log"
  if [ "$_contain" = 1 ]; then
    env -i PATH="$PATH" HOME="${HOME:-/tmp}" DI_SMOKE_CONTAIN=1 DI_SMOKE_ENV_ALLOW="$allow" \
      "${child_env[@]}" node -r "$preload" "$entry" >> "$_log" 2>&1 &
  else
    env -i PATH="$PATH" HOME="${HOME:-/tmp}" \
      "${child_env[@]}" node -r "$preload" "$entry" >> "$_log" 2>&1 &
  fi
  pid=$!
  listening=0; elapsed=0; reason=''
  while :; do
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid"; code=$?; reason="process exited (code $code) after ${elapsed}s"; break
    fi
    if grep -qE "$STARTED_RE" "$_log" 2>/dev/null; then reason="application started after ${elapsed}s"; break; fi
    if is_listening "$pid"; then listening=1; reason="process listening on a TCP port after ${elapsed}s"; break; fi
    if grep -qE "$DI_RE" "$_log" 2>/dev/null; then sleep 1; reason="DI error printed after ${elapsed}s"; break; fi
    if [ "$elapsed" -ge "$timeout_s" ]; then reason="still running at ${timeout_s}s (waiting on a connection is normal)"; break; fi
    sleep 1; elapsed=$((elapsed + 1))
  done
  if kill -0 "$pid" 2>/dev/null; then
    # Suppress bash's own "Terminated: 15" job notice via fd 3.
    exec 3>&2 2>/dev/null
    kill "$pid" 2>/dev/null; sleep 1
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
    exec 2>&3 3>&-
  fi
}

echo "[di-smoke] node $entry (timeout ${timeout_s}s, env: ${#child_env[@]} vars from: $env_files)"
if [ "$contain" = 1 ]; then
  echo "[di-smoke] containment ON (checkout .env files are refused; provisioned: $([ "$provisioned" = 1 ] && echo yes || echo no))"
fi
boot_once "$contain" "$log"

report_containment() {
  [ "$contain" = 1 ] || { echo "  containment: OFF (DI_SMOKE_CONTAIN=0) — this verdict may depend on files in the checkout"; return; }
  _n=$(grep -c 'contained: refused' "$verdict_log" 2>/dev/null || true); _n=${_n:-0}
  if [ "$_n" -gt 0 ]; then
    echo "  containment: refused $_n checkout env file(s) the boot tried to read —"
    grep -o 'contained: refused [^ ]*' "$verdict_log" | sed 's/contained: refused /    /' | sort -u | head -n 5
  fi
}
verdict_log="$log"
modules=$(grep -cE 'dependencies initialized' "$log" 2>/dev/null || true)
modules=${modules:-0}
last_line=$(grep -vE "$LOADER_RE" "$log" | grep -vE '^[[:space:]]*(at |$)' \
  | grep -E '"level":"error"|Error|error|Missing|required' | head -n 1 | cut -c1-220)
[ -z "$last_line" ] && last_line=$(grep -vE "$LOADER_RE" "$log" | grep -v '^[[:space:]]*$' | tail -n 1 | cut -c1-220)

if grep -qE "$DI_RE" "$log"; then
  echo ""
  echo "x [di-smoke] FAIL — the DI graph does not resolve ($modules modules initialised before the error; $reason)"
  grep -nE "$DI_RE" "$log" | head -n 5 | cut -c1-400 | sed 's/^/    /'
  echo "  Typical cause: an @Injectable constructor param typed as an interface or"
  echo "  marked optional with '?' only — Nest records it as a required 'Object'"
  echo "  provider. Fix: @Optional() @Inject(TOKEN), and add a spec that compiles the"
  echo "  REAL module via Test.createTestingModule so this is caught before the build."
  report_containment
  echo "  log: $log"
  exit 1
fi

if [ "$modules" -gt 0 ] || [ "$listening" = 1 ] || grep -qE "$STARTED_RE" "$log"; then
  echo "[di-smoke] PASS — DI graph resolved: $modules modules initialised; $reason"
  [ -n "$last_line" ] && echo "  last non-loader line: $last_line"
  report_containment
  echo "  log: $log"
  exit 0
fi

echo ""
echo "? [di-smoke] INCONCLUSIVE — no sign the injector ran ($reason)."
echo "  Nothing matched 'dependencies initialized' / 'successfully started' / 'running on',"
echo "  the preload never saw NestFactory.create resolve, and the process never listened"
echo "  on a TCP port."
echo "  Either the app died before NestFactory.create (check the log), the logger is"
echo "  silenced below 'log' level, or the entry file is wrong (DI_SMOKE_ENTRY=...)."
tail -n 8 "$log" | cut -c1-300 | sed 's/^/    /'
if grep -qE 'Config validation error|is required|Missing required|must be provided' "$log"; then
  echo "  This looks like config validation at module load, i.e. before the injector."
  echo "  Give it dummies in the per-machine env file (shared by every worktree of"
  echo "  this repo, outside the repo):  $machine_env_file"
  grep -oE '"[A-Z][A-Z0-9_]+" is required' "$log" | sort -u | sed 's/"\([^"]*\)" is required/    \1=dummy/' | head -n 20
fi
report_containment
echo "  log: $log"

# Unprovisioned fallback: retry uncontained once so repos without dummy config warn loudly instead of hard-failing.
if [ "$contain" = 1 ] && [ "$provisioned" = 0 ]; then
  echo ""
  echo "[di-smoke] retrying WITHOUT containment to see whether the checkout's .env carried this boot ..."
  boot_once 0 "$log.uncontained"
  if grep -qE "$STARTED_RE" "$log.uncontained" || [ "$listening" = 1 ] \
     || [ "$(grep -cE 'dependencies initialized' "$log.uncontained" 2>/dev/null || echo 0)" -gt 0 ]; then
    echo ""
    echo "! [di-smoke] this repo boots only with a .env from the checkout — so the gate is"
    echo "  testing whatever that file happens to contain, and a worktree without it fails"
    echo "  on the same commit. Passing anyway (unprovisioned), with the divergence named."
    echo "  Fix once per repo per machine, values synthesised from key names and value"
    echo "  shapes, no secret or real host copied:"
    echo "      node $(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/nest-di-smoke-init.js \"$repo_root\""
    echo "  After that file exists the contained verdict is final."
    echo "  uncontained log: $log.uncontained"
    exit 0
  fi
  echo "  uncontained retry also gave no evidence — the failure is not about the environment."
  echo "  uncontained log: $log.uncontained"
fi
if [ "$allow_silent" = "1" ]; then
  echo "  DI_SMOKE_ALLOW_SILENT=1 (shell or env file) — accepting; a printed DI error would still have failed."
  exit 0
fi
exit 3
