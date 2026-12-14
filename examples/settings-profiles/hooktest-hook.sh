#!/bin/sh
# fleetdeck "hooktest" settings profile: a harmless PreToolUse hook for checking that hooks passed with --settings run.
# Appends each call's input (one JSON line) to the log, and denies only the dummy command `echo fleetdeck-hook-test`.
# Everything else gets no decision, so the window's normal permission rules apply.
log="${XDG_RUNTIME_DIR:-/tmp}/fleetdeck-hooktest.log"
in=$(cat)
( umask 077; printf '%s\n' "$in" >> "$log" )
case "$in" in
  *'"command":"echo fleetdeck-hook-test"'*)
    printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"blocked by the fleetdeck hooktest profile"}}'
    ;;
esac
exit 0
