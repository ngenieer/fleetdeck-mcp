# Development notes

A log of observations, measurements and decisions behind the current design, moved out of the README.
Dates are month-day (all 2026). "Owner" is the maintainer of this repo.

## 12-10 — Tool-call logging and argument names

- A Claude Desktop call failed with no argument log, so every tool call (name, raw arguments, error) is now logged before argument validation.
- The session ID argument is named `cli_session_id` rather than `session_id` because Desktop handles an argument named `session_id` separately; the failing call above arrived without arguments.
- The client's name and capabilities are logged on the first tool call (`client` log event).

## 12-10 — Sending messages: helper session

- `send_to_session` runs a helper `claude -p` session restricted to the messaging tools.
- Measured: about 4 seconds and about $0.005 API-equivalent per message. Restricting it (`--strict-mcp-config`, `--tools`, `--disable-slash-commands`, `--no-session-persistence`) cut cost from $0.0108 to $0.0052, time from 7 s to 4 s, and model calls from 4 to 2.

## 12-10 — Confirming the receiving window

- Owner decision: a person must confirm the receiving window, to stop messages going to the wrong window when several are open.
- Observed: Claude Desktop does not declare MCP elicitation to this server (observed capabilities for `local-agent-mode-claude-cli`: roots and MCP Apps only). With "always allow", no tool-approval prompt appears either — a test message was sent without any confirmation. Hence the server shows its own desktop dialog, which the model cannot click.
- Desktop launches MCP servers without `DISPLAY`/`WAYLAND_DISPLAY`, so the server looks for `/run/user/<uid>/wayland-*`, `/tmp/.X11-unix/X0` and the session bus and fills them in.
- zenity 4.2.1 returns exit code 5 (timeout) even when "Don't send" is pressed, as long as `--timeout` is set. Declined vs. no response is therefore decided by elapsed time, not exit code (both are logged as `native_dialog`).
- The confirmation timeout (`CLAUDE_CLI_MCP_CONFIRM_TIMEOUT`, default 55 s) is kept below the client's tool-call timeout.
- `client-approval` mode (owner approved 12-10): instead of the desktop dialog, the tool description and server instructions tell the client model to show its own selection modal when the target is unclear ((1) no window contacted yet, (2) the user says "another session", (3) several windows match, (4) the user wants to choose) and otherwise send to the window it last contacted. Observed: Claude Desktop does show a chat selection modal from `list_cli_sessions` results. The server only checks that `target` and `target_label` match; whether the modal was shown depends on the client model following instructions.
- The same rule is also put in the server instructions (`instructions` in initialize): tool descriptions are read when the tool is picked, but server instructions are added to the client's base prompt from the start. The wording differs per mode.
- **This machine's Desktop configuration currently uses `client-approval`** (owner decision 12-10: rely on the Desktop modal only, instead of confirming twice).

## 12-10 — Window descriptions

- `target_label` is built only from clues a person can recognize: window name · app · folder · the last instruction typed in that window. Session IDs aren't visible in a window, so they're not shown in descriptions or the dialog (duplicates are numbered instead).
- Matching compares only the stable leading part (name, app, folder), so a changed last instruction doesn't cause a refusal. The idle/busy status was dropped from that stable part.

## 12-10 — Direct socket delivery rejected (superseded 12-11, see below)

Decided not to write to `cc-socks/<pid>.sock` directly. The receiver verifies the sending process (pid and start time) and each session publishes its own auth key (`~/.claude/sessions/<pid>.<hash>.key`, mode 0600), so sending directly would require impersonating a Claude Code session. The format is also private, and the logic inside the executable can't easily be read.

## 12-10 — Replies

- The helper session exits after delivering, so a `SendMessage` reply from the receiving window goes nowhere. Hence the appended note ("reply in this window") and reading the reply from the receiving window's transcript.
- End of turn is marked by `system`/`turn_duration` (observed on Claude Code 2.1.341).

## 12-10 — Recent input and busy state in descriptions

- `list_cli_sessions`' `last_prompt` and the window description now use the same function and scan range (last 4 MB of the transcript). Previously they used 256 KB vs. 4 MB, and `last_prompt` was null for a window with large tool output (observed on a "P0" window).
- Messages received from other sessions are reported separately as `last_received` (text, time, sender name, without the delivery note). The description shows whichever is more recent, typed or received.
- Busy windows get "· working" in the description and a `busy_note` when messaged.

## 12-11 — Waiting for confirmation

- Observed: when the receiving window shows a permission prompt, its registry entry changes to `status: "waiting"`, `waitingFor: "permission prompt"` (normally `idle`, `busy` while working). The transcript doesn't record anything — not even the tool request — until approval, so the transcript alone can't distinguish this from "working".
- Hence `reply_status: "waiting_for_user"`, the "· awaiting confirmation" suffix, and the corresponding `busy_note`.

## 12-11 — Opening windows

- `open_cli_window` also waits for the answer to the first instruction (`wait_reply_seconds`, default 40, max 50). The first instruction goes in as a command-line argument and is recorded as typed input, so the reply is anchored on that input rather than a peer message.
- Launching `claude` directly from the terminal made the SessionStart hook fail with `node: not found`. Windows are now launched via `bash -lic 'exec "$@"' … claude …` so PATH matches an interactive shell (e.g. fnm's node).
- `placement="tab"` (observed 12-10): the new tab attaches to the active Ptyxis window; which window can't be chosen.

## 12-11 — Direct inbox-socket delivery adopted

Re-examined against the official cross-session messaging page (code.claude.com/docs/en/cross-session-messaging) and tested on disposable sessions only (hidden pty sessions, never the user's windows). This supersedes the 12-10 decision: on Linux no impersonation and no token are needed.

- Socket path: each registry entry `~/.claude/sessions/<pid>.json` has `messagingSocketPath` (plus `peerProtocol: 1`, `peerFeatures`). It is `/run/user/<uid>/cc-socks/<pid>.sock` here, but sessions started without `XDG_RUNTIME_DIR` (e.g. from Desktop) used `/tmp/cc-socks/<pid>.sock`, so the path must be read, not built.
- Wire format (undocumented; observed once by tracing a helper `claude -p` that sent with `SendMessage`, 2.1.345): optional `{"type":"auth","token":…}` line, then `{"msgV":1,"msg_id":<uuid>,"type":"user","priority":"next","from":"uds:…","message":{"role":"user","content":"<cross-session-message from=… from-name=… from-mode=\"prompting\">\n<body>\n</cross-session-message>"}}`. No acknowledgement on the socket; malformed lines are dropped silently.
- The receiver reads `from-name`/`from-mode` from the content as given (so any same-user process can claim any name — the server uses the fixed name `claude-cli-mcp`), and records the writer's real pid/start time from the socket (`verifiedPeerPid`, `verifiedPeerProcStart`). Without `from`, the reply address shows as `unknown`.
- A receiver in default mode with default settings delivered immediately (no approval). Holding by bypassing receivers is from the docs only — not tested (no bypass-mode session was started on purpose).
- Measured (2.1.345, haiku receiver): socket write < 1 ms, confirmed in the transcript ≈ 0.25 s (idle and busy receivers alike); helper fallback ≈ 5.6 s on top of the 5 s confirmation wait (≈ 10.7 s total). The helper alone: ≈ 3.9 s, $0.0011.
- Busy receivers: an `enqueue` queue-operation record with the content is written on arrival. The message is then **injected into the running turn** as an `attachment` of type `queued_command` carrying the same `origin` — no peer `user` record is written, and the answer may share a text block with the earlier work. Before 12-11 the reply reader only looked at peer `user` records, so such replies were missed for helper-sent messages too; `_peer_origin` now recognizes both shapes.
- A brand-new window has no transcript file until its first message; delivery confirmation now waits for it to appear.

## 12-11 — Receivers that refuse or hold messages (tested on disposable sessions)

- `crossSessionInbound: "refuse"` (passed to a test session with `--settings`): the socket message is dropped silently; the helper's `SendMessage` is dropped too, yet the helper's tool result says it was sent. Nothing in the receiver's transcript or registry shows it. The server reports `delivered: false` with an `undelivered_note` (≈ 9.6 s: 5 s confirmation wait + helper).
- `bypassPermissions` receiver: not tested. Starting such a session shows the "Bypass Permissions mode" acceptance dialog, and accepting it would be remembered in the user's Claude Code config — left for the owner to decide. The hold behavior is still from the docs only.
- A new window registers before it writes its transcript; waiting for the first answer must wait for the file (fixed in `_wait_reply`).

## 12-11 — Renamed to fleetdeck

A name starting with `claude-` could be mistaken for an official Anthropic tool or the Claude app's Code tab / Remote Control. Checked before choosing: `switchboard-mcp`, `mcp-switchboard` and `switchboard` are taken on PyPI and a near-identical GitHub project exists; `fleetdeck-mcp` was free on PyPI with no related project. Package and command `fleetdeck-mcp`, module `fleetdeck_mcp.py` (a top-level module named `server` would clash with other packages once installed), MCP server name and message sender `fleetdeck`, environment variables `FLEETDECK_*`. Kept for now: a `server.py` shim, `CLAUDE_CLI_MCP_*` names, the old state folder. The notes above keep the old names as they were written.

## 12-11 — How an interactive session ends (for close_cli_window)

Disposable sessions (2.1.345, idle after one answer): SIGTERM, SIGHUP and SIGINT×2 each ended the process in about 1.1–1.3 s; Claude Code removed its registry entry itself and appended shutdown records (`cost-state`) to the transcript; the `script` pty wrapper exited too. `claude --resume <id> -p …` afterwards remembered the earlier reply. close_cli_window uses SIGTERM (a double Ctrl+C depends on timing), waits 10 s, and escalates to SIGKILL only with force; the pid is re-checked against `procStart` before each signal. Real close through open_cli_window → close_cli_window: 903 ms.

## Translation note

The repo was translated from Korean to English. The delivery note appended to messages changed language; the old Korean note is kept in `server.py` as `_LEGACY_REPLY_NOTES` only so it is still stripped from `last_received` for messages already in existing transcripts.
