#!/bin/bash
# Exercise block-foreground-wait.sh.
# Run: bash framework/hooks/tests/block-foreground-wait.test.sh

HOOK="$(cd "$(dirname "$0")/.." && pwd)/block-foreground-wait.sh"
fails=0
run() {  # run <expected_exit> <label> <command> [background] [parent-args]
  local want="$1" label="$2" cmd="$3" bg="${4:-false}" parent="${5:-claude}" payload out got mark='ok  '
  payload=$(python3 -c 'import json,sys;print(json.dumps({"tool_input":{"command":sys.argv[1],"run_in_background":sys.argv[2]=="true"}}))' "$cmd" "$bg")
  out=$(printf '%s' "$payload" | PAF_HOOK_PARENT_ARGS="$parent" "$HOOK" 2>&1); got=$?
  if [ "$got" != "$want" ]; then mark='FAIL'; fails=$((fails+1)); fi
  echo "$mark exit=$got want=$want  $label"
}

# blocked in an interactive session
run 2 'sleep 45 before a check'            'sleep 45; gh pr view 5 --json state'
run 2 'two sleeps adding up to 30'         'sleep 15; echo a; sleep 15'
run 2 'sleep in minutes'                   'sleep 2m && echo done'
run 2 'polling loop'                       'for i in $(seq 1 40); do s=$(gh api x --jq .state); [ "$s" = success ] && break; sleep 20; done'
run 2 'until loop'                         'until grep -q done log.txt; do sleep 10; done'
run 2 'gh run watch'                       'gh run watch 123 --exit-status'
run 2 'gh pr checks --watch'               'gh pr checks 5 --watch'
run 2 'kubectl rollout status'             'kubectl -n emr-v2 rollout status deploy/x'
run 2 'paf ship with a path'               '~/src/project-agent-factory/bin/paf ship --consensus --repo . --base main'
run 2 'paf drive-consensus'                'paf drive-consensus --repo . --pr 90'
run 2 'paf factcheck standard tier'        'paf factcheck claims.json --tier standard'

# allowed
run 0 'short sleep'                        'sleep 5; curl -s localhost:3000/health'
run 0 'loop with a one second sleep'       'for i in 1 2 3; do curl -s x; sleep 1; done'
run 0 'local factcheck, no second model'   'paf factcheck claims.json --tier low'
run 0 'paf verify'                         'paf verify --repo .'
run 0 'same wait in the background'        'sleep 600; gh pr view 5' true
run 0 'explicit foreground override'       'PAF_FOREGROUND_WAIT=1 sleep 60'
run 0 'the word sleep inside a heredoc'    'cat > notes.md <<EOF
we used to sleep 600 here
EOF'
run 0 'the word sleep inside quotes'       'git commit -m "stop using sleep 120 in the loop"'
run 0 'paf ship named in a commit message' "git commit -m 'run paf ship --consensus later'"
run 0 'no command'                         ''

# headless: nothing can receive a background result, so the hook stays out of the way
run 0 'headless -p'                        'sleep 600' false 'claude -p do the thing --model opus'
run 0 'headless --print'                   'gh run watch 1' false '/usr/local/bin/claude --print --model opus'
run 2 'a -p inside another word is not headless' 'sleep 600' false 'claude --resume abc-p --model opus'

# the message tells the session what to do
msg=$(printf '%s' '{"tool_input":{"command":"sleep 90"}}' | PAF_HOOK_PARENT_ARGS=claude "$HOOK" 2>&1)
if echo "$msg" | grep -q 'run_in_background: true' && echo "$msg" | grep -q 'sleep for 90 seconds'; then echo 'ok   message names the reason and the fix'; else echo 'FAIL message'; fails=$((fails+1)); fi

echo; echo "$fails failed"; [ "$fails" = 0 ]
