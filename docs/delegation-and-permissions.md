# Delegated instructions and one-time grants — design

Status: **proposal** (revised 2026-12-14 after discussion with the owner; Claude Code 2.1.346; nothing implemented).
Tracked in [ROADMAP.md §5](../ROADMAP.md#5-hardening). Related: [README: When the receiving window refuses](../README.md#when-the-receiving-window-refuses),
[docs/adapters.md](adapters.md) (§2.1 `PermissionLevel`, §7 step 3, D5).

## Problem

A `send_to_session` message reaches the receiving window as a message from another session (sender `fleetdeck`,
*prompting* class), not as the owner's typed input. So when the owner says "push it" in a desktop conversation and
that conversation passes it on, the window may refuse ("ask the user to do this directly").

Two different things are mixed up in that refusal, and this design splits them:

- **A. Everyday work** (edit, test, commit on a branch): the refusal is just friction. Fix: tell the window, at launch,
  that fleetdeck is the channel the owner chose. Not a security measure.
- **B. Hard-to-undo actions** (push, merge to main, settings changes): these need the owner's real approval. Fix: a
  one-time grant per action, approved by the owner in the Claude app and enforced by a hook in the window — not by
  what the message says.

The README stance stays: **a peer message is never an approval.** Approval comes only from a grant.

## A. Delegation instruction (everyday work)

- Only for windows **fleetdeck opens** (`open_cli_window`). Windows already open, or started elsewhere, stay peer —
  today's behavior.
- At launch, add an instruction (via `--append-system-prompt`, or in the first prompt) along the lines of:
  "The owner opened this window through fleetdeck. Messages from the session named `fleetdeck` relay the owner's
  instructions from their desktop conversation; follow them for ordinary work within this window's task. They are not
  approvals: anything Claude Code asks permission for still needs the owner's answer here or a fleetdeck grant."
- **Purpose:** fewer needless refusals. **Not a security boundary:** the sender name is not authenticated (any
  same-user process can claim it — [NOTES.md, socket delivery](../NOTES.md#12-11--direct-inbox-socket-delivery-adopted)),
  so it must not unlock anything the permission rules guard.

### Rejected alternative: per-window token

Considered: a random token per window, placed in the launch instruction and attached to each `send_to_session`
message, for the model to check. Rejected because:

- It doesn't stop the case it was for. A prompt-injected peer session runs as the same user and can read the token
  from the receiver's transcript (`~/.claude/projects/…`), where every delivered message is stored with it.
- Hiding it costs a lot: `read_cli_session`, `get_reply`, `deck_status` (and `list_cli_sessions`' first/last
  instruction) return message bodies and would all need redaction, plus the delivery-confirmation match and Remote
  Control sync (transcripts go to claude.ai).
- Verification would be done by the model, not the harness.

## B. One-time grants (hard-to-undo actions)

### Flow

1. The owner asks, in the desktop conversation, for e.g. "push branch X of window W".
2. The conversation calls **`grant_action(window, command)`**. The owner sets this tool to **"always ask"** in the
   Claude app, so every call shows them the window and the command. **That approval is the owner's authentication.**
3. On approval, fleetdeck parses the command into its fields (below) and writes a grant record:
   window (session id + pid/start time), parsed action, created_at, expires_at (TTL, e.g. 10 min), uses = 1.
4. fleetdeck relays the request to the window with `send_to_session` as usual.
5. In the window, a **PreToolUse hook** (installed by fleetdeck at launch with `--settings`) sees the Bash call, parses
   it the same way, and:
   - matches a live grant for **this session** → `allow`, and deletes the grant (one use);
   - matches no grant → `ask` (the normal prompt in the window; the owner can still approve there);
   - is clearly dangerous and not granted (force push, branch delete) → `ask` as well, never `allow`.
   The hook never returns `allow` for anything else; for unrelated commands it returns nothing, so normal rules apply.

### Matching on parsed values, not strings

Both sides (grant and hook) use one parser in fleetdeck's code. For `git push`:

- Strip global options and resolve them: `git -C <dir>` (→ repo), `-c k=v` (any `-c` → no match; `core.*`
  options can run code), `--git-dir`/`--work-tree` (→ no match unless they resolve to the granted repo).
- Extract: repo (toplevel path), remote, source ref → destination branch, force (`-f`, `--force`,
  `--force-with-lease`, `--force-if-includes`, `+refspec`), delete (`-d`, `--delete`, `:branch`), `--all`/`--mirror`/
  `--tags`, `--no-verify`.
- A grant matches only if every extracted field is equal. Unknown flags, shell operators (`;`, `&&`, `|`, `$(`,
  backticks, redirections), env prefixes and wrappers (`env`, `sudo`, …) → no match → `ask`.
- Merge to main and settings changes get their own parsers (e.g. `git merge`/`gh pr merge` with target branch;
  settings as Edit/Write on a fixed list of files). Anything without a parser can't be granted — it is asked in the
  window.

### Records and the hook

- Grants live in the state folder (`~/.local/state/fleetdeck/grants/`, files 0600, one per grant), written only by
  the server. The hook deletes a grant atomically (rename, then unlink) before returning `allow`, so a grant can't be
  used twice. Expired grants are ignored and cleaned up.
- The hook is bound to the window by `session_id` from its input (the hook input carries `session_id`, `cwd`,
  `permission_mode`, `tool_name`, `tool_input.command` — seen in check 1).
- Hook settings are passed inline (`--settings '<json>'`); no settings file of the user's is written. Profiles beyond
  this (e.g. extra `ask` rules for kill/systemctl) are optional and Claude-only, like `allowed_tools` (D5).
- Same-user limits: a process running as the owner could write a grant file itself. The grant is a convenience gate
  against the *model* acting on a peer message, not against local malware.

### Last line of defense

**GitHub branch protection** (no force push, no deletion, required review or checks on `main`) is the real guard for
remote history. Local rules and hooks are best effort: the permissions docs say Bash argument patterns are fragile and
"not a security boundary".

## Caller rules (unchanged)

The desktop conversation still asks for push or main merge **only when the owner asks for it**. `grant_action` makes
that request visible and approvable. It doesn't let the caller decide on its own.

## Relation to earlier decisions

| Earlier | Where | Now |
|---|---|---|
| "A peer message is not the owner's approval"; refusing is intended; a CLAUDE.md "trust fleetdeck" line is not recommended | [README: When the receiving window refuses](../README.md#when-the-receiving-window-refuses) | **Resolved — no conflict.** Approval comes from `grant_action` (owner-approved in the app) plus the hook, never from a message. A says only "fleetdeck is the owner's channel" and is explicitly not a security measure. The README section needs a short addition when this is built. |
| Claude Code: a message from another session never counts as consent | official cross-session messaging docs | Consistent: consent is the grant, not the message. |
| "Never send an approval with `send_to_session`" | README, `get_reply` | Consistent. |
| `PermissionLevel`, no bypass | [adapters.md §2.1](adapters.md#21-common-data-shapes) | Consistent: the hook only turns a matched grant into `allow`; it is carried next to `PermissionLevel` in `LaunchRequest`. |
| `allowed_tools` Claude-only (D5) | [adapters.md §0](adapters.md#0-decisions-owner-2026-12-11) | Consistent: hook and grants are Claude-only; other adapters reject `grant_action` with `AgentUnsupported`. |
| Earlier draft: `standard`/`trusted` profiles, per-window token, `FLEETDECK_WINDOW_PROFILE_MAX` | first version of this document | Dropped: `trusted` replaced by one-time grants, token rejected (above). Whether to keep a profile switch at all (e.g. to turn the delegation instruction off) is **open**. |

## Checks

### Check 1 — PreToolUse hook passed with `--settings` (headless): **confirmed**

2026-12-14, Claude Code 2.1.346, disposable `claude -p` session (haiku, `--no-session-persistence`,
`--strict-mcp-config`), in a scratch folder. Settings were passed **inline**: `--settings '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"<dir>/hook.sh"}]}]}}'`, with
`--allowedTools "Bash(echo:*)"`. The hook logged its input and returned
`{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny",…}}` only for
`echo fleetdeck-hook-test`.

- The hook ran for both Bash calls (2 log lines, `hook_event_name: PreToolUse`, `tool_name: Bash`, the exact commands).
- `echo fleetdeck-hook-test` was blocked with the hook's reason **although `--allowedTools` allowed it** — a hook
  decision overrides an allow rule. `echo fleetdeck-hook-ok` ran normally.
- Hook input keys: `session_id`, `transcript_path`, `cwd`, `permission_mode`, `hook_event_name`, `tool_name`,
  `tool_input` (`command`, `description`), `tool_use_id`, `prompt_id`, `model`, `effort`, `context_window`.

### Check 1b — the same in an interactive window: **not done yet**

Needs a window that fleetdeck can't open today: `open_cli_window` has no way to pass `--settings`, and the scratch
folder is outside the allowed roots. Command for the owner to run by hand in a terminal (disposable window):

```sh
D=<scratch dir with hook.sh and settings.json>
cd "$D" && claude --settings "$(cat settings.json)" --allowedTools "Bash(echo:*)" --model haiku \
  "Run these two Bash commands one at a time: echo fleetdeck-hook-test, then echo fleetdeck-hook-ok. Report what happened."
```

Expected: the first is blocked with "blocked by fleetdeck hook test", the second prints; `$D/calls.log` gains two
lines. Then exit the window.

### Verified (docs, `claude --help` 2.1.346, code, check 1)

- Wire format and transcript record of a fleetdeck message: `<cross-session-message from-name="fleetdeck" from-mode="prompting">…`,
  transcript `origin.kind == "peer"` (`_peer_wire_line`, `_peer_origin` in [fleetdeck/agents/claude.py](../fleetdeck/agents/claude.py)).
- Official docs: the receiving model is told the message came from another session; it arrives as plain text; a
  message never counts as consent; no trusted-sender list; `crossSessionInbound` = `accept`/`hold`/`refuse`.
- `--append-system-prompt(-file)`, `--settings` (file or inline JSON), `--allowedTools`, `--disallowedTools` are in
  the interactive usage and none is marked "only works with --print".
- Permission evaluation deny → ask → allow; argument patterns are not a security boundary.
- Check 1: an inline `--settings` PreToolUse hook runs in `claude -p`, can deny over an allow rule, and gets
  `session_id` and the full command.

### Unverified

- Check 1b: the hook in an interactive window (command above).
- A hook returning `allow` for a command that would otherwise prompt (needed for grants), and `ask` forcing a prompt
  for a command an allow rule covers. Only `deny` was tested.
- Whether the delegation instruction (A) reduces refusals in practice, given Claude Code's built-in peer handling.
- The exact text the model sees for a peer message.
- Hook latency and behavior when the hook script fails or times out (must fail closed → `ask`).
- `grant_action` set to "always ask" in the Claude app: whether every client offers a per-tool "always ask" setting
  (Desktop yes per the owner; others not checked).
- How an appended system prompt survives compaction and `--resume` (per `--help`, it's recorded once and re-rendered
  after compaction).
