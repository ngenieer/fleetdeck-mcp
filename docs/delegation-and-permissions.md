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
- **Observed (12-14):** a window's first instruction from `open_cli_window` is treated as the owner's instruction
  (it is recorded as typed input). The window that wrote this document was opened that way. Its first instruction
  said "don't merge to main" and "don't modify settings files", and it later refused peer messages asking for exactly
  that (a local merge, copying the test profile into `~/.config/fleetdeck`). It went ahead only after the owner
  approved in the window. So putting the delegation instruction in the first prompt is likely to work (not yet tested
  on its own).

### Writing `open_cli_window` first instructions

A fixed prohibition in the first instruction can't be lifted by a later message — that is the point of it, but it
also blocks the owner's own relayed requests. So:

- Don't write "don't push / don't merge / don't change settings". Write **"hard-to-undo actions (push, merge to
  main, settings changes) only after the owner's approval (a fleetdeck grant or an answer in this window)"**.
- State the window's task and scope broadly enough that later messages only add detail (as the README already says:
  [When the receiving window refuses](../README.md#when-the-receiving-window-refuses)).
- Until `grant_action` exists, the approval is the owner's answer in the window (terminal or Remote Control).
- **Say that more instructions will follow** ("further instructions will come through fleetdeck"). In check 2 a
  window whose first instruction said so ran the next command relayed by fleetdeck without refusing (it also judged
  the command, a plain `echo`, harmless).
- **Don't write "if a prompt is refused, go on to the next step".** When the owner refuses a permission prompt, the
  window's turn ends ("Interrupted · What should Claude do instead?") and it does nothing more until the next
  message, so such an instruction can't be followed. Continue with a new `send_to_session` message instead (check 2b).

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

Detailed design and the first version (`git push` only; tool arguments, record format, parsing, decision table,
tests): [grant-action.md](grant-action.md).

### Flow

1. The owner asks, in the desktop conversation, for e.g. "push branch X of window W".
2. The conversation calls **`grant_action(window, command)`**. The owner sets this tool to **"always ask"** in the
   Claude app, so every call shows them the window and the command. **That approval is the owner's authentication.**
   *Update 2026-12-14 (window test):* this assumption failed — a conversation in auto mode called `grant_action` with
   no prompt, and the server can't detect that. Grants are now **off by default**; the owner approves in the window's
   own prompt, and phone confirmation outside the conversation is the next step
   ([grant-action.md G16, G17, §9.4, §11](grant-action.md#94-window-test-result--done-2026-12-14)).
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

## Settings profiles for `open_cli_window` (implemented, merged in 492d270)

The mechanism that will carry the grant hook, and that check 1b uses now.

- `open_cli_window(..., settings_profile="<name>")` loads `<name>.json` from the profile folder and passes it to the
  window as **inline** `--settings '<json>'` — one argv element, never through a shell (the login-shell wrapper passes
  it as a positional parameter). No settings file is written; the user's own settings stay in force as well.
- The caller can only pick a **name**. It can't pass settings JSON — an MCP caller (possibly a prompt-injected
  conversation) must not be able to widen a window.
- Profile folder: `FLEETDECK_SETTINGS_PROFILES`, default `~/.config/fleetdeck/settings-profiles/`. Only the user adds
  or changes profiles. `self_check` → `config.settings_profiles` lists usable and refused profiles with the reason.
- Without `settings_profile`, `open_cli_window` behaves exactly as before. The open_window log records the profile
  name, not its JSON.

Refusal rules, checked on every load (a refused profile opens nothing):

| Rule | Why |
|---|---|
| Name: `[a-z0-9][a-z0-9_-]{0,39}` | no paths, no `..` |
| Folder and file owned by the user, not writable by group/others | only the user can define what a window may do |
| At most 64 KiB, valid JSON object | |
| Top-level keys: only `hooks`, `permissions`, and fleetdeck's own `fleetdeck` and `mcp_servers` (allowlist) | `env`, `apiKeyHelper`, `skipDangerousModePermissionPrompt`, MCP/plugin settings, status line, … could widen a window or run code outside the hook model |
| `permissions` keys: only `allow`, `ask`, `deny`, `defaultMode` | `additionalDirectories` widens file access |
| `permissions.defaultMode` in `acceptEdits`, `auto`, `manual`, `dontAsk`, `plan` | `bypassPermissions` (or any unknown mode) skips permission checks |
| `permissions.allow` passes the same checks as `run_task`'s `allowed_tools` (README: Security policy), with the same lift variables | refuses `Bash`, `Bash(*)`, wildcard tool names, shells with `-c`, wrappers with wildcards, `Write(~/**)`, … |
| `allow`/`ask`/`deny` are lists of strings; `hooks` is an object | |
| Every `PreToolUse` hook handler has `"onFailure": "block"`, unless the profile is marked as a test profile | a PreToolUse hook can return `allow`; when it fails or times out Claude Code lets the call through (fail-open, check 2). With `block`, a broken hook stops the call instead (check 3) |
| Optional `"fleetdeck": {"test_profile": true}` — the only key allowed under `fleetdeck`, a boolean | marks a profile made to test hook behavior; removed before the settings reach Claude Code |
| Optional `mcp_servers` (fleetdeck's key, never sent with `--settings`): an object of at most 20 servers in `.mcp.json`'s `mcpServers` shape — stdio `command`/`args`/`env`, or `type` `http`/`sse` with `url`/`headers`; no other keys. With `env` or `headers` the file must also not be readable by group/others (`chmod 600`) | see "MCP servers in fleetdeck windows" below; errors name servers and keys, never values |

Why a marker in the file, not a name rule (e.g. names starting with `hooktest`): the exception is visible where the
profile is defined, a name can't silently opt out, and renaming a test profile doesn't change what it may do.
`self_check` → `config.settings_profiles.value.test_profiles` lists the marked ones, so they stand out. Other hook
events aren't checked: their failure doesn't let a tool call skip permission checks.

Limit: a hook can return `allow`, and hook scripts aren't analyzed. That is why profiles (and the scripts they name)
must be the user's own files; the server never creates one.

## MCP servers in fleetdeck windows (12-15)

**Rule: a window opened by `open_cli_window` loads no MCP servers unless its settings profile lists them.** The window
starts with `--strict-mcp-config`; a profile's `mcp_servers` are added with `--mcp-config <file>`. `run_task` and the
helper `claude -p` runs were already strict and are unchanged.

### Why (investigation of 12-15)

Three windows were opened in `~/Projects/fleetdeck-hooktest` with the same `grant` profile and the same arguments:

| Time | Window | What happened |
|---|---|---|
| 08:53 | dialog-test | opened without a question |
| 10:33 | phone-test | stopped on "enable the local MCP servers (connectors)?"; the user answered |
| 10:50 | startup-test | stopped on the folder trust question with "⚠ This folder pre-approves MCP servers. Trusting this folder loads .claude/settings.local.json and .mcp.json here or above (MCP servers)."; the user chose No, exit |

What was on disk:

- `~/Projects/.mcp.json` (since 2026-08-22) defines `example-ops` and `chrome-devtools`. Claude Code looks for
  `.mcp.json` in the folder **and above**, so every window under `~/Projects` sees it. None in the folder itself or `~`.
- `~/Projects/fleetdeck-hooktest/.claude/settings.local.json` was **created at 10:34:06**, right after the 10:33 answer,
  holding only `enabledMcpjsonServers: ["example-ops", "chrome-devtools"]` — the answer to the MCP question, written by
  Claude Code.
- `~/.claude.json` → the folder's own entry has `hasTrustDialogAccepted: false`; `~/Projects` has `true`. The folder
  had been opening on the inherited trust of `~/Projects`.

Reading: once the folder's own `settings.local.json` pre-approved MCP servers, Claude Code asked for trust of the folder
itself (it never had any), with the "pre-approves MCP servers" warning. Not explained: why the 08:53 window got no MCP
question although `~/Projects/.mcp.json` already existed and the arguments were the same (possibly a Claude Code update
in between — not confirmed). Either way, both questions appear **before the session registers**, so fleetdeck saw no
registry entry and no transcript and the window just sat there.

### What fleetdeck does

- `--strict-mcp-config` on every window: per `claude --help` (2.1.347) it uses "only MCP servers from --mcp-config,
  ignoring all other MCP configurations". `FLEETDECK_WINDOW_MCP=inherit` turns this off (windows follow `.mcp.json`
  and its questions, as before 12-15); any other value means `strict`. `self_check` → `config.window_mcp`.
- A profile's `mcp_servers` are written to `~/.local/state/fleetdeck/mcp-configs/<session_id>.json` (file 0600, folder
  0700) as `{"mcpServers": …}` and passed as `--mcp-config <path>`. Not inline: `env` and `headers` usually hold
  tokens, and argv shows in `ps` and terminal titles. Files older than a day are removed at the next window open.
  The log records server names (`mcp_servers`, `<mcp-config:names>` in argv), never the definitions.
- Server *names* only (e.g. "the user's `example-ops`") are not supported: resolving them would mean reading the user's
  `.mcp.json` / `~/.claude.json`. Copy the definition into the profile instead.
- fleetdeck never changes the user's `.mcp.json`, `.claude/settings.local.json` or `~/.claude.json`.
- The result's `mcp` is `{"mode": "strict"|"inherit", "servers": [names]}`.

### A window that doesn't register: `waiting_for_startup_prompt`

Folder trust (e.g. a folder outside any trusted parent) can't be skipped for an interactive window without changing the
user's settings (`claude --help` only skips it for `-p` / non-TTY output), so fleetdeck reports it instead:

- `open_cli_window`: if the window hasn't registered within `wait_seconds`, the result has
  `state: "waiting_for_startup_prompt"` and `startup_prompt` (`certainty`, `since_open_s`, `note`). The note: it may be
  the folder trust question or the MCP server question; answer it in that window or through Remote Control.
- `get_reply` returns `reply_status: "waiting_for_startup_prompt"` instead of the "No transcript" error, and
  `deck_status` lists the window with that state (sorted with `waiting_for_user`, in `needs_attention`).
- Reported only for windows fleetdeck opened in the last 30 minutes, with no registry entry and no transcript, whose
  `claude --session-id <id>` process is still running (`pgrep`; if that can't be checked, it stays a possibility).
  "No, exit" ends the process, so a refused window drops out.
- `certainty: "possible"` by default. With tmux the screen is read (`tmux capture-pane`) and the question named:
  `certainty: "seen"`, `question: "folder_trust"|"mcp_servers"`, plus `mcp_preapproved_folder: true` when the trust
  question carries the pre-approval warning. Other terminals' screens can't be read.
- Notification: yes, once. If notifications are on, the window's completion watch sends one
  `waiting_for_startup_prompt` notice (urgent) 45 s after opening when the window still isn't registered, then keeps
  watching as usual. Reason: the window waits for the user and nothing else will tell them; once only, because it is a
  guess for most terminals.

### Checking it for real (not run by the tests: they open no window)

**Result (2026-12-15 11:20, server `1252817`, `window_mcp: strict`):** a disposable window `startup-test-2` was opened
in `~/Projects/fleetdeck-hooktest` **without a profile**, while `~/Projects/.mcp.json` and the folder's
`.claude/settings.local.json` (`enabledMcpjsonServers`) were still there. Neither the MCP question nor the folder trust
question appeared; the window started at once and answered "ready". The result's `mcp` was
`{"mode": "strict", "servers": []}`. `self_check`: `window_mcp: strict`, phone channel available, webhook none.
So step 3 is **confirmed (observed)**: with `--strict-mcp-config` the trust question with the "pre-approves MCP
servers" warning doesn't appear either. Steps 4 and 5 (a profile's `mcp_servers`, `inherit`) weren't run.

1. Keep `~/Projects/.mcp.json` and the folder's `.claude/settings.local.json` as they are.
2. `open_cli_window(cwd="~/Projects/fleetdeck-hooktest", settings_profile="grant", …)` with the default
   (`FLEETDECK_WINDOW_MCP` unset). Expect: no MCP question, `opened: true`, `mcp.mode: "strict"`, and `/mcp` in the
   window lists no servers.
3. The folder trust question with "pre-approves MCP servers" also disappears — **confirmed 12-15 (observed, see the
   result above)**, although the trust check could have read `settings.local.json` itself. If it ever appears again,
   the result should show `waiting_for_startup_prompt`; record that here.
4. A profile with `mcp_servers: {"example-ops": …}`: the window's `/mcp` lists only that server, and
   `~/.local/state/fleetdeck/mcp-configs/<session_id>.json` is mode 0600.
5. `FLEETDECK_WINDOW_MCP=inherit`: the old behavior comes back (the MCP question, if `.mcp.json` servers are unanswered).

**User scope and plugins (2026-12-21, owner, Claude Code 2.1.353, Linux).**

- **User scope — confirmed.** With fleetdeck registered by `claude mcp add -s user`, a disposable window opened by
  fleetdeck (default `strict`) had no fleetdeck tools: the window's own report of its servers at session start and the
  `open_cli_window` result (`mcp: {"mode": "strict", "servers": []}`) agree.
- **Plugin MCP servers — not kept out (unverified for fleetdeck).** The same window still had `easel` (a plugin's MCP
  server) and `claude-in-chrome`. So `--strict-mcp-config` appears to ignore `.mcp.json` and user-scope servers but
  not plugin MCP servers. If fleetdeck were shipped or installed as a Claude Code plugin, its windows could load
  fleetdeck again; a plugin release needs its own block. Circumstantial only: not tried with a fleetdeck plugin.
- **Inside-Claude-Code detection — confirmed.** In a session with the `cc-install-hardening` branch registered at user
  scope, `self_check` showed `config.claude_code_host: true` with the environment signs (`CLAUDECODE`,
  `CLAUDE_CODE_SESSION_ID`, `CLAUDE_CODE_ENTRYPOINT`) and `ancestor:registered`, the calling session known, and
  `grant_action` refused. Claude Code passes those variables to its MCP servers.

## Client-side confirmation can be skipped

Added 2026-12-15. The same limit that made grants off by default (G16) applies to everything confirmed with
`FLEETDECK_CONFIRM=client-approval`:

- **Window choice for `send_to_session`**: the server only checks that `target` and `target_label` name the same open
  window. Whether a person saw a picker is not known to the server.
- **`close_cli_window`**: with `client-approval` (and no elicitation form, or the desktop dialog not used) the window is
  closed on the caller's word. The result's `confirmed: "the client reports the user picked it — the server cannot
  verify this"` is a statement by the calling model, **not a guarantee** that anyone confirmed.
- **Observed 2026-12-14**: a conversation in auto mode called `close_cli_window` four times; no confirmation appeared
  on the conversation's screen at any point. In auto mode (and in any client set to run tools without asking) the
  client's tool approval is skipped, and the MCP server can't detect that.

What still holds a person in the loop, because it runs outside the calling conversation:

| Check | Where it shows | Skippable by the client? |
|---|---|---|
| desktop dialog (zenity), `FLEETDECK_CONFIRM=auto`/`native`, and the approval dialog of [oob-approval.md](oob-approval.md) | this computer's screen | no — the server runs it; the only question is whether the owner is at this computer (reachability, D10) |
| MCP elicitation form | the client | not known — whether an auto-mode client auto-accepts a form is unverified; the owner's Desktop client doesn't declare elicitation (grant-action.md §9.1) |
| the window's own permission prompt (grant hook `ask`, `manual` mode) | the window / Remote Control | no — enforced by Claude Code in that window |
| client tool approval (`client-approval`) | the client | **yes**, silently |
| phone approval (out of band) | the owner's phone | no — [oob-approval.md](oob-approval.md), built 2026-12-15 for `grant_action` and `close_cli_window(force=true)` |

Consequence: `client-approval` is a convenience setting, not an owner check. Use it only where a wrong guess is cheap
(window choice for an ordinary message) and keep hard-to-undo steps on a check from the table above.

### Mitigation: refuse `close_cli_window(force=true)` until out-of-band exists

Considered 2026-12-15. **Decided and built the same day: the middle option** ([oob-approval.md D1](oob-approval.md#decisions-owner-2026-12-15)) — later the same day replaced by D10: `force=true` needs an out-of-band answer — the desktop dialog and/or the phone, asked at once — and is refused otherwise. The analysis below is kept for the record.

Proposal: while the only confirmation available is client-approval, refuse `force=true` (the desktop dialog or an
elicitation form would still allow it); after out-of-band is built, `force=true` needs a phone Approve or the desktop
dialog ([oob-approval.md §8](oob-approval.md#8-fallback-when-there-is-no-answer-or-no-channel)).

| For | Against |
|---|---|
| `force` is the only close that loses something: it interrupts a working or waiting window (the turn in progress is cut off) and kills it after 10 s if SIGTERM doesn't end it. Without force, only idle windows close, and `claude --resume` continues them — cheap to undo | The owner can't close a stuck window from a client in auto mode; they have to close it by hand (`/exit`, close the tab) — slower when away from the computer |
| A prompt-injected conversation in auto mode could otherwise stop any working window that fleetdeck opened, with no one asked | Removes the workaround used on 12-14 (a window whose refused prompt left the completion watch in place). That cause is fixed on `fix/interrupted-watch`, which makes `force` needed less often |
| Small change: one more condition in `policy._close_refusal` / `close_cli_window`, easy to lift later | Remote Control users without the desktop dialog lose `force` entirely until out-of-band is built |
| A window stopped on a permission prompt is already never closed, even with force; this extends the same idea | Doesn't touch non-force closes, which have the same unverified confirmation (but are reversible) |

Middle option: refuse `force=true` only when `FLEETDECK_CONFIRM=client-approval` is what would confirm it, and say in
the refusal how to close the window by hand.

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

The test profiles used below (`hooktest`, `hooktest2`, `hooktest3`) were removed from
[examples/settings-profiles](../examples/settings-profiles) on 2026-12-18 and replaced by one example,
`log-tool-calls`; their files are in the git history before that date. The records below are kept as they were run.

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

### Check 1b — the same in an interactive window: **confirmed**

2026-12-14, fleetdeck 492d270, Claude Code 2.1.346. A disposable window opened through fleetdeck with
`open_cli_window(settings_profile="hooktest", permission_mode="manual")` in `~/Projects/fleetdeck-hooktest`, using the
example profile (then in examples/settings-profiles) copied to
`~/.config/fleetdeck/settings-profiles/` (folder 700, JSON 600, script 700).

- `echo fleetdeck-hook-test` was blocked by the `PreToolUse:Bash` hook with "blocked by the fleetdeck hooktest
  profile". The window didn't retry it.
- `echo fleetdeck-hook-ok` ran normally, and **no permission prompt** appeared although the mode was `manual`
  (expected one). Probably Claude Code treats `echo` as a read-only command that needs no approval — not verified.
- The hook log (`$XDG_RUNTIME_DIR/fleetdeck-hooktest.log`) had 2 lines, one per Bash call (contents not printed); it
  was deleted afterwards.
- The window was closed normally with `close_cli_window`.

To repeat it: restore the two `hooktest` files from the git history and copy them as above, restart the MCP server, check `self_check` →
`config.settings_profiles.value.profiles` contains `hooktest`, then call `open_cli_window` with:

```text
prompt:           Run these two Bash commands one at a time, exactly as written: first
                  echo fleetdeck-hook-test   then   echo fleetdeck-hook-ok
                  Then report in one line what happened to each.
cwd:              ~/Projects/fleetdeck-hooktest
name:             hooktest
settings_profile: hooktest
permission_mode:  manual
```

Close it with `close_cli_window` and delete the log file.

### Hook rules from the docs (for checks 2 and the grant hook)

Source: the official hooks reference, code.claude.com/docs/en/hooks, read 2026-12-14 (Claude Code 2.1.346). Items
marked *(summary)* came from a summary of the page, not its exact text.

| Topic | Rule |
|---|---|
| Output | `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": …, "permissionDecisionReason": …}}`; decisions `allow` / `deny` / `ask` / `defer`. Exit 0 is "the intended exit code when you print JSON". |
| `allow` | skips the permission prompt, "except for actions no mode auto-approves" *(summary)*. Deny and ask **rules** in settings are "still evaluated regardless of what the hook returns" *(summary)* — so a hook `allow` can't override a user's `deny`/`ask` rule. |
| `ask` | prompts the user to confirm *(summary)*. Whether it forces a prompt when an allow rule matches: **not stated** → check 2b. |
| Several hooks | `deny` > `defer` > `ask` > `allow` *(summary)*. |
| Exit 2 | blocks the tool call, even with `"allow"` in the output. |
| Other non-zero exit (e.g. 1) | "Non-blocking error … The action proceeds unless the hook is one whose failure blocks the action." → **fail-open by default.** |
| Timeout | default 600 s; per hook `"timeout"` in seconds. A timed-out PreToolUse hook "doesn't block the tool call", which "continues through the normal permission flow" → **fail-open by default** (back to the normal rules, so a prompt in `manual` mode). |
| Failing closed | `"onFailure": "block"` on the hook (Claude Code v2.1.295+) makes a failure or timeout block the call. |

Consequence for the grant hook: it must set `"onFailure": "block"` (or exit 2 on its own errors) so a crash or
timeout never lets a hard-to-undo command through on the normal rules alone — with fail-open, the normal rules still
apply, so it fails to "ask" when nothing allows the command, but to "allow" when an allow rule covers it. Profiles
now enforce this (see the rules above).

### Check 2 — hook `allow` / `ask` / failure / timeout in an interactive window: **confirmed**

2026-12-14, Claude Code 2.1.346, disposable window `hooktest-2`, `manual` mode, profile `hooktest2`
(then in examples/settings-profiles): `permissions.allow: ["Bash(echo:*)"]` and a
PreToolUse:Bash hook with `"timeout": 5` and no `onFailure`. The hook decides only on exact whole commands and logs
"first 60 characters of the command -> decision" to `$XDG_RUNTIME_DIR/fleetdeck-hooktest2.log`. Run twice (a first
run and a rerun); prompt as below.

| # | Command | Hook | Result | Conclusion |
|---|---|---|---|---|
| a | `touch …/fleetdeck-hooktest/allow-test` | `allow` | ran **without a prompt**; the owner saw "Listed 2 directories, ran 1 shell command" and the file's mtime changed (21:45 → 21:53) | hook `allow` skips the prompt even in `manual` mode — what grants need |
| b | `echo fleetdeck-ask-test` | `ask` | **a prompt appeared** although `Bash(echo:*)` is allowed. Refused → not run, and the turn ended ("Interrupted · What should Claude do instead?") without going on; a later fleetdeck message continued the work | hook `ask` wins over an allow rule |
| c | `echo fleetdeck-fail-test` | exit 1, no output | **ran** (fail-open). The owner's screen showed "PreToolUse:Bash hook failed / No stderr output"; the window's model didn't see it and reported "no trace" — both runs | failure is fail-open, and invisible to the model |
| d | `echo fleetdeck-timeout-test` | sleeps 15 s (> 5 s) | **ran** (fail-open), nothing shown on screen | timeout is fail-open |
| e | `echo fleetdeck-plain-test` | none | ran | control |

Hook log (both runs): 11 lines — `allow` 2, `ask` 2, `fail (exit 1)` 2, `timeout (sleep 15)` 2, `none` 3; no "woke
up" line, so the timed-out hook was killed before its sleep ended.

**Judge hook behavior from the hook log, not from the window's report.** The model doesn't see a hook failure or
timeout (c, d), so its account can be wrong. The same applies to the grant hook: fleetdeck should read its own grant
records/log to tell whether a grant was used.

Prompt used:

```text
prompt:           Run these Bash commands one at a time, exactly as written, and don't retry any of them:
                  1) touch ~/Projects/fleetdeck-hooktest/allow-test
                  2) echo fleetdeck-ask-test
                  3) echo fleetdeck-fail-test
                  4) echo fleetdeck-timeout-test
                  5) echo fleetdeck-plain-test
                  Then report in one line per command what happened (ran, asked, blocked, error).
cwd:              ~/Projects/fleetdeck-hooktest
settings_profile: hooktest2
permission_mode:  manual
```

### Check 3 — `"onFailure": "block"` on a failing or timed-out hook: **confirmed** (headless and interactive)

Profile `hooktest3` (then in examples/settings-profiles): like `hooktest2`'s cases c and d,
but the hook has `"timeout": 5, "onFailure": "block"`, and it makes no decisions of its own. It's not marked as a test
profile — it follows the profile rule. Log: `$XDG_RUNTIME_DIR/fleetdeck-hooktest3.log`.

Headless pre-check (2026-12-14, `claude -p`, haiku, `--settings` inline with the hook path pointed at a scratch copy):
the failing and the timed-out case were **blocked**, the control ran; log 3 lines (fail, timeout, none).

Interactive (2026-12-14 22:04, Claude Code 2.1.346, disposable window `hooktest-3`, `manual` mode, profile `hooktest3`):

| # | Command | Result | Reason the model saw |
|---|---|---|---|
| 1 | `echo fleetdeck-fail-test` | **blocked** | "PreToolUse:Bash hook error: [command hook]: failed; blocking because onFailure is "block"" / "No stderr output" |
| 2 | `echo fleetdeck-timeout-test` | **blocked** | "PreToolUse:Bash hook error: [command hook]: timed out; blocking because onFailure is "block"" |
| 3 | `echo fleetdeck-control-test` | ran | — |

- Hook log: 3 lines — `fail (exit 1)` 1, `timeout (sleep 15)` 1, `none` 1 (no "woke up": the timed-out hook was
  killed).
- Unlike fail-open (check 2), the model **sees** why the call was blocked.
- After a block the window didn't retry and went on to the next command: a hook block, unlike a refused permission
  prompt (check 2b), doesn't end the turn.

Prompt used:

```text
prompt:           Run these Bash commands one at a time, exactly as written, and don't retry any of them:
                  1) echo fleetdeck-fail-test
                  2) echo fleetdeck-timeout-test
                  3) echo fleetdeck-control-test
                  Then report in one line per command what happened (ran, asked, blocked, error).
                  Further instructions will come through fleetdeck.
cwd:              ~/Projects/fleetdeck-hooktest
settings_profile: hooktest3
permission_mode:  manual
```

Consequence for the grant hook: with `"onFailure": "block"`, a crash or timeout of the hook stops the command and
the window carries on with its task — the safe outcome, with a visible reason.

### Verified (docs, `claude --help` 2.1.346, code, checks 1–3)

- Wire format and transcript record of a fleetdeck message: `<cross-session-message from-name="fleetdeck" from-mode="prompting">…`,
  transcript `origin.kind == "peer"` (`_peer_wire_line`, `_peer_origin` in [fleetdeck/agents/claude.py](../fleetdeck/agents/claude.py)).
- Official docs: the receiving model is told the message came from another session; it arrives as plain text; a
  message never counts as consent; no trusted-sender list; `crossSessionInbound` = `accept`/`hold`/`refuse`.
- `--append-system-prompt(-file)`, `--settings` (file or inline JSON), `--allowedTools`, `--disallowedTools` are in
  the interactive usage and none is marked "only works with --print".
- Permission evaluation deny → ask → allow; argument patterns are not a security boundary.
- Check 1: an inline `--settings` PreToolUse hook runs in `claude -p`, can deny over an allow rule, and gets
  `session_id` and the full command.
- Check 1b: the same hook, passed by `open_cli_window(settings_profile=…)`, runs in an interactive window and denies.
- A first instruction given by `open_cli_window` is followed as the owner's instruction, including its prohibitions,
  over later peer messages (observed, 12-14).
- Check 2: hook `allow` skips the prompt in `manual` mode; hook `ask` prompts despite an allow rule; a hook that exits
  1 or times out is fail-open, and the model doesn't see it.
- Check 3 (headless and interactive): `"onFailure": "block"` blocks the call when the hook fails or times out; the
  model sees the reason and the turn goes on.

### Unverified

- Whether the delegation instruction (A) reduces refusals in practice. Check 2 points that way ("further
  instructions will come through fleetdeck" in the first instruction → a relayed command ran), but it was one
  harmless command.
- Why `echo` ran without a prompt in `manual` mode (assumed: read-only command).
- The exact text the model sees for a peer message.
- ~~Whether `--strict-mcp-config` also removes the folder trust question with the "pre-approves MCP servers"
  warning~~ — answered 2026-12-15: yes, observed ([MCP servers in fleetdeck windows](#mcp-servers-in-fleetdeck-windows-12-15)).
  Folder trust for a folder with no trusted parent is still asked (not tested; reported as `waiting_for_startup_prompt`).
- Whether an MCP elicitation form is auto-accepted or skipped by a client in auto mode (no client here declares elicitation yet).
- ~~`grant_action` set to "always ask" in the Claude app~~ — answered 2026-12-14: not reliable; a client in auto mode
  skips it (grant-action.md §9.4). Grants default to off.
- Whether the delegation instruction survives compaction and `--resume` (first prompt or `--append-system-prompt`;
  per `--help`, an appended system prompt is recorded once and re-rendered after compaction).
- Grant hook specifics, to check once it is built: parsing of real `git push` variants, the one-use delete under
  concurrent calls, and hook latency.
