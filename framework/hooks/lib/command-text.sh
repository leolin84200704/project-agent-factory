# Split a Bash command string into executable shell text vs heredoc data bodies.
# Quotes use \047 / \042 so awk needs no shell escaping.

_command_split() {  # _command_split <mode:shell|body> <command>
  printf '%s\n' "$2" | awk -v mode="$1" '
    function trim(s) { sub(/^[ \t]+/, "", s); sub(/[ \t]+$/, "", s); return s }
    {
      if (delim != "") {
        if (trim($0) == delim) { delim = ""; next }
        if (mode == "body") print
        next
      }
      if (match($0, /<<-?[ \t]*[\047\042]?[A-Za-z_][A-Za-z0-9_]*[\047\042]?/)) {
        d = substr($0, RSTART, RLENGTH)
        sub(/^<<-?[ \t]*/, "", d)
        gsub(/[\047\042]/, "", d)
        delim = d
      }
      if (mode == "shell") print
    }'
}

command_shell_text()     { _command_split shell "$1"; }
command_heredoc_bodies() { _command_split body  "$1"; }
