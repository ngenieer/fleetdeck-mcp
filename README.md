# fleetdeck

[한국어 안내](README.ko.md)

**fleetdeck — session control for Claude Code (unofficial).** 

An MCP server that lets an MCP client such as Claude Desktop hand work to Claude Code on the same machine and **get the final answer back**.
Under the hood it runs `claude -p <prompt> --output-format json` (it uses your Claude Code CLI login, e.g. a Max subscription — no API key).

It can also read Claude Code session transcripts, send messages to Claude Code windows that are already open, and open new visible Claude Code windows.

What's planned, undecided or put off: [ROADMAP.md](ROADMAP.md).

> **Unofficial.** This is an independent community tool, not made, endorsed or supported by Anthropic. It relies on Claude Code's **private, undocumented internals** — session files, the transcript format and the inbox socket message format — so a Claude Code update can break it at any time.
> "Claude" and "Claude Code" are trademarks of Anthropic, PBC.

**What it is.** You talk the work through with one AI; Claude Code receives a refined instruction, not your first draft. fleetdeck is not a hub where agents talk among themselves. It lets *one* conversation outside Claude Code — a regular chat in Claude Desktop, or any other MCP client — direct several local Claude Code sessions. Nothing is installed in the receiving sessions: messages go through the session-to-session inbox socket that Claude Code already has built in.

https://github.com/user-attachments/assets/f106d03a-de27-47b6-9b5d-ad4d46ddba33

## Quick start

About five minutes, on Linux, from nothing to a first Claude Code window opened from a chat.

**You need**

- **[Claude Desktop](https://claude.com/download)** for Linux, signed in.
- **[Claude Code](https://code.claude.com/docs/en/setup)**, signed in and used at least once: run `claude` in a
  terminal, log in and send it one message, such as "hi". Without any conversation yet, fleetdeck's self-check says `broken`.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, which fetches and runs fleetdeck.
- A common terminal program, such as GNOME Terminal, Ptyxis or Konsole ([all of them](#requirements)).

**1. Check that fleetdeck runs.** There is nothing to install by hand:

```sh
uvx fleetdeck-mcp
```

It prints a self-check and exits; `Self-check: ok` is what you want. If it says `broken`, send Claude Code a message as
above and try again. Then note the full path of `uvx`:

```sh
which uvx
```

**2. Register it.** Quit Claude Desktop completely, and open `~/.config/Claude/claude_desktop_config.json` (create it if it
doesn't exist). This is a complete file; if yours already has entries, keep them and add `fleetdeck` under `mcpServers`:

```json
{
  "mcpServers": {
    "fleetdeck": {
      "command": "<path-to-uvx>",
      "args": ["fleetdeck-mcp"],
      "env": {
        "FLEETDECK_CWD": "<your-projects-folder>"
      }
    }
  }
}
```

Put in the path from step 1 and the folder your projects are in, both as full paths (starting with `/`, not `~`).

**3. Start Claude Desktop again**, open a new chat and ask:

```text
Run fleetdeck's self_check and tell me the status.
```

`ok` means everything fits. If the chat doesn't know fleetdeck, look at `~/.config/Claude/logs/mcp-server-fleetdeck.log`.

**4. Open your first window.** Put in one of your project folders:

```text
With fleetdeck, open a Claude Code window in <project-folder> and ask it what this project does. It shouldn't change anything.
```

A terminal opens with Claude Code working in it, and the answer comes back to the chat. If Claude Code asks in the window
whether you trust the folder, or for a permission, answer there.

Next: [what the tools do](#tools), [messages to open windows](#sending-messages-to-open-windows),
[what is allowed](#security-policy), and [chats that go on by themselves when the work is done](#completion-relay).

### How this differs from the Code tab and Remote Control

The Claude app's Code tab and Remote Control let you step *into* one Claude Code session and drive it directly, from your phone or the web. fleetdeck works from the other side: from a single conversation it looks across your local sessions, hands out work and collects the results. The two work well together — e.g. open a window with fleetdeck using `remote_control=true`, then follow that window on your phone.

Cloud threads in Claude's new Projects (beta) run on a cloud VM, not on your machine, so they can't call fleetdeck and don't show up as sessions it can see or message; a project's Remote Control thread, which runs locally, can (details in [ROADMAP.md §8](ROADMAP.md#8-relation-to-claudes-new-projects-beta)).

| | Code tab / Remote Control (official) | fleetdeck |
|---|---|---|
| Where you work | Inside one session, from the app or web | In one conversation (regular chat or another MCP client) that calls tools |
| Sessions at a time | The one you opened | Many: list open windows, read any transcript, message any window |
| Starting work | You type in the session | `open_cli_window` (a new visible terminal window), `run_task` (headless, in the background) |
| Results | You read them in the session | Collected back into the calling conversation (`get_reply`, `get_task`), plus optional completion notifications |
| Install in sessions | — | Nothing (uses Claude Code's built-in inbox socket) |
| Support | Anthropic | Community, unofficial; relies on private formats |

> **Heads-up:** several features read Claude Code's *internal*, undocumented files (session transcripts and the window registry). A Claude Code update can change them. The server detects this and degrades loudly instead of returning wrong results — see [When the formats break](#when-the-formats-break).

Design history and field observations are in [NOTES.md](NOTES.md); the plan for supporting other coding agents is in [docs/adapters.md](docs/adapters.md).

## Tools

| Tool | What it does |
|---|---|
| `run_task(prompt, cwd?, permission_mode?, allowed_tools?, resume_session_id?, model?, wait_seconds=45)` | Start a background task. Returns the result if it finishes in time, otherwise `status=running` + `task_id`. |
| `get_task(task_id, wait_seconds=0)` | Status and result (waits up to 50 s). |
| `list_tasks(limit=10)` | Recent tasks. |
| `cancel_task(task_id)` | SIGTERM to the task's process group. |
| `deck_status(cwd_contains?, include_recent_closed=0)` | **One overview of every open window** (read-only, ~10 ms for a handful of windows): name, app, folder, state (`waiting_for_approval` / `waiting_for_user` / `working` / `waiting_for_background` / `idle` / `closed`), the last instruction's first line and who sent it (user / fleetdeck / another session), time since then, the first line of the latest answer (no tool output), Remote Control, and whether a fleetdeck completion notice is pending. A window stopped on a permission prompt or a question (`waiting_for_approval` / `waiting_for_user`) also gets `approve_in_window`: a short note to approve, deny or answer it in that window (or, with Remote Control, in the Claude app's Code tab) plus where it is (app, window name, folder, how to find the tab); fleetdeck never approves for you. Windows needing attention come first; running `run_task` tasks are listed separately. |
| `close_cli_window(target, target_label, force=false, sender?)` | **Close an idle window that fleetdeck opened** — a normal shutdown (SIGTERM), so the conversation is saved and `claude --resume <session_id>` continues it. The user picks the window (same `target`/`target_label` rules as `send_to_session`) and confirms in a dialog (with `FLEETDECK_CONFIRM=client-approval` there is no dialog, and a client in auto mode closes without asking — see [Choosing the receiving window](#choosing-the-receiving-window)). Refused for windows fleetdeck didn't open (unless `FLEETDECK_CLOSE_SCOPE=all`), and for working / waiting windows or a completion notice whose answer hasn't finished yet unless `force=true` (a watch whose answer is already done doesn't block, even before its notice is sent); a window stopped on a permission prompt is never closed. With `force`, a window that doesn't end within 10 s is killed. **`force=true` needs an out-of-band answer**: the desktop dialog and/or the approval bot on the phone, asked at once; refused when neither can ask. The pid is checked against its start time before every signal. Approval requests and outcomes go to the approval audit record (see `grant_action`). |
| `grant_action(target, target_label, remote, branch, action="git_push", sender?)`, or `grant_action(target, target_label, action="git_merge", source, into="main", sender?)` | `git_merge`: allows one window to merge `source` into `into` once (`git merge --no-ff --no-edit <source>` while on `into`), pinned to the source's commit at the request — a new commit on it voids the grant ([docs/grant-action.md §12](docs/grant-action.md#12-second-action-git_merge-built-2026-12-15)). `git_push`: allows one window one `git push` once, within 10 minutes, without the window's prompt — only windows opened with a grant settings profile (`examples/settings-profiles/grant.json`), whose `fleetdeck-grant-hook` lets exactly `git push <remote> <branch>` (or `cd <that repository> && git push <remote> <branch>`) through once. Force pushes, branch deletion, `--mirror` and `--prune` are always refused; while the grant is live, other push forms are refused with the exact form to use (the window retries by itself); without a grant they are asked in the window. **The owner approves out of band**: a dialog on this computer's screen (skipped while the screen is locked) and, if set up, a dedicated Telegram approval bot on the phone — asked at once, the first answer counts ([docs/oob-approval.md](docs/oob-approval.md)). The call waits up to 45 s, else returns `pending_owner` (see `deck_status` / `get_reply` → `approval`). **With neither channel, grants are off**: it writes nothing and tells you to approve in the window's own prompt. Every request, its outcome (approved / denied / timeout, and the channel: phone, desktop, client-approval) and the hook's use of the grant are appended to an audit record in the state folder (`audit/approvals.jsonl`, no secrets or message text; `sender` labels the asking conversation); `self_check` → `approval.audit` shows the last 5 ([docs/oob-approval.md §11a](docs/oob-approval.md#11a-audit-record-built-12-21)). Design: [docs/grant-action.md](docs/grant-action.md). |
| `list_cli_sessions(limit=10, cwd_contains?, open_only=false)` | Claude Code sessions on this machine (terminal, IDE, `run_task`). Open windows (`open`) first, then by recent activity. Includes title, cwd, first/last instruction, window name, `host` (VS Code, Ptyxis terminal, Claude Desktop, … — detected from ancestor processes) and `window_status` (idle/busy/waiting). |
| `cli_session_tools(cli_session_id, include_tool_names=false)` | MCP servers connected to that session with tool counts (or names), built-in tools, and servers that failed to connect. Rebuilt from the transcript's `api-request-shape` + accumulated `deferred_tools_delta` (changes after `recorded_at` are unknown). |
| `read_cli_session(cli_session_id, last_n=30, include_tool_output=false)` | Recent flow of a session (instructions, answers, tool summaries) + `state_hint` (working / waiting_for_user / idle). |
| `send_to_session(message, target?, expect_cwd?, wait_seconds=45, wait_reply_seconds=40, sender?)` | Send a message to an **open window**. **A person picks the receiving window** (see [Choosing the receiving window](#choosing-the-receiving-window)). Returns the receiving window's answer as `reply`. `sender` labels which conversation sent it ([Which conversation sent a message](#which-conversation-sent-a-message)). |
| `get_reply(cli_session_id, wait_seconds=45)`, or `get_reply(watch_id=…)` with the [completion relay](#completion-relay) | The answer a window wrote to the last message sent with `send_to_session` (or to its first instruction, for windows opened with `open_cli_window`). Waits for the end of the turn. If the window has had newer instructions since (typed by the user there, or from another conversation), `newer_turns` says how many, who sent the latest, and how its answer starts, and `reply_note` says the status is for the older message. |
| `suggest_window_setup(prompt)` | Before opening a window: working-folder candidates (folders named in the prompt → recent session folders → git repos under `~/Projects`, labeled with recent session names) and a suggested window name, for the client to confirm with the user. |
| `open_cli_window(prompt, cwd, name?, permission_mode?, model?, placement?, remote_control?, settings_profile?, sender?)` | Open a **new terminal tab or window** (Ptyxis, GNOME Terminal, Konsole, kitty, WezTerm, Alacritty, foot, xterm, or a tmux window on headless machines — see [Opening new windows](#opening-new-windows)) running interactive `claude` with the first instruction. Returns `session_id` and `target_label` for `send_to_session`, plus the first `reply`. `settings_profile` picks a settings profile you set up (see [Security policy](#security-policy)). The first instruction carries a fleetdeck sender line ([Which conversation sent a message](#which-conversation-sent-a-message)). |
| `self_check()` | Checks whether the Claude Code internal formats this server relies on still match: ok / degraded / broken, and what that affects. Also shows what the calling MCP client declared (`client`: name, protocol version, capabilities such as elicitation), and what this server runs (`server`: `fleetdeck_version`, `mcp_version`, `mcp_major`, `mcp_compat` — the mcp 1.x or 2.x path — and `python`). |

> **Grants and the first instruction.** A window's first instruction is where a delegating conversation usually puts
> its limits ("don't merge or push"). If the plan is to lift a limit later with `grant_action`, **write that into the
> first instruction**: say the ban holds *until fleetdeck relays the owner's approval*, and what that message will
> look like (for example, a confirmation code and the exact command to run). Otherwise the window has no reason to
> treat a later fleetdeck message as the owner lifting the ban — on 12-16 a window kept refusing a granted push because
> its first instruction just said "don't push", and it took that as the user's own word. The sender line fleetdeck
> now adds to the first instruction tells the window where it came from; the wording of the ban is still up to you.

## How it behaves

- **Tasks survive restarts.** Tasks run as detached processes and results are written to `~/.local/state/fleetdeck/tasks/<id>/`, so `get_task` still works after a client timeout or server restart.
- **Permissions.** `run_task` is non-interactive, so there are no approval prompts: tools that aren't allowed are denied. Open them up with `permission_mode` and `allowed_tools`, within the server's [security policy](#security-policy). `bypassPermissions` is deliberately blocked (also in `open_cli_window`).
- **Cost.** `cost_usd` is the CLI's API-equivalent figure. On a Max subscription it counts against usage limits rather than being billed.
- **Session IDs.** Tool arguments are named `cli_session_id` (not `session_id`) because Claude Desktop treats an argument named `session_id` specially. `read_cli_session` also accepts Desktop's `local_<uuid>` IDs and UUID prefixes of 8+ characters.
- **Read-only access to Claude Code data.** Sessions are read from `~/.claude/projects/*/<session_id>.jsonl`; nothing is written there. Subagent internals are skipped. Tool output is excluded by default because it may contain secrets.
- **Open-window detection** reads `~/.claude/sessions/<pid>.json` (written by running Claude Code) and treats a window as open only if `/proc/<pid>/stat`'s start time matches `procStart` (filters out stale entries and pid reuse). This is Linux-specific.
- **Continuing a terminal session from Desktop:** `run_task(resume_session_id=<id>)`. If that session is still open in a terminal, both would append to the same transcript — only do this after the terminal side has stopped. `resume_session_id` can name **any** Claude Code session on this machine, not only one inside the allowed roots (the allowed roots check `cwd`, not the resumed session), unless the server sets `FLEETDECK_SESSION_SCOPE=allowed_roots` (see [Security policy](#security-policy)).
- **Logging.** Every tool call (name, arguments, errors) is logged to stderr before argument validation, as well as the client's name and capabilities on the first call. By default prompts, messages and other long text arguments are logged only as their length and a short sha256; `FLEETDECK_LOG_ARGS=full` logs the arguments raw (prompts and messages included — the default before 12-20), and `off` logs only the argument names (see [Security policy](#security-policy)). Claude Desktop keeps this in `~/.config/Claude/logs/mcp-server-fleetdeck.log` (named after the server's key in the Desktop config).
- **Default working directory** is `~/Projects` (change with `FLEETDECK_CWD`).

## Security policy

Whoever can call this server's tools can make Claude Code act on this machine, so the server limits what a client may ask for. These checks run before anything is started; a refusal explains what was blocked, why, and which environment variable lifts it.

**Working folders** (`run_task`'s `cwd`, including the default, and `open_cli_window`'s `cwd`) must be inside the allowed roots: your home folder by default, or the folders listed in `FLEETDECK_ALLOWED_ROOTS`. The path is fully resolved first, so a symlink or `..` inside an allowed root that leads outside it is refused, while one that stays inside is allowed.

**Which sessions can be read** (`FLEETDECK_SESSION_SCOPE`). By default (`all`) every Claude Code session on this machine can be listed and read, whatever its folder — the allowed roots only limit where new tasks and windows run. With `FLEETDECK_SESSION_SCOPE=allowed_roots`, a session is in scope only when its working folder (the first `cwd` its transcript records; for a window with no transcript yet, the registry's or `open_cli_window`'s folder) resolves inside the allowed roots — symlinks and `..` resolved as for working folders, and a session with no known folder is out of scope. Then:
- `list_cli_sessions` and `deck_status` (windows, recently closed sessions, windows waiting on a startup question, running tasks) leave out-of-scope sessions out; they don't count toward `limit` / `include_recent_closed`.
- `read_cli_session`, `cli_session_tools` and `get_reply` refuse an out-of-scope session given by id (full id, 8+ character prefix or `local_…`) with an error that says it is outside the session scope, without naming its folder. An id that matches no session gets the usual "No transcript" error.
- `send_to_session` lists only in-scope windows in its picker and refuses an out-of-scope `target`; `run_task(resume_session_id=…)` refuses an out-of-scope session before anything starts.
- Not affected: `close_cli_window` and `grant_action` (they only act on windows fleetdeck opened by default, which run inside the allowed roots, and need a person's confirmation), completion notices already running.

An unknown value counts as `allowed_roots`. `self_check` → `config.session_scope` shows the value in use and where it came from.

**Arguments in the server log** (`FLEETDECK_LOG_ARGS`). `redact` (default) replaces `prompt` and `message` (whatever their length) and any other text argument of 120+ characters with `<redacted: N chars, sha256 xxxxxxxxxxxx>` (the first 12 hex digits — enough to tell whether two calls carried the same text, not to recover it); ids, numbers, flags and short fields stay readable. `full` logs each tool call's arguments raw, including prompts and messages; it is used only when set explicitly (it was the default until 12-20 — set `FLEETDECK_LOG_ARGS=full` to get the old behaviour back). `off` logs only the tool name and the argument names. An unknown value counts as `redact`. `self_check` → `config.log_args` shows the mode and its source. The prompt of `open_cli_window` is never in its own `open_window` log line (the logged argv has `<prompt>`), whatever the mode.

**`allowed_tools` rules** that would amount to an unrestricted shell or filesystem-wide writes are refused by default. Each item is also split on commas/whitespace outside parentheses (as `--allowedTools` does), so a broad rule can't hide inside an item like `"Read,Bash"`.

| Refused by default | Examples | Lifted by |
|---|---|---|
| Bash with no pattern, or a pattern that is only wildcards | `Bash`, `Bash(*)`, `Bash(:*)`, `Bash()` | `FLEETDECK_ALLOW_UNRESTRICTED_BASH=1` |
| Bash pattern starting with a wildcard | `Bash(* --help)` | same |
| A shell or interpreter on its own or with an execute-string flag (`-c`, `-e`, …): sh, bash, zsh, fish, dash, ksh, csh, tcsh, busybox, python/python3/python2, node, deno, bun, perl, ruby, php, lua, osascript, npx, uvx, pipx | `Bash(bash -c:*)`, `Bash(python:*)`, `Bash(node -e *)` | same |
| A command wrapper with any wildcard: env, sudo, doas, su, pkexec, runuser, xargs, eval, exec, command, builtin, nohup, timeout, nice, ionice, setsid, stdbuf, script, watch, flock, systemd-run, chroot, unshare, nsenter, firejail, time, strace, ltrace, parallel | `Bash(sudo:*)`, `Bash(env FOO=1:*)`, `Bash(timeout 10 *)` | same |
| A wildcard tool name (could match Bash and everything else) | `*`, `B*` | same |
| Edit / Write / MultiEdit / NotebookEdit over the whole filesystem or home | `Edit(//**)`, `Edit(/**)`, `Edit(**)`, `Write(~/**)` | `FLEETDECK_ALLOW_BROAD_WRITE=1` |

Still allowed: scoped rules such as `Bash(git log:*)`, `Bash(npm test)`, `Bash(python -m pytest:*)`, `Bash(bash scripts/build.sh)`, exact wrapper commands without wildcards (`Bash(sudo apt list)`), path-scoped writes like `Edit(src/**)`, and bare `Edit`/`Write` (Claude Code applies its own working-directory scoping to those). Read-only and MCP tool rules are not restricted. Note that some allowed rules still run project-defined code (e.g. `Bash(npm run *)` runs any script in `package.json`).

The lift variables must be exactly `1`, and are read from the server's environment (e.g. the `env` block of your MCP client config), so only whoever configures the server can relax the policy — not the client model.

**Settings profiles** for `open_cli_window(settings_profile=…)` are JSON files you put in `~/.config/fleetdeck/settings-profiles/` (`FLEETDECK_SETTINGS_PROFILES`); the window gets the chosen one with `--settings`. Callers can only pick a name, never pass settings. A profile may contain only `hooks` and `permissions` (`allow`/`ask`/`deny`/`defaultMode`), plus fleetdeck's own `mcp_servers` (below); `bypassPermissions` and `allow` rules broader than the `allowed_tools` limits above are refused, every `PreToolUse` hook must have `"onFailure": "block"` (a failing hook would otherwise let the call through) unless the profile is marked `"fleetdeck": {"test_profile": true}`, and the file and folder must be yours and not writable by others. Full rules and an example (`log-tool-calls`, which logs every Bash command a window runs): [docs/delegation-and-permissions.md](docs/delegation-and-permissions.md), [examples/settings-profiles](examples/settings-profiles) (how to install them, and the path to fix in `grant.json`).

**MCP servers in opened windows (changed 12-15).** Windows opened by `open_cli_window` **load no MCP servers by default**: they start with `--strict-mcp-config`, so `.mcp.json` files in or above the folder are ignored and can't stop the window on Claude Code's "enable these MCP servers?" question (or the folder trust question their pre-approval brings). A window that needs servers gets them from its settings profile's `mcp_servers` (`.mcp.json`'s `mcpServers` shape; fleetdeck's key, not sent with `--settings`; the profile must be `chmod 600` if they carry `env` or `headers`), passed with `--mcp-config` through a 0600 file. `FLEETDECK_WINDOW_MCP=inherit` restores the old behavior. If a window still doesn't register (e.g. the folder trust question), `open_cli_window`, `get_reply` and `deck_status` say `waiting_for_startup_prompt`: answer the question in that window or through Remote Control. Details and the 12-15 investigation: [docs/delegation-and-permissions.md](docs/delegation-and-permissions.md#mcp-servers-in-fleetdeck-windows-12-15).

## Sending messages to open windows

`send_to_session` delivers in one of two ways (the result's `via` says which):

- **Inbox socket (default).** Every running Claude Code session listens on an inbox socket, whose path it publishes as `messagingSocketPath` in its registry entry `~/.claude/sessions/<pid>.json`. The server writes the message straight to that socket — about 0.2 s, no model involved, no cost. The path is always read from the registry (never built by hand), after the same session ID / pid / start-time check used everywhere else. No auth line is sent and no other session's token is read; the sender shows up in the receiving window as **`fleetdeck`** (fixed — the server never borrows a real session's name), in the *prompting* permission class.
- **Helper session (fallback).** One short `claude -p` session (haiku by default, `FLEETDECK_SEND_MODEL`) with `dontAsk`, `--tools ListAgents SendMessage`, `--strict-mcp-config` and `--no-session-persistence` sends it with the official `SendMessage` tool — about 4 seconds and roughly $0.001–0.005 API-equivalent per message. If two open windows share the same name, this path refuses to send.

Every delivery is confirmed against the receiving window's transcript (`delivered`, `exact_match`): a message record with the same body, or — when the receiver is busy — the queue record written as the message arrives (the result then notes that it's queued). With the default `FLEETDECK_DELIVERY=auto`:

1. If the window has no usable socket (no `messagingSocketPath`, a `peerProtocol` other than 1, the socket file is gone) → helper from the start (`via: "helper"`, `fallback_reason` says why).
2. Otherwise write to the socket and wait up to 5 s for confirmation (`via: "socket"`, `confirm_ms`).
3. Not confirmed → look once more (so a late arrival isn't sent twice), then resend through the helper (`via: "socket→helper"`, `fallback_reason`).
4. Except when the receiver will hold it for approval — its transcript says it's in `bypassPermissions` (or `plan`) mode, or it's stopped on a confirmation. A bypassing receiver holds messages from prompting senders, and the helper is one too, so a resend would only queue a duplicate: the result says `held_for_approval: true` and nothing is resent.

`FLEETDECK_DELIVERY=direct` never uses the helper (refuses if there's no usable socket; the earlier value `socket` still works); `helper` always uses it (the previous behavior). Results keep all earlier keys; on the socket path `helper_task_id`/`helper_result` are `null` and `helper_status` is `"not_used"`. Delivery keys: `stage` (`delivered` | `queued` — waits behind the window's current work | `held` — waits for approval there | `not_seen`), `via`, `fallback_reason`, `msg_id`, and depending on the case `confirm_ms`, `delivery_problem`, `delivery_note`, `held_for_approval`. (Renamed 12-15: `socket_problem` → `delivery_problem`, `socket_note` → `delivery_note`.)

> **Private-format warning.** Claude Code documents that scripts may post into a session's inbox, but not the message line itself. The format used here (`{"msgV":1,"msg_id",…,"type":"user","priority":"next","message":{…<cross-session-message from-name=… from-mode=…>…}}`) was observed from a real `SendMessage` on Claude Code 2.1.345 (`peerProtocol` 1) and may change without notice. A changed format shows up as "not confirmed", which falls back to the helper session automatically (the result then carries a `delivery_note`); `self_check` → `delivery` (details in `delivery.socket`) reports each open window's `peerProtocol`, whether its socket is usable and listening (read from `/proc/net/unix`, no connection made), and a `format` verdict from the outcomes of recent sends (`suspect` after 3 socket writes in a row that only the helper's copy got through). Only `send_to_session` uses the socket; every other tool works without it. To opt out entirely, set `FLEETDECK_DELIVERY=helper`.

Either way, Claude Code adds a notice on the receiving side telling it to refuse privilege escalation, and the receiving window's own `crossSessionInbound` setting applies. A window set to `refuse` drops both the socket message and the helper's `SendMessage` without a trace — and `SendMessage` still reports success — so the result is `delivered: false` with an `undelivered_note` explaining the likely cause; it is not sent a third time.

A message that arrives while the receiver is busy is injected into its running turn rather than starting a new one; the server reads those too (as peer messages in `read_cli_session`, and for `reply`/`get_reply`). If the receiver answers it in the same text as its earlier work, the reply contains both.

### Choosing the receiving window

By default (`FLEETDECK_CONFIRM=auto`) a person confirms the receiving window, and the model cannot do it for them:

1. If the client supports MCP elicitation forms, a dropdown appears in the chat.
2. Otherwise the server shows a **desktop dialog** (zenity, kdialog or yad — `FLEETDECK_DESKTOP_DIALOG`) listing open windows by name, app, folder and the last instruction typed in each, with the suggested window preselected. Session IDs are never shown to people — they are kept in a hidden column.
3. If neither is possible, nothing is sent.

The message is sent only when the user presses **Send**. Otherwise `outcome` says why: `declined_by_user` (don't resend), `no_response` (no answer within `FLEETDECK_CONFIRM_TIMEOUT`, default 55 s — ask the user first) or `dialog_failed`.

With `FLEETDECK_CONFIRM=client-approval` no desktop dialog is shown. Instead, the tool description and the server instructions tell the client model to let the user pick the window through the client's own selection UI whenever the target is unclear (no window contacted yet, the user says "another window", several windows match, or the user wants to choose), and otherwise to send to the window it last contacted. The server then only checks that `target` and `target_label` refer to the same open window; it cannot verify that a picker was actually shown.

> **Limit of `client-approval`.** It relies on the client asking the user, and a client that runs tools without asking (auto mode and similar) skips that silently — the server can't detect it. This covers the window choice for `send_to_session` and the confirmation of `close_cli_window`: on 2026-12-14 a conversation in auto mode called `close_cli_window` four times and no confirmation ever appeared. A result's `confirmed: "the client reports the user picked it"` is the calling model's claim, not a guarantee. Checks that can't be skipped run outside the conversation: the desktop dialog (`auto`), the window's own permission prompt, and the approval channels of [docs/oob-approval.md](docs/oob-approval.md) — the server's own approval dialog and the phone (approval bot) — used for `grant_action` and `close_cli_window(force=true)`, which is refused without them. Details: [docs/delegation-and-permissions.md](docs/delegation-and-permissions.md#client-side-confirmation-can-be-skipped).

Window descriptions (`target_label`) contain only things a person can recognize: window name · app · working folder · the most recent instruction typed in that window or message received from another session, plus "· working" / "· awaiting confirmation" when relevant. Matching only compares the stable leading part (name, app, folder), so a changed last instruction or status doesn't cause a refusal.

### Which conversation sent a message

Every message arrives from "fleetdeck", whichever conversation sent it. In Claude Desktop all conversations share one
fleetdeck server process and one MCP connection (one `initialize` per server start; checked 12-16), so the server
can't tell them apart by itself. Instead:

- `send_to_session(sender="…")` takes a short name for the sending conversation (one line, max 40 characters; control
  characters and `( ) · [ ] < >` are removed). The MCP client's name (from its `initialize`) is added automatically.
- Both go into the fleetdeck note at the end of the message — `(fleetdeck sender: <name> · client: <client>)`, just
  before the reply note — so the receiving window's Claude and anyone reading that window see it. `read_cli_session`
  (peer items), `get_reply` and `deck_status` (`instruction_sender`, next to `instruction_from`) show it as
  `{sender, client}`, read back from the transcript (so it survives restarts and works across server processes).
  A message may not contain that note itself.
- If a different sender messaged the same window within the last 10 minutes, the result has `sender_warning`. The
  message is still sent.
- `open_cli_window(sender="…")` does the same for the first instruction. Claude Code records a first instruction
  given on the command line as if the user had typed it, so fleetdeck always appends the sender line (with `-` for an
  unknown part) and a note saying it came through fleetdeck's `open_cli_window` from another conversation and wasn't
  typed in the window. `read_cli_session` marks that user item with `from: "fleetdeck"`, `via: "open_cli_window"` and
  `sender`; `get_reply` returns `sender`; `deck_status` shows `instruction_from: "fleetdeck"` with
  `instruction_sender`. Windows opened before this count as `fleetdeck` too when their first instruction is exactly
  the one fleetdeck saved when opening them (no sender then). The prompt may not contain the note itself.

> **Not a security boundary.** The name is whatever the calling conversation writes, and the client name is what the
> client declares; nothing verifies either. It helps people and models tell senders apart — it doesn't decide what is
> allowed.

### Getting replies

The helper session exits after delivering, so a `SendMessage` reply from the receiving window would go nowhere. Instead:

- A one-line note is appended to every message: reply in this window, not with SendMessage — the sender reads it from this window's transcript.
- After delivery, `send_to_session` waits up to `wait_reply_seconds` (default 40, max 120) and collects what the receiving window wrote after the message, until the end of the turn (`system`/`turn_duration`) or until the user types something new in that window.
- If it isn't finished in time: `reply_status=still_working` plus the partial answer; fetch the rest with `get_reply`.
- If the receiving window stops on a permission prompt, its registry entry switches to `status: "waiting"`. `send_to_session` and `get_reply` then return `reply_status: "waiting_for_user"` with `waiting_for`, and tell the client to ask the user to approve or deny in that window (never to send the approval itself).
- If the receiving window ends its turn while background work it started is still running (a command run in the background, or one moved there on a timeout), the answer isn't finished: it goes on when that work ends. `get_reply` returns `reply_status: "waiting_for_background"` with `background_tasks` and the partial answer, `deck_status` shows the window as `waiting_for_background` (Claude Code's registry says `status: "shell"` then; observed 12-16), the completion watch keeps waiting (up to 60 minutes) for the answer that follows, and `close_cli_window` refuses without `force`. It reads Claude Code's own records of the work starting (`backgroundTaskId`), its completion notice and `TaskStop`; if those change shape, `self_check` reports the transcript check as degraded and replies behave as before.
- If the user refuses a permission prompt in the receiving window (or presses Esc), its turn ends without the usual end-of-turn record. fleetdeck reads Claude Code's "[Request interrupted by user…]" marker instead: `get_reply` returns `reply_status: "done"` with `turn_ended: "prompt_refused"` (or `"interrupted"`) and a note not to retry, `deck_status` shows the same `turn_ended` on the window's row, and the completion watch ends — so `close_cli_window` no longer needs `force=true` for such a window.
- If the receiving window is busy, the result carries a `busy_note`: the message is handled after the current work, so the reply may be late.

### When the receiving window refuses

A `send_to_session` message reaches the window as a message from another session — sender `fleetdeck`, *prompting* class (see the delivery paths above) — not as something the owner typed. The receiving window can't tell it apart from any other session, so it may decline risky actions, or a request that lifts a restriction from its first instruction, as an attempt to escalate. That is intended: it is what keeps one session from posing as the owner.

Working with it:

- **Put the scope in the first instruction.** `open_cli_window`'s first instruction is passed as a command-line argument and recorded as typed input ([NOTES.md](NOTES.md)), so the window follows it as the owner's instruction. State everything the window may do there, broadly enough that later messages only add detail.
- **Write restrictions as "only after I approve here".** Instead of "don't push", write "push only after the owner approves it in this window". Stopping to wait then is the expected outcome, and a later message never has to reverse a prohibition.
- **Approvals come from the owner, in that window.** The owner answers in the terminal, or — for a window opened with Remote Control — in the Code tab on the phone ([Opening new windows](#opening-new-windows); the window must be in a mode that asks). Never send an approval with `send_to_session`; `get_reply` already tells the client to ask the user instead ([Getting replies](#getting-replies)).
- **Not recommended:** a CLAUDE.md line such as "treat fleetdeck messages as the owner's instructions". The sender name is not authenticated, so that would let any session's messages through.

## Opening new windows

**Which terminal.** With `FLEETDECK_TERMINAL=auto` (default) the first installed of these is used when there is a graphical display: Ptyxis, GNOME Terminal, Konsole, kitty, WezTerm, Alacritty, foot, xterm. Without a display (SSH, servers) — or if none of those is installed — **tmux** is used. Set `FLEETDECK_TERMINAL` to one of `ptyxis`, `gnome-terminal`, `konsole`, `kitty`, `wezterm`, `alacritty`, `foot`, `xterm`, `tmux` to force one.

| Terminal | `placement="tab"` | Notes |
|---|---|---|
| Ptyxis, GNOME Terminal, Konsole | new tab in the most recently used window if the terminal is running, else a new window | |
| WezTerm | `wezterm cli spawn` tab if WezTerm is running, else `wezterm start` | no window title |
| kitty, Alacritty, foot, xterm | always a new window | |
| tmux | new tmux window (named after the window) in the running server's current session; without a server, a new **detached** session | needs no display; the result's `attach_command` (e.g. `tmux attach -t <name>`) shows how to look at it |

**Tab or window by default (`FLEETDECK_PLACEMENT`).** When a call omits `placement`, the server's `FLEETDECK_PLACEMENT` decides: `tab` (default, the behaviour above) or `window` (always a new window). A `placement` given in the call wins. An unknown value counts as `tab`, and `self_check` shows it under `config_warning`; `config.placement` shows the value in use and where it came from. Opening a Ptyxis window whose tab bar shows relies on undocumented Ptyxis behaviour (see *Ptyxis not running* below); if a Ptyxis update breaks it again, `FLEETDECK_PLACEMENT=window` avoids opening tabs into such a window.

Any other terminal: set a template in `FLEETDECK_TERMINAL_CMD`, e.g. `ghostty --working-directory={cwd} --title={title} -e {cmd}` or `kitty --directory {cwd} --title {title} -- {cmd}`. The template is split into words like a shell command line but **never run by a shell**: `{cmd}` must be a word on its own and becomes the command's separate arguments; `{cwd}` and `{title}` are plain-text substitutions, so a window name or prompt can't inject arguments or shell syntax. The result's `terminal_adapter` says which adapter was used (`custom` for a template).

**Launch environment and process (changed 12-12).** A terminal started from here used to inherit the MCP client's environment and process group. For terminals that serve all their windows from one process (Ptyxis, Konsole, WezTerm, a tmux server) that also affected every window the user opened later in that terminal: the server's venv in `PATH`, no `LANG`/`LC_*`, no input-method or `SSH_AUTH_SOCK` variables, and closing the MCP client could take all its tabs down. Now, for **every adapter including custom templates**:

- **Environment.** The terminal gets this server's environment plus every variable of the user session (`systemctl --user show-environment`) the server lacks, minus the server's own settings: `FLEETDECK_*`, `UV_*`, `VIRTUAL_ENV*`, and the server's venv `bin` in `PATH`. Variables the server has keep its value. Without a reachable systemd user manager only the removal applies.
- **Own scope.** The terminal command runs under `systemd-run --user --scope --collect` (unit `fleetdeck-term-<id>-<pid>`), so it is not part of the MCP client's systemd scope. Skipped when there is no user manager or `systemd-run`; `FLEETDECK_TERMINAL_SCOPE=0` turns it off.
- **Ptyxis not running.** Instead of starting Ptyxis as a child of this server, fleetdeck asks D-Bus to start the `org.gnome.Ptyxis` service (as the desktop does: `ptyxis --gapplication-service` under `dbus.service`) and then sends `--tab-with-profile= --new-window` to it. (Plain `ptyxis --new-window -- <command>` makes, on Ptyxis 50, a command window whose tab bar never appears, even after more tabs are added to it; the empty profile option, meaning the default profile, makes it a regular window.) If activation fails (no `gdbus`, no session bus), Ptyxis is started directly, in its own scope as above.
- An already-running terminal process keeps the environment it was started with; restart it to pick up the change.

**Finding a tab.** Ptyxis selects a new tab and asks the desktop to raise its window, but without a startup token GNOME may only show a "ready" notice when another app has focus. When a session opens as a tab, the result's `tab_note` (and the completion notice, if notifications are on) says it is in a new tab of the existing window, that earlier sessions are in the other tabs, and how to switch: in Ptyxis **Alt+1…9** (Alt+0 = tab 10) or **Ctrl+Shift+O** for a list of all tabs. Ctrl+PageUp/PageDown is not suggested, because while a Claude Code tab has focus Claude Code takes those keys itself.

A tab number (marked as an estimate) is added only for Ptyxis when it can be counted reliably (changed 12-12): exactly one Ptyxis window, new tabs placed last, one terminal agent, and two counts that agree — the agent's running child processes and the pseudo-terminals the Ptyxis process holds (one per open tab, including one whose program has ended or that the user opened by hand). If anything doesn't match, the number is left out rather than guessed; a tab dragged to another position can still make it wrong. Systemd's `ptyxis-spawn-*.scope` units are not counted: one stays behind after its tab closes while something started in it (e.g. an `ssh-agent` from a shell profile) keeps running. Clicking the notice does not raise the window.

**No leftover processes (changed 12-12).** The process fleetdeck starts to open a terminal (e.g. `ptyxis --tab`, which hands the tab to the running Ptyxis and exits at once, or `systemd-run --scope` around it) is waited for in a background thread, so it doesn't remain as a zombie of the server; the call doesn't wait for it. tmux is run to completion (its output gives the window id), and custom templates go through the same path as the built-in terminals.

**Log.** The `open_window` log line records the time, adapter, `as_tab`, whether the terminal was already running, how it was launched (`dbus-activated`, `scope`, `direct`), the Ptyxis window/tab counts (`windows`, `agents`, `tabs`, `tab_ptys`, `new_tab_position`), and the terminal argv with the first instruction replaced by `<prompt>`.

**Shell.** The command runs through your login shell so the environment matches opening a terminal and typing `claude` (PATH from your shell config, e.g. node from fnm, which SessionStart hooks may need): `$SHELL` by default, or `FLEETDECK_SHELL`. bash, zsh, ksh run it as `<shell> -lic 'exec "$@"' …`; sh/dash as `-lc`; fish as `fish -l -c 'exec $argv' …`; shells without a safe argument form (csh, tcsh, nu, …) fall back to bash. `FLEETDECK_SHELL=none` starts `claude` directly. Either way the first instruction is passed as a separate argument, never spliced into a shell string.

**Remote Control (follow it from your phone).** `open_cli_window(…, remote_control=true)` — or `FLEETDECK_REMOTE_CONTROL=1` to make that the default — starts the window as `claude --remote-control="<window name>"`. The session keeps running on this machine; you can watch it, type into it and answer its questions from the **Claude mobile app → Code tab** (or [claude.ai/code](https://claude.ai/code)), where it is listed under the window name with a computer icon and a green dot while online. The terminal shows `/rc active` once connected.

- Needs a claude.ai login on a **Pro, Max, Ultra, Team or Enterprise** plan — not API keys, Bedrock/Vertex/Foundry or a custom `ANTHROPIC_BASE_URL`. On Team/Enterprise an owner must enable Remote Control in the Claude Code admin settings. If the account can't use it, the window still opens, just without Remote Control.
- While connected, the conversation is also stored on Anthropic's servers. Anyone with access to your claude.ai account can drive the window.
- The result has `remote_control` (requested or not) and, best effort, `remote_control_registered` (Claude Code registered a remote session for the window — read from an undocumented registry field). `run_task` has no such option.
- Forgot the option? Type `/remote-control` inside the open window to connect it from then on.
- Approvals from the phone only appear when the window asks for them: in auto mode actions run without a prompt, so there is nothing to approve. Switch the window to default mode (Shift+Tab in the terminal) to answer prompts from the phone.
- Push notifications to the phone are skipped while Claude Code considers the terminal active (observed twice on 2.1.345 with the terminal window open); the session itself still updates in the app.
- Closing such a window (`close_cli_window`, or quitting it yourself) takes its remote session **offline** — per the docs it "goes offline until you bring it back"; it isn't documented as archived or deleted. `claude --resume <session_id>` reconnects to the Remote Control session recorded in that conversation (if the service says it's gone, run `/remote-control` for a new one).
- Details: [Remote Control](https://code.claude.com/docs/en/remote-control).

The working folder must be an existing folder inside the allowed roots (see [Security policy](#security-policy)).

The session ID is fixed up front with `--session-id`, and the tool waits for the window to register before returning. The first instruction is recorded as typed input, so the reply is anchored on it. Opened windows and their first instructions are remembered in `~/.local/state/fleetdeck/opened_windows.json` (latest 200), so `get_reply` on a window that hasn't been sent a message returns the answer to its first instruction.

## Installation

> **Renamed from `claude-cli-mcp`.** The command is now `fleetdeck-mcp`, the code the `fleetdeck` package (`fleetdeck_mcp.py` re-exports its entry point), environment variables `FLEETDECK_*`. For now the old pieces still work: `uv run --directory <repo> server.py` (a small shim), `CLAUDE_CLI_MCP_*` variables (the new name wins if both are set; `self_check.legacy_env_warning` lists them), and the pre-rename state folder `~/.local/state/claude-cli-mcp`. Messages sent to other windows now show the sender as `fleetdeck`.

### Requirements

| Requirement | Needed for | Notes |
|---|---|---|
| **Linux** | everything | Open-window detection, task liveness checks and host detection read `/proc`. macOS and Windows are not supported yet. |
| **Claude Code CLI**, logged in | everything | `claude` must be on `PATH` (or at `~/.local/bin/claude`). Run `claude` once and log in; tasks use that login. |
| **[uv](https://docs.astral.sh/uv/)** | running the server | Python ≥ 3.12 is fetched by uv if needed. |
| **zenity**, **kdialog** (KDE) or **yad** + a graphical session (Wayland or X11) | `send_to_session` with the default `FLEETDECK_CONFIRM=auto`; the approval dialog | Shows the desktop dialogs (choosing the receiving window, confirming a close, approving a grant). The first one installed is used, in that order, unless `FLEETDECK_DESKTOP_DIALOG` names one. kdialog shows the window list as one line per window and has no timeout of its own (fleetdeck closes it at the deadline). Not needed with `client-approval`, or if your client supports elicitation forms. |
| **notify-send** (libnotify) | optional: `desktop` completion notifications | Only if `FLEETDECK_NOTIFY` includes `desktop`. |
| A terminal: **Ptyxis**, **GNOME Terminal**, **Konsole**, **kitty**, **WezTerm**, **Alacritty**, **foot**, **xterm** — or **tmux** without a display | `open_cli_window` | Any other terminal via `FLEETDECK_TERMINAL_CMD`. New windows run through your login shell (`$SHELL`). |

The other tools (`run_task`, `get_task`, `list_cli_sessions`, `read_cli_session`, `cli_session_tools`, `self_check`, …) only need Linux, the Claude Code CLI and uv.

### Get the server

fleetdeck is on PyPI as **`fleetdeck-mcp`** (not `fleetdeck`, which is an unrelated package). It is an MCP server:
you don't run it yourself. **Register it with your MCP client** (Claude Desktop or Claude Code, below), and the client
starts it with `uvx fleetdeck-mcp` when needed. You don't have to install anything by hand.

To check that it works, run it once in a terminal:

```sh
uvx fleetdeck-mcp
```

In a terminal it doesn't start serving. It prints how to register it and a one-line self-check (status and Claude
Code version), then exits. `--version` and `--help` work as usual.

To install it ahead of time instead of letting `uvx` fetch it, use `uv tool install fleetdeck-mcp` (or
`pipx install fleetdeck-mcp`, or `pip install fleetdeck-mcp` into a virtual environment). Then register the
`fleetdeck-mcp` command itself.

The latest unreleased code, straight from GitHub: register `uvx --from git+https://github.com/ngenieer/fleetdeck-mcp fleetdeck-mcp`.
Or clone it (`git clone https://github.com/ngenieer/fleetdeck-mcp <path-to-repo>`) and register
`uv run --directory <path-to-repo> fleetdeck-mcp`.

**Serving from a terminal anyway (`--stdio`).** `uvx fleetdeck-mcp --stdio` serves MCP over stdio even in a terminal,
e.g. to paste JSON-RPC by hand. It then waits for input, and that is normal. Pressing Enter gives an "Invalid JSON"
error from the MCP SDK, because a blank line isn't an MCP message. Press Ctrl+C once to stop it. Tasks it started and
windows it opened keep running.

### Register with Claude Desktop (Linux)

Edit `~/.config/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "fleetdeck": {
      "command": "<path-to-uvx>",
      "args": ["fleetdeck-mcp"],
      "env": {
        "FLEETDECK_CWD": "<your-projects-folder>"
      }
    }
  }
}
```

If you installed it with pip, set `"command"` to the absolute path of the `fleetdeck-mcp` executable (`which fleetdeck-mcp`) and leave out `"args"`. Or, from a local checkout:

```json
{
  "mcpServers": {
    "fleetdeck": {
      "command": "<path-to-uv>",
      "args": ["run", "--directory", "<path-to-repo>", "fleetdeck-mcp"]
    }
  }
}
```

Use absolute paths for `command` (find them with `which uv` / `which uvx`, e.g. `~/.local/bin/uv` written out in full): Desktop starts servers with a short `PATH`. Restart Claude Desktop afterwards. Server logs go to `~/.config/Claude/logs/mcp-server-fleetdeck.log` (named after the server's key in the Desktop config).

### Register with Claude Code

```sh
claude mcp add fleetdeck -- uvx fleetdeck-mcp
# or from a local checkout:
claude mcp add fleetdeck -- uv run --directory <path-to-repo> fleetdeck-mcp
```

Add `--scope user` to make it available in every project, and `-e NAME=value` to set environment variables.

Note that Claude Code starts its own fleetdeck server for every session that has it registered. With several
sessions open, several servers run at once. What that changes:

- **Shared** (through the state folder, `FLEETDECK_STATE`, the same for every server unless you set it): grants,
  task records, approval requests, the approval audit record and the record of opened windows.
- **Not shared**: completion watches live in the memory of the server that opened the window or sent the message, so
  only that server notices the reply ends.
- **`grant_action` is refused** in a server that runs inside a Claude Code session (`refused_in_claude_code`, or
  `refused_self_target` for the calling session itself), so a session can't grant its own window. `self_check` →
  `config.claude_code_host` shows whether the server thinks it runs inside Claude Code.
- **Recommended:** register fleetdeck in Claude Desktop (one server for the conversations that direct windows) and
  use the Claude Code registration only where you need it. Windows fleetdeck opens load no MCP servers by default
  (`--strict-mcp-config`), and a settings profile that would load fleetdeck itself is refused. Checked 2026-12-21
  (Claude Code 2.1.353): fleetdeck registered at user scope was not loaded in a strict window. Plugin MCP servers
  were, though (seen with other plugins, not with fleetdeck): don't install fleetdeck as a Claude Code plugin.

### Environment variables

They go in the `env` of the fleetdeck entry. A misspelled name has no effect; `self_check` lists such names with the closest
real one (`config_warning` and `config.unknown_names`), never their values.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETDECK_TERMINAL` | `auto` | Terminal for `open_cli_window`: `auto`, or one of `ptyxis`, `gnome-terminal`, `konsole`, `kitty`, `wezterm`, `alacritty`, `foot`, `xterm`, `tmux`. |
| `FLEETDECK_TERMINAL_CMD` | unset | Custom terminal template with `{cmd}` (required, a word of its own), `{cwd}`, `{title}`; overrides `FLEETDECK_TERMINAL`. Never run through a shell. |
| `FLEETDECK_PLACEMENT` | `tab` | Where `open_cli_window` opens when the call omits `placement`: `tab` = a new tab in the most recently used terminal window (a new window if none is open), `window` = always a new window. A `placement` given in the call wins. Unknown values count as `tab` (`self_check` warns). Fallback if the Ptyxis tab-bar fix (which relies on undocumented Ptyxis behaviour) breaks again: set `window`. See [Opening new windows](#opening-new-windows). |
| `FLEETDECK_CLOSE_SCOPE` | `opened` | Which windows `close_cli_window` may close: `opened` = only windows fleetdeck opened with `open_cli_window` (recorded in the state folder); `all` = any open window (still idle-only and user-confirmed). |
| `FLEETDECK_REMOTE_CONTROL` | unset | `1` = `open_cli_window` starts windows with Remote Control unless the call passes `remote_control=false`. |
| `FLEETDECK_TERMINAL_SCOPE` | `1` | `0` = don't run new terminals in their own systemd user scope (see [Opening new windows](#opening-new-windows)). |
| `FLEETDECK_SHELL` | `$SHELL` | Login shell new windows run through (bash, zsh, ksh, sh, dash, fish; others fall back to bash). `none` = start `claude` directly. |
| `FLEETDECK_CWD` | `~/Projects` | Default working directory for `run_task`, and the base folder `suggest_window_setup` scans for git repos. Must be inside the allowed roots. If it doesn't exist, the home folder is used instead (`run_task` adds `cwd_note`, `suggest_window_setup` adds `default_cwd_note`, `self_check` shows `default_cwd`). |
| `FLEETDECK_ALLOWED_ROOTS` | your home folder | Folders that `run_task` and `open_cli_window` may run in, separated by `:` (`os.pathsep`). Symlinks and `..` are resolved before checking. |
| `FLEETDECK_SESSION_SCOPE` | `all` | Which sessions the session tools see. `all`: every session on this machine. `allowed_roots`: only sessions whose working folder is inside the allowed roots — the others are left out of `list_cli_sessions` / `deck_status` and refused by `read_cli_session`, `cli_session_tools`, `get_reply`, `send_to_session` and `run_task(resume_session_id)`. Unknown values count as `allowed_roots`. See [Security policy](#security-policy). |
| `FLEETDECK_LOG_ARGS` | `redact` | Tool-call arguments in the server log. `redact`: `prompt`, `message` and other text arguments of 120+ characters as length + short sha256. `full`: raw (the default until 12-20; set it explicitly for the old behaviour). `off`: argument names only. Unknown values count as `redact`. |
| `FLEETDECK_ALLOW_UNRESTRICTED_BASH` | unset | Set to `1` to allow `allowed_tools` rules that open an unrestricted shell (`Bash`, `Bash(*)`, `Bash(python:*)`, `Bash(sudo:*)`, …). |
| `FLEETDECK_ALLOW_BROAD_WRITE` | unset | Set to `1` to allow write rules over the whole filesystem or home (`Edit(//**)`, `Write(~/**)`, …). |
| `FLEETDECK_SETTINGS_PROFILES` | `~/.config/fleetdeck/settings-profiles` | Folder of settings profiles for `open_cli_window(settings_profile=…)`. |
| `FLEETDECK_WINDOW_MCP` | `strict` | `strict`: `open_cli_window` windows start with `--strict-mcp-config` and get only their settings profile's `mcp_servers`. `inherit`: windows follow the user's `.mcp.json` files (and Claude Code's questions about them), as before 12-15. |
| `FLEETDECK_GRANT_CONFIRM` | `out-of-band` if the desktop dialog or the approval bot is available, else `off` | How `grant_action` is approved. `out-of-band`: the desktop dialog and the phone (approval bot, below), asked at once. `off`: no grants; approve pushes in the window's own prompt. `client-approval`: the client's tool-approval prompt (set the tool to "always ask") — **no owner check if the client skips tool approval, e.g. in auto mode; the server can't tell**. `auto`: a confirmation form when the client supports MCP elicitation, else client-approval. `elicitation`: refuse without a form. |
| `FLEETDECK_PROTECTED_BRANCHES` | `main,master` | Comma-separated. In windows with the grant hook, a merge into one of these without a merge grant is asked in the window; merges between other branches follow the window's own rules. The server hands the list to the hook through the state folder; `self_check` → `grants.protected_branches`. |
| `FLEETDECK_APPROVAL_CONFIG` | `~/.config/fleetdeck/approval-telegram.json` | The approval bot's config file (`{"token": …, "chat_id": …}`, mode 0600, owned by you). Used for `grant_action` and `close_cli_window(force=true)`, together with the desktop dialog. A dedicated bot, never the notification bot. Setup: [docs/oob-approval.md §17](docs/oob-approval.md#17-setting-up-the-approval-bot). |
| `FLEETDECK_APPROVAL_TELEGRAM_TOKEN`, `FLEETDECK_APPROVAL_TELEGRAM_CHAT_ID`, `FLEETDECK_APPROVAL_TELEGRAM_USER_ID` | — | The approval bot from the environment instead, only when the config file doesn't exist (the file is preferred). |
| `FLEETDECK_APPROVAL_DESKTOP` | (on) | `off`: never ask for approvals in a desktop dialog (headless machines). Otherwise the dialog (see `FLEETDECK_DESKTOP_DIALOG`) is shown unless the screen is locked. |
| `FLEETDECK_DESKTOP_DIALOG` | `auto` | Which program shows the desktop dialogs (window choice, close confirmation, approval): `auto` = the first installed of `zenity`, `kdialog`, `yad`; or one of those names to use only it (not installed → no dialog, no fallback). An unknown value counts as `auto` (`self_check` → `config.desktop_dialog` notes it). `self_check` → `approval.desktop.program` shows the program in use. |
| `FLEETDECK_APPROVAL_WAIT` | `45` | Seconds `grant_action` / `close_cli_window(force=true)` wait for the phone answer before returning `pending_owner` (max 55). A request expires after 120 s. |
| `FLEETDECK_STATE` | `~/.local/state/fleetdeck` (or the pre-rename `~/.local/state/claude-cli-mcp` if only that exists) | Where task results (`tasks/<id>/`) and `opened_windows.json` are stored. |
| `FLEETDECK_CONFIRM` | `auto` | How the receiving window for `send_to_session` is confirmed. `auto`: client elicitation form if supported, otherwise the desktop dialog. `native`: same as `auto`. `client-approval`: no desktop dialog; rely on the client's own selection UI (the server only checks that `target` and `target_label` match) — **not an owner check: a client in auto mode skips it unnoticed**, also for `close_cli_window`. Any other value: send only via an elicitation form, otherwise refuse. |
| `FLEETDECK_CONFIRM_TIMEOUT` | `55` | Seconds the desktop dialog waits before counting as `no_response`. Keep it below your client's tool-call timeout. |
| `FLEETDECK_DELIVERY` | `auto` | How `send_to_session` delivers: `auto` = the direct path (inbox socket), helper session as fallback; `direct` = direct only (`socket`, the earlier name, still accepted); `helper` = helper session only (the pre-socket behavior). See [Sending messages to open windows](#sending-messages-to-open-windows). |
| `FLEETDECK_CLAUDE_BIN` | `claude` on `PATH`, else `~/.local/bin/claude` | Path of the Claude Code executable used for `run_task`, helper sessions and new windows (e.g. an npm install or a wrapper). `self_check` shows which one is used (`claude_binary_path`). |
| `FLEETDECK_SEND_MODEL` | `haiku` | Model for the short helper session that relays messages when the socket can't be used (and the `ListAgents` fallback). |
| `FLEETDECK_PROJECTS_DIR` | `~/.claude/projects` | Where Claude Code session transcripts are read from. |
| `FLEETDECK_REGISTRY_DIR` | `~/.claude/sessions` | Where Claude Code's running-window registry is read from. |
| `FLEETDECK_NOTIFY` | unset (off) | Completion-notification backends, comma-separated: `desktop`, `ntfy`, `telegram`, `webhook`. See [Completion notifications](#completion-notifications). |
| `FLEETDECK_NOTIFY_TIMEOUT` | `3600` | Seconds to watch one piece of work before giving up with a `still running` notice (10 s – 7 days). |
| `FLEETDECK_NOTIFY_MAX_WATCHES` | `20` | Maximum number of watches running at once (1–500). |
| `FLEETDECK_NOTIFY_INCLUDE_TEXT` | `1` | `0` = send only state, window name and duration — no instruction or answer text. |
| `FLEETDECK_RELAY_URL` | unset (off) | Address of your completion relay (`https://…`). See [Completion relay](#completion-relay). |
| `FLEETDECK_RELAY_KEY_FILE` | `~/.config/fleetdeck/relay-secrets.env` | File with the line `SIGNAL_KEY=…`; mode 0600, owned by you. |
| `FLEETDECK_RELAY_TIMEOUT` | `21600` | Seconds one piece of work is watched for the relay (60 s – 6 days). Separate from `FLEETDECK_NOTIFY_TIMEOUT`. |
| `FLEETDECK_NTFY_URL` | `https://ntfy.sh` | ntfy server. |
| `FLEETDECK_NTFY_TOPIC` | — | ntfy topic (required for `ntfy`). |
| `FLEETDECK_NTFY_TOKEN` | — | ntfy access token (optional). |
| `FLEETDECK_TELEGRAM_TOKEN` | — | Telegram bot token (required for `telegram`). |
| `FLEETDECK_TELEGRAM_CHAT_ID` | — | Chat to send to (required for `telegram`). |
| `FLEETDECK_WEBHOOK_URL` | — | Webhook URL (required for `webhook`). |
| `FLEETDECK_WEBHOOK_TOKEN` | — | Sent as `Authorization: Bearer <token>` (optional). |
| `FLEETDECK_NO_FALLBACK` | unset | If set, never use the `ListAgents` fallback when the registry format is broken (used by the tests). |

The `mcp` dependency is `>=1.30,<3`: both the 1.x line (1.30) and 2.x work (`uv.lock` pins the 2.x version used for
development; CI also runs the tests on `mcp==1.30.0`). The differences are handled in `fleetdeck/mcp_compat.py`; `self_check` → `server` shows which `mcp` the running server loaded. With
2.x, a client that connects with the 2026-07-28 protocol gets no elicitation forms (that protocol has no
server-initiated requests); fleetdeck then confirms through its other paths, as for a client that declares none.

## License

[MIT](LICENSE) — Copyright (c) 2026 ngenieer.

## Completion notifications

The server can push a short notice when work handed over through it finishes, so you don't have to keep the client open:

- `run_task` — when the task is done, failed or cancelled;
- `send_to_session` — when the receiving window finishes answering that message;
- `open_cli_window` — when the window finishes answering its first instruction.

Instructions you type yourself in a terminal are never watched. Each notice has the window name (for `run_task`: `run_task in <folder>`), the start of the instruction, the first line of the answer (or error) and how long it took. Notices are also sent when a window **stops for a permission prompt** (`needs your confirmation` — once each time it starts waiting), when the user **types a new instruction** before the answer finished, or interrupts it with Esc (`was interrupted`), when the user **refuses a permission prompt** and the turn ends there (`stopped (prompt refused)`; webhook `state: "prompt_refused"`), when the **window closes** first, and when the watch **times out** (`still running`).

The feature is off until `FLEETDECK_NOTIFY` names at least one backend. Several can be combined, e.g. `FLEETDECK_NOTIFY=desktop,ntfy`:

| Backend | Settings | What is sent |
|---|---|---|
| `desktop` | — (needs `notify-send` and a graphical session) | A desktop notification; critical urgency for failures, confirmations and closed windows. |
| `ntfy` | `FLEETDECK_NTFY_TOPIC` (required), `FLEETDECK_NTFY_URL` (default `https://ntfy.sh`), `FLEETDECK_NTFY_TOKEN` (optional, sent as `Authorization: Bearer`) | A JSON publish (`topic`, `title`, `message`, `priority`, `tags`) to the server root. |
| `telegram` | `FLEETDECK_TELEGRAM_TOKEN`, `FLEETDECK_TELEGRAM_CHAT_ID` | `sendMessage` from your bot to that chat. |
| `webhook` | `FLEETDECK_WEBHOOK_URL`, `FLEETDECK_WEBHOOK_TOKEN` (optional, `Authorization: Bearer`) | A JSON POST: `event`, `state`, `source`, `id`, `window`, `elapsed_s`, `title`, `message`, and (unless text is off) `instruction`, `answer_first_line`. |

A backend with missing settings is skipped (and logged as `notify_config`); one failing backend doesn't stop the others. Tokens, chat IDs, topics and URLs are never written to the log — only the backend name and an outcome such as `ok`, `http 200` or `error URLError`.

Per call, pass `notify=false` to `run_task`, `send_to_session` or `open_cli_window` to skip the notice. When notifications are configured, those tools' results gain a `notify` key (`watching; will notify via …`, `off (notify=false)` or `not watching: … watches already active`); nothing else in the results changes, and with the feature off the results are exactly as before.

**Privacy:** with text included, the instruction and the first line of the answer leave the machine through ntfy, Telegram or your webhook. On the public `ntfy.sh`, anyone who knows the topic name can read it — use a long random topic, an access token, or your own ntfy server, or set `FLEETDECK_NOTIFY_INCLUDE_TEXT=0` to send only the state, window name and duration.

**Limits:**

- Watches live in the server process only. If the server stops or restarts (e.g. the client is closed), running watches end silently and no notice is sent for them; nothing is persisted or resumed.
- Each watch gives up after `FLEETDECK_NOTIFY_TIMEOUT` seconds (default 3600) with a `still running` notice.
- At most `FLEETDECK_NOTIFY_MAX_WATCHES` watches run at once (default 20); beyond that, new work is not watched (the result's `notify` key says so).
- Completion is read from the window's transcript and window registry every 5 seconds, so notices can lag by a few seconds, and they depend on the same internal formats as the rest of the server.
- A notice is sent even if the answer already came back within the tool call.

## Completion relay

Lets a **claude.ai chat go on by itself** when work it started through fleetdeck finishes or stops for you, without you asking
"is it done?". It needs a small Cloudflare Worker in your own account, added to claude.ai as a custom connector:
[relay/README.md](relay/README.md) has the steps, from the accounts to a first test. Design and limits: [docs/completion-relay.md](docs/completion-relay.md).

**Not in 0.1.3.** The relay comes with the next release. To use it before that, run fleetdeck from source: in the client's
config, `"args": ["--from", "git+https://github.com/ngenieer/fleetdeck-mcp", "fleetdeck-mcp"]` with `uvx` as the `command`
([Get the server](#get-the-server)).

Off by default. To turn it on, set `FLEETDECK_RELAY_URL` in the `env` of the fleetdeck entry in your MCP client's config to
the relay's address (without the `/mcp` that the connector needs), and restart the client. The signal key is read from the key file made for the
deployment. `self_check` → `config.relay` shows whether it is on, why not, and how the last sending went, without the address
or the key.

What changes when it is on:

- Unfinished results of `send_to_session`, `open_cli_window` and `run_task` get a `relay` key: a `watch_id`, what to do next (call
  `wait_for_completion` on the connector and end the turn), and `read_with`, the call that reads the answer. An answer that is
  already there has none. `notify=false` skips the relay too.
- `get_reply(watch_id=…)` reads the answer to exactly that instruction, also when the window has had others since.
- The chat is woken when the work ends in any way, when the window closes, and when it has been waiting for your approval for
  30 seconds. You still approve in that window.
- Watches go on after the client is restarted, for up to `FLEETDECK_RELAY_TIMEOUT` (6 hours).

**The chat may notice late.** In one test it went on about 4 seconds after the end, in
another it was seen awake only after about 12 minutes, and a chat that has been quiet for
a while may look only when you write again. For long work, have the chat also schedule a check for itself if the client can
(for example "look again in 20 minutes"); fleetdeck tells the model to do so.

**What leaves the computer:** a random id, a state (`working`, `done`, `needs_user`, …), a number and durations. Never the
instruction, the answer, a path, or a window, session or machine name. The instruction is kept locally in
`<state>/relay/watches/` (mode 0600, deleted a week after the end) to find its answer.

If the relay is slow or down, sending and reading work as usual: everything it needs happens in the background.

## When the formats break

Session transcripts (jsonl) and the window registry (`~/.claude/sessions/<pid>.json`) are not public specifications and can change with a Claude Code update.
The server does not fix itself; it **notices, never fails silently, and uses a fallback where one exists.**

| What breaks | Detection | Behavior |
|---|---|---|
| Transcript entirely unfamiliar (no user/assistant records, or 80%+ unfamiliar content shapes) | `_transcript_check` → broken | `read_cli_session` refuses with an error; listings get a `format_warning` |
| Transcript partly unfamiliar (5%+ unreadable lines, 20%+ unfamiliar content or timestamps) | degraded | Results are returned with a `format_warning` |
| Window registry format (required `pid`, `sessionId`, `procStart`) | interactive claude is running but there are 0 usable registrations → broken | Open windows are looked up through the official `ListAgents` (helper session, 30 s cache) and paired with a transcript whose title matches uniquely. Unpaired windows are shown without a `session_id` and can only be messaged by name (no delivery check). |
| Message delivery | Body matched against the receiving window's transcript | `delivered=false` |
| Inbox message format / `peerProtocol` (direct socket delivery) | Socket write not confirmed in the transcript within 5 s; `peerProtocol` ≠ 1 | Resent through the helper session (`via: "socket→helper"`, `delivery_note`); `self_check.delivery` (details in `delivery.socket`) lists affected windows and a `format` verdict |

On startup the server runs `self_check` once and logs it (`startup_self_check`). `self_check.config` lists the main settings as the running server actually uses them, each with where it came from (its `FLEETDECK_*` variable, an old `CLAUDE_CLI_MCP_*` name, or the default); secrets (ntfy topic/URL/token, Telegram token and chat ID, webhook URL/token) appear only as `set` / `not set`. `self_check.server_code` shows whether the running server still matches the code on disk — every file of the `fleetdeck` package plus `fleetdeck_mcp.py` (`up_to_date`, plus the commit it was started from): after a `git pull` or merge, the MCP client has to restart the server before the new code runs. `KNOWN_GOOD_CLI_VERSION` is the Claude Code version the formats were last verified against.

## Tests

```sh
uv run pytest            # everything except live tests
uv run ruff check .      # lint (rules pinned in pyproject.toml)
```

These never touch the real `~/.claude`, open a window, or start Claude Code — each file points the server at its own temporary folders, and the socket, helper session, HTTP and terminal launch are stubbed:

| File | Covers |
|---|---|
| `tests/test_format_guard.py` | transcript/registry format detection |
| `tests/test_policy.py` | working-folder roots and `allowed_tools` policy |
| `tests/test_notify.py` | completion notifications (no network) |
| `tests/test_terminals.py` | terminal adapters, login-shell wrapper, custom templates, Remote Control flag (argv only) |
| `tests/test_socket_delivery.py` | inbox-socket delivery, fallback and duplicate prevention |

**Live tests** (`tests/test_live.py`, marker `live`) open a real window with the real `claude` (haiku) in your terminal, check the first answer, message that window through its inbox socket, then close it. They message only the window they opened. Opt in with:

```sh
FLEETDECK_LIVE_TESTS=1 uv run pytest -m live
```

CI (`.github/workflows/ci.yml`, Ubuntu) runs `ruff check` and `pytest -m "not live"`.

## Releasing

For maintainers. Releases are published to PyPI by `.github/workflows/release.yml` through
[Trusted Publishing](https://docs.pypi.org/trusted-publishers/) — no API token or secret is stored.

1. Bump `version` in `pyproject.toml` (and run `uv lock` so `uv.lock` matches), and move the `[Unreleased]` entries in
   `CHANGELOG.md` under a new `[X.Y.Z] - YYYY-MM-DD` heading, keeping an empty `[Unreleased]` on top. For the first release after
   0.1.3, also take out the "not in 0.1.3" notes in both READMEs, `relay/README.md` and their Korean versions.
2. Merge that into `main`.
3. Tag the merge commit on `main` and push the tag:

   ```sh
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

4. GitHub Actions checks that the tag matches the `pyproject.toml` version, runs ruff and the tests, builds with
   `uv build` and uploads to PyPI with `uv publish`. If the `pypi` environment requires approval, approve the
   waiting deployment in the run's page.
5. Once the upload has succeeded, the `github-release` job creates the GitHub Release `fleetdeck vX.Y.Z` for the tag:
   the version's `CHANGELOG.md` section as its body, plus a PyPI link line, no attached files
   (`scripts/release_notes.py`). If a release for the tag already exists, only its body is updated. If the job fails,
   create it by hand:

   ```sh
   python3 scripts/release_notes.py X.Y.Z > notes.md && gh release create vX.Y.Z --verify-tag --title "fleetdeck vX.Y.Z" --notes-file notes.md
   ```

PyPI trusted publisher settings (must match the workflow):

| Field | Value |
|---|---|
| Owner | `ngenieer` |
| Repository | `fleetdeck-mcp` |
| Workflow | `release.yml` |
| Environment | `pypi` |
