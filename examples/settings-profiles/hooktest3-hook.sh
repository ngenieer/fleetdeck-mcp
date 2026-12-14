#!/bin/sh
# fleetdeck "hooktest3" settings profile: check 3 (docs/delegation-and-permissions.md) — does "onFailure": "block"
# turn a failing or timed-out PreToolUse hook into a block? It decides nothing itself; only for these exact commands:
#   echo fleetdeck-fail-test     -> the hook fails (exit 1, no output)
#   echo fleetdeck-timeout-test  -> the hook sleeps past its 5 s timeout
# Anything else: no decision (the profile's allow rule lets echo run).
# Each call appends "<first 60 chars of the command> -> <what the hook did>" to the log.
log="${XDG_RUNTIME_DIR:-/tmp}/fleetdeck-hooktest3.log"
cmd=$(python3 -I -c 'import json,sys
try:
    d = json.load(sys.stdin)
    print(str((d.get("tool_input") or {}).get("command") or ""), end="")
except Exception:
    pass')
note() { ( umask 077; printf '%.60s -> %s\n' "$cmd" "$1" >> "$log" ); }
case "$cmd" in
  "echo fleetdeck-fail-test") note "fail (exit 1)"; exit 1 ;;
  "echo fleetdeck-timeout-test") note "timeout (sleep 15)"; sleep 15; note "timeout: woke up"; exit 0 ;;
esac
note "none"
exit 0
