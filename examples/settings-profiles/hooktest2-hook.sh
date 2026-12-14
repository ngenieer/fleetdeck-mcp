#!/bin/sh
# fleetdeck "hooktest2" settings profile: a harmless PreToolUse hook for check 2 (docs/delegation-and-permissions.md).
# It decides only for these exact commands (the whole command must match):
#   touch /home/manny/Projects/fleetdeck-hooktest/allow-test  -> "allow"
#   echo fleetdeck-ask-test                                     -> "ask"
#   echo fleetdeck-fail-test                                    -> the hook fails (exit 1, no decision)
#   echo fleetdeck-timeout-test                                 -> the hook sleeps past its 5 s timeout
# Anything else: no decision (the window's normal rules apply).
# Each call appends "<first 60 chars of the command> -> <decision>" to the log.
log="${XDG_RUNTIME_DIR:-/tmp}/fleetdeck-hooktest2.log"
cmd=$(python3 -I -c 'import json,sys
try:
    d = json.load(sys.stdin)
    print(str((d.get("tool_input") or {}).get("command") or ""), end="")
except Exception:
    pass')
note() { ( umask 077; printf '%.60s -> %s\n' "$cmd" "$1" >> "$log" ); }
decide() {
  note "$1"
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"%s","permissionDecisionReason":"fleetdeck hooktest2: %s"}}\n' "$1" "$1"
  exit 0
}
case "$cmd" in
  "touch /home/manny/Projects/fleetdeck-hooktest/allow-test") decide allow ;;
  "echo fleetdeck-ask-test") decide ask ;;
  "echo fleetdeck-fail-test") note "fail (exit 1)"; exit 1 ;;
  "echo fleetdeck-timeout-test") note "timeout (sleep 15)"; sleep 15; note "timeout: woke up"; exit 0 ;;
esac
note "none"
exit 0
