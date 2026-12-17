#!/bin/sh
# fleetdeck "log-tool-calls" settings profile: a PreToolUse hook that records every Bash command a window runs.
# It makes no permission decision, so the window's normal rules (and the profile's deny list) apply.
# Each call appends "<UTC time> <session id> <first 120 chars of the command>" to the log, readable only by you.
# The profile sets "onFailure": "block", so if logging ever breaks, the command is stopped instead of running unlogged.
log="${FLEETDECK_TOOL_LOG:-${XDG_RUNTIME_DIR:-$HOME/.cache}/fleetdeck-tool-calls.log}"
line=$(python3 -I -c 'import json,sys
d = json.load(sys.stdin)
cmd = str((d.get("tool_input") or {}).get("command") or "").replace("\n", " ")
print(str(d.get("session_id") or "-"), cmd[:120], end="")') || exit 1
( umask 077; printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$line" >> "$log" ) || exit 1
exit 0
