# Roadmap

What is planned for fleetdeck, what still needs an owner's decision, and what has been put off. Items are grouped by
priority, highest first. Each item says what it is, its status, and where the background is. For the steps of the
agent-adapter work, see [docs/adapters.md §7 Migration plan](docs/adapters.md#7-migration-plan).

Status:

- **todo** — agreed, not started.
- **decision needed** — waiting for the owner to choose.
- **deferred** — consciously put off; revisit later.
- **done** — finished (see the last sections).

## 1. Small cleanup

Nothing open (the last three items were done 12-15, see [§10](#10-done-12-11--12-15)).

## 2. Adapter

| Item | Status | Background |
|---|---|---|
| Step 4, session → agent routing, without the result changes (12-16, branch `feat/adapter-phase4`, merged to main 12-16, 7db0afd). Every tool except the launch side goes through the adapter (`registry.for_session` / `registry.get`); the Claude adapter returns the common shapes with its own result in `extra`, which the tools spread into their results, so results are unchanged (snapshot byte-identical). New adapter methods and what is left: [docs/adapters.md §7 step 4](docs/adapters.md#7-migration-plan) | done (12-16, branch `feat/adapter-phase4`) | owner decisions 12-16 (selection card) |
| Results carry an `agent` key; `run_task` / `open_cli_window` get an optional `agent=` argument (default `claude`). Changes every session result and two tool schemas (snapshot), so it waits for a second adapter (owner, 12-16) | todo — with the second adapter | [docs/adapters.md §7 step 4](docs/adapters.md#7-migration-plan) |
| Move `launch` behind the adapter interface (12-16, branch `feat/adapter-launch`, merged to main 12-16, 4c65825). `ClaudeAdapter.launch` builds the claude command (session id, name, permission mode, model, Remote Control, settings profile, window MCP config, first-prompt envelope) and opens it through a `TerminalPort` (`terminals.Port`: terminal choice, shell, session env, D-Bus activation, tab/window, scope, tmux); `suggest_window_setup`, the settings report and the steps after the window opens go through the adapter too, and `tools.py` no longer imports the Claude module. Results, the started command and the log unchanged (snapshot byte-identical, `tests/snapshots/launch.json`) | done (12-16, branch `feat/adapter-launch`) | [docs/adapters.md §7 step 4](docs/adapters.md#7-migration-plan), owner decisions 12-16 (selection card) |
| Step 3, abstract permission levels: `run` still takes Claude's mode string; `PermissionLevel.read_only` has no Claude mode. Later (owner, 12-16) | todo | [docs/adapters.md §7 step 3](docs/adapters.md#7-migration-plan) |
| Tests: a test file that imports a server module inside a test function gets another file's fresh copy, so its patches miss (12-16: that let `send_to_session` show the real desktop dialog on full runs). `tests/conftest.py` now refuses real screen programs (zenity, notify-send, terminals, gdbus, tmux) in every non-live test | done (12-16, branch `feat/adapter-phase4`) | observed 12-16 |

The later steps (abstract permission levels, session → agent routing, conformance suite, entry points) are listed in
[docs/adapters.md §7](docs/adapters.md#7-migration-plan).

## 3. Other agents

| Item | Status | Background |
|---|---|---|
| Codex CLI adapter — if built, read and run only at first (`run`/`resume`/`read` + format guard); delivery and launch later, as separate decisions | decision needed | [docs/adapters.md §0 (D1, D4)](docs/adapters.md#0-decisions-owner-2026-12-11), [§5.1](docs/adapters.md#51-codex-cli-01410) |
| Gemini CLI adapter | deferred | [docs/adapters.md §0 (D3)](docs/adapters.md#0-decisions-owner-2026-12-11), [§5.2](docs/adapters.md#52-gemini-cli-0412) |

## 4. Unverified behavior

| Item | Status | Background |
|---|---|---|
| Socket delivery to a receiver in `bypassPermissions` mode: measure whether it holds the message (currently from the docs only). Needs the owner to decide whether a disposable session may accept the bypass dialog for this | decision needed | [NOTES.md, 12-11 receivers that refuse or hold messages](NOTES.md#12-11--receivers-that-refuse-or-hold-messages-tested-on-disposable-sessions) |
| Ptyxis tab number with tabs the user opened by hand (bash) next to fleetdeck's: check on a real desktop that the counts agree and the number is right, or that it is left out. On 12-12 the old count (agent children only) said 1 while 3 bash tabs were reported open; why the agent didn't show them wasn't found | todo | [README: Finding a tab](README.md#opening-new-windows) |
| Open windows for real with Konsole, kitty, WezTerm, Alacritty, foot and xterm (argv is unit-tested; only Ptyxis has been used for real) | todo | [README: Opening new windows](README.md#opening-new-windows) |
| tmux on a machine with no display (SSH/headless): open, message, close | todo | [README: Opening new windows](README.md#opening-new-windows) |

## 5. Hardening

The first two items were moved to the top of this table on 12-20, after the repository went public.

| Item | Status | Background |
|---|---|---|
| Option to limit which sessions can be read (`read_cli_session`, `list_cli_sessions`, …) to sessions whose folder is inside the allowed roots. Built: `FLEETDECK_SESSION_SCOPE=all` (default, unchanged) / `allowed_roots`; out-of-scope sessions are left out of `list_cli_sessions` and `deck_status` and refused by id in `read_cli_session`, `cli_session_tools` and `get_reply`; `send_to_session` (picker and `target`) and `run_task(resume_session_id)` follow the same rule; `close_cli_window`/`grant_action` unchanged. Unknown value → `allowed_roots`. `self_check` → `config.session_scope`. Not tried in a real window | done (12-20, branch `feat/read-scope-log-redact`) | [README: Security policy](README.md#security-policy); raised after the repo went public, 12-20 |
| Option to turn off or redact prompts in the server log (tool calls are logged with their raw arguments). Built: `FLEETDECK_LOG_ARGS=full` (default at the time) / `redact` (`prompt`, `message` and text arguments of 120+ characters → length + 12-hex sha256) / `off` (argument names only). Unknown value → `redact`. `self_check` → `config.log_args`. Changing the default to `redact` proposed, not done (owner decision); default changed to redact, 12-20 (branch `feat/log-args-default-redact`; `FLEETDECK_LOG_ARGS=full` restores the old behaviour) | done (12-20, branch `feat/read-scope-log-redact`) | `_LoggedFastMCP` in [fleetdeck/tools.py](fleetdeck/tools.py); raised after the repo went public, 12-20 |
| Confirmation dialogs without zenity: `kdialog` (KDE) or `yad` as alternatives. Built: `fleetdeck/dialogs.py` — `FLEETDECK_DESKTOP_DIALOG=auto` (default: zenity → kdialog → yad, first installed) or one program by name (used alone, no fallback; unknown value → `auto` with a `config.desktop_dialog` note); exit codes and timeouts evened out (kdialog has no timeout, ended at the deadline; yad 70/252); used by the window-choice, close-confirmation and approval dialogs; `self_check` → `approval.desktop.program`. Tested with fakes only (kdialog and yad not installed here); not tried on a real desktop | done (12-21, branch `feat/hardening-2`) | [README: Choosing the receiving window](README.md#choosing-the-receiving-window), [docs/oob-approval.md §7a](docs/oob-approval.md#7a-the-desktop-dialog-channel) |
| `deck_status`: for windows in `waiting_for_user` / `waiting_for_approval`, also return a hint to approve in that window directly, with where to find it (tab, or Remote Control name). The server still never sends an approval itself. Built for `waiting_for_approval` and `waiting_for_user` (the latter added 12-21 on request): `approve_in_window` {note, host, window_name, cwd, remote_control, find_tab for Ptyxis / GNOME Terminal / tmux}; the note says to approve or deny in that window, or in the Claude app's Code tab when Remote Control is on. For `waiting_for_user` the note says to answer the question in the window. No exact tab number (fleetdeck doesn't keep one per window; tabs move). Real-window test passed 12-21 (two throwaway Ptyxis windows, haiku, manual mode: a Bash permission prompt → `waiting_for_approval` with the hint, an AskUserQuestion → `waiting_for_user` with the answer hint; nothing approved, both closed by SIGTERM). With Remote Control on (two more windows, same prompts, 12-21): `remote_control: true` and the Code tab / claude.ai/code wording with the window's name, for both states | done (12-21, branch `feat/hardening-1`) | [README: When the receiving window refuses](README.md#when-the-receiving-window-refuses), [docs/adapters.md §6 rule 7](docs/adapters.md#6-tmux-input-for-agents-without-a-delivery-channel) |
| Delegated instructions and one-time grants — first version built and window-tested (12-14). **Out-of-band approval built and tested for real (12-15)**: `grant_action` and `close_cli_window(force=true)` ask the desktop dialog (unless the screen is locked) and the owner's phone (dedicated Telegram approval bot) at once; the first answer counts; with neither, grants are off and force is refused. Dialog deny/approve, phone approve, desktop deny, locked screen and force close all passed ([docs/oob-approval.md §15](docs/oob-approval.md#15-tests)) | done (12-15) | [docs/oob-approval.md](docs/oob-approval.md), [docs/grant-action.md](docs/grant-action.md) |
| Approval channels after Telegram and the desktop dialog: next **Slack (Socket Mode)** and **Discord (gateway)** (buttons, no inbound port); later, for higher assurance, a **passkey (WebAuthn) page** on a private network (Tailscale). On hold: Matrix, ntfy, Pushover, OTP codes, KakaoTalk, email, Signal (reasons in the doc). The channel structure is ready (adding one = a channel file + one registry line, §7b) | todo | [docs/oob-approval.md §16a](docs/oob-approval.md#16a-channel-roadmap-owner-2026-12-15) |
| `close_cli_window` right after a reply ends: on 12-15 a window with `reply_status: done` was refused once as "completion watch running" and closed on a retry a few seconds later. Cause: the watch reads the transcript only every 5 s and stays registered while it sends its notice, and the close check looked only at whether a watch was registered. Fixed: each window watch registers a check of its own reply, and the close check asks it (`state._window_watch_pending`); a busy/waiting window, a reply not yet done, or a watch that hasn't looked yet is still refused. Checked in a real window after the Desktop restart (12-16): a throwaway window closed on the first try right after its reply, no refusal; the control (a window still working is refused) not run yet | done (12-15, branch `fix/close-after-reply`) | 12-15 strict-MCP check ([docs/delegation-and-permissions.md](docs/delegation-and-permissions.md#checking-it-for-real-not-run-by-the-tests-they-open-no-window)) |
| `cancel_task` and pid reuse: after a server restart the task's pid was trusted if the process's command line contained "claude", so a reused pid could be signalled. Now the process start time (`/proc/<pid>/stat`) is recorded at launch (`proc_start` in the task's meta.json); `get_task` doesn't report a different process as running, and `cancel_task` signals only the same process. Task records made before this have no start time and keep the older check | done (12-16, branch `fix/cancel-pid-reuse`) | found while reaping finished tasks (12-15) |
| Inbox-socket resilience check (12-15): only `send_to_session` (and `self_check`) reach the socket — checked by a call-graph test and a broken-socket test; a broken socket falls back to the helper. `self_check.socket_delivery` now also reads listening state (`/proc/net/unix`), a `format` verdict from recent sends (`suspect` pattern) and `affects` | done (12-15) | [docs/adapters.md §3.2](docs/adapters.md#32-delivery-and-the-inbox-socket-can-an-official-path-be-swapped-in-review-2026-12-15) |
| Delivery behind a transport-neutral seam (`fleetdeck/agents/delivery.py`): `stage` instead of `via == "socket"`, self_check section `delivery` (old name kept as a pointer), `delivery_problem`/`delivery_note`, `FLEETDECK_DELIVERY=direct` (`socket` still accepted) — the 7 leaks closed | done (12-15, merged) | [docs/adapters.md §3.2](docs/adapters.md#32-delivery-and-the-inbox-socket-can-an-official-path-be-swapped-in-review-2026-12-15) |
| Remove the `self_check.socket_delivery` pointer after a release. Removed after 0.1.0–0.1.2 (tests, snapshot, docs/adapters.md) | done (12-21, branch `feat/hardening-1`) | same |
| `get_reply` returns only the answer to the last message fleetdeck sent: after the user typed in the window directly (12-16, "진행 상황 알려 줘"), the newer answer wasn't shown and the older one came back as `done`. Built: the default is unchanged; when newer instructions (typed by the user, or messages from fleetdeck or another session; task notices don't count) follow the answered message's turn, the result has `newer_turns` {count, latest_from, latest_at, latest_instruction, latest_reply (≤ 300 characters), latest_reply_at, latest_done} and `reply_note` says the status is for the older message. Not tried in a real window | done (12-16, branch `fix/get-reply-newer`) | observed 12-16 |
| A window that ended its turn waiting on background work (a Bash command run in the background) showed as `done` in `get_reply` and `unknown` in `deck_status`, and no completion notice came (observed 12-16). Checked in this repo's 12-16 window: the start is `toolUseResult.backgroundTaskId`, the end a completion notice (`<task-id>`, as a user record with `origin.kind: "task-notification"` or, mid-turn, a `queued_command` attachment with `commandMode: "task-notification"`) or a `TaskStop` call; measured with one 20 s background command: the registry's `status` is `shell` while the turn has ended and the work runs, `busy` once the window answers. Built: `get_reply`/`send_to_session` `reply_status: "waiting_for_background"` (+ `background_tasks`, note), the reply runs on past the wait; `deck_status` state `waiting_for_background`; the completion watch stays up to 60 minutes and notifies the answer that follows; `close_cli_window` refuses `shell` without force. If those records change shape, the feature is off and `self_check`'s transcript check says degraded. Real-window test passed 12-16 (status shown, the answer after the work collected, desktop notice) | done (12-16, branch `feat/background-wait-state`; 12-16 실제 창 시험 통과(상태 표시·완료 뒤 답·데스크톱 알림)) | observed 12-16 |
| Tell which conversation a `send_to_session` message came from. Checked first (12-16): Claude Desktop runs one fleetdeck process per server entry and one MCP connection for all its conversations (one `initialize` per server start in the log, every later call on it), so client info alone can't tell conversations apart. Built: optional `sender` argument (one line, ≤ 40 characters, control characters and delimiters removed) plus the client name from `initialize`, written as a line of the fleetdeck note at the end of the message, so the window's transcript shows it; `read_cli_session` (peer items), `get_reply` and `deck_status` (`instruction_sender`) read it back. A different sender on the same window within 10 minutes → `sender_warning`, never a refusal. Documented as a label, not a security boundary. Not tried in a real window | done (12-16, branch `feat/sender-label`) | [README: Which conversation sent a message](README.md#which-conversation-sent-a-message) |
| Mark `open_cli_window`'s first instruction as coming from fleetdeck. Claude Code records it as typed by the user, so on 12-16 a window treated a "don't push" in it as the user's own word and wouldn't accept a later relayed approval. Built: optional `sender` (same rules as `send_to_session`); the first instruction always ends with the sender line (client name included, `-` when unknown) and a note that it came through fleetdeck and wasn't typed in the window; `read_cli_session` (user item `from`/`via`/`sender`), `get_reply` (`sender`) and `deck_status` (`instruction_from: "fleetdeck"`, `instruction_sender`, also on startup rows) read it back; windows opened earlier count as fleetdeck when the text equals the saved first instruction. README: grant advice to write in the first instruction that a ban lifts when the approval is relayed. Not tried in a real window | done (12-16, branch `feat/first-prompt-sender`) | [README: Which conversation sent a message](README.md#which-conversation-sent-a-message) |
| Flaky tests (found 12-16 after merging `feat/first-prompt-sender`: CI on main had been failing since before it, and a local full run failed once). Four, each fixed at the cause: (1) `test_approvals::test_poll_failure_until_expiry_is_a_channel_error` (CI, most runs) — the Telegram channel decided "failing" by comparing the last good poll's and the last error's timestamps; with a frozen clock a background poll and the later error share one timestamp, so it read as recovered. Now the latest poll outcome is kept as an event (`_failing`), not compared by time; (2) `test_close_window::test_force_with_phone_approval_closes` (CI, once) — the fake phone pressed Approve on a fixed 0.1 s timer, which under load came before the server stored the message id, so the press was ignored; the fake now presses once the id is stored; (3) `test_task_reap::test_finished_task_is_reaped_without_polling` (local, 1/15 full runs, 23/150 alone) — `/proc` goes when the reaper's waitpid returns, a moment before `returncode` is set; the test now joins the reaper thread; (4) `test_notify::test_close_is_not_refused_once_the_watched_reply_is_done` (local, 1/15 full runs; not reproduced alone) — the test took the watch's registration for its first poll; it now waits for the watch thread's first transcript read; plus `test_first_prompt_sender`'s log check (CI, every run: stderr lines are cut at 600 characters, long CI paths pushed `<prompt>` past the cut) now reads the log record. New tests reproduce (1), (2) and the log cut | done (12-16, branch `fix/flaky-test`) | CI runs on fc7fc16, fb96631, ac0b616 |
| Grant action **merge to `main`** (`grant_action(action="git_merge", source, into)`, source commit pinned; without a grant only merges into protected branches — `FLEETDECK_PROTECTED_BRANCHES`, default `main,master` — are asked) — built, checked headless and in a window (12-15: pin mismatch asked, re-approved merge allowed on the first try) | done (12-15) | [docs/grant-action.md §12.8](docs/grant-action.md#128-window-test-procedure--done-2026-12-15-result-below) |
| Bundle "merge, then push the same branch" in one approval (`git_merge_push`) — owner decided 12-15: **not built**, merge and push stay two approvals | done (12-15, decided) | [docs/grant-action.md §12.5](docs/grant-action.md#125-bundling-merge-then-push-the-same-branch--not-built-owner-decision-12-15) |
| Document what `run_task(resume_session_id=…)` can reach: any session on the machine, not only ones inside the allowed roots. Documented in README (How it behaves) and the tool doc; `FLEETDECK_SESSION_SCOPE=allowed_roots` now limits it | done (12-20, branch `feat/read-scope-log-redact`) | [README: How it behaves](README.md#how-it-behaves) |
| `FLEETDECK_CONFIRM=client-approval` has the same limit as grants: a client in auto mode skips the confirmation of the window choice and of `close_cli_window` unnoticed (12-14). Documented (12-15). `close_cli_window(force=true)` now needs an out-of-band answer (desktop dialog or phone) — refused otherwise (D1, D10). A normal close and the window choice keep client-approval as a convenience setting | done (12-15) | [docs/delegation-and-permissions.md](docs/delegation-and-permissions.md#client-side-confirmation-can-be-skipped) |

### Registered in Claude Code (`claude mcp add`)

Raised 12-21 (read-only check of the Claude Code registration path). Claude Code starts one fleetdeck server per
session that has it registered, as a child of that session.

| Item | Status | Background |
|---|---|---|
| Servers per session: shared through the state folder (`FLEETDECK_STATE`, the same for every server by default) — grants (`grants/<session_id>/`), task records, approval requests (flock on `approvals/.lock`), the audit record, the opened-windows record; **not** shared — completion watches (`state._watches`, `_watch_checks`, in each server's memory), so a window opened by one server is watched only by that server, and `close_cli_window` from another server doesn't see that watch. README now says this and recommends registering in Claude Desktop | README done (12-21, branch `cc-install-hardening`); the watch sharing itself: todo | [README: Register with Claude Code](README.md#register-with-claude-code), `fleetdeck/state.py` |
| `grant_action` inside a Claude Code session: refused (`refused_self_target` when the target is the calling session, `refused_in_claude_code` otherwise), because the sign is best effort and the calling session isn't always known. Detection: `CLAUDECODE` / `CLAUDE_CODE_SESSION_ID` / `CLAUDE_CODE_ENTRYPOINT` in the environment, or an ancestor process with a Claude Code registry entry or a Claude Code executable (`fleetdeck/host.py`). `self_check` → `config.claude_code_host`. Whether Claude Code passes those variables to MCP servers was not observed; the ancestor walk doesn't need them | done (12-21, branch `cc-install-hardening`) | `fleetdeck/host.py`, `tools._grant_host_refusal` |
| A settings profile whose `mcp_servers` runs fleetdeck itself (program, script, package with a version or extra, `fleetdeck.tools` module, git URL of the repository, or a server named `fleetdeck…`) is refused; `self_check` → `settings_profiles.refused` gives the reason | done (12-21, branch `cc-install-hardening`) | `policy._fleetdeck_server_problem` |
| `--strict-mcp-config` with fleetdeck registered at Claude Code **user scope** (`claude mcp add --scope user`): check in a real window that `/mcp` lists no fleetdeck. Per `claude --help` it ignores every other MCP configuration, user scope included, but only `.mcp.json` was observed (12-15) | todo — owner, unverified | [docs/delegation-and-permissions.md](docs/delegation-and-permissions.md#mcp-servers-in-fleetdeck-windows-12-15) |

## 6. Release

| Item | Status | Background |
|---|---|---|
| Make the repository public | done (12-18, owner decision; public since 12-18) | owner decision 12-18: the commit history is not rewritten; only commits from now on use the GitHub noreply address |
| Publish to PyPI as `fleetdeck-mcp` | done (0.1.0 and 0.1.1 on 12-20; from 0.1.1 on through `release.yml` on a `vX.Y.Z` tag) | [README: Releasing](README.md#releasing), [NOTES.md, renamed to fleetdeck](NOTES.md#12-11--renamed-to-fleetdeck) |
| Relax the `mcp==1.30.0` pin to a range | done (12-20, v0.1.0: `mcp>=1.30,<2`; 2.x is the next item) | [README: Environment variables](README.md#environment-variables) (the pin is noted at the end of that section) |
| Support mcp 2.x (FastMCP subclass in tools.py likely affected) | todo | 1.30.0 is the last 1.x release; fleetdeck requires `mcp<2` |
| `release.yml` also creates the GitHub Release for the tag, with the tag's CHANGELOG section as its body. Built: job `github-release` (`needs: publish`, `contents: write` only, the run's own token) runs `scripts/release_notes.py` and creates the release, or updates the body of an existing one; same shape as the v0.1.1 / v0.1.2 releases made by hand on 12-21. First real run with the next tag | done (12-21, branch `feat/release-github-release`) | [README: Releasing](README.md#releasing) |

## 7. Optional

| Item | Status | Background |
|---|---|---|
| macOS support (`/proc` is used for open-window detection, task liveness and host detection) | deferred | [README: Requirements](README.md#requirements) |
| HTTP transport (authentication required) | deferred | non-goal of [docs/adapters.md](docs/adapters.md); the use case and its risk are in [§8](#8-relation-to-claudes-new-projects-beta) |
| tmux input as a delivery fallback for agents without a message channel — only for windows fleetdeck launched, off by default | deferred | [docs/adapters.md §0 (D2)](docs/adapters.md#0-decisions-owner-2026-12-11), [§6](docs/adapters.md#6-tmux-input-for-agents-without-a-delivery-channel) |
| Rename the state folder `~/.local/state/claude-cli-mcp` to `~/.local/state/fleetdeck`, moving existing task results and opened-window records | deferred | [README: Environment variables](README.md#environment-variables) (`FLEETDECK_STATE`) |

## 8. Relation to Claude's new Projects (beta)

Checked 12-12. Where each kind of Claude conversation runs, and whether it can reach fleetdeck:

- **Classic project chat** — runs in the cloud, but calls fleetdeck directly through the Claude Desktop app's
  connection to the local MCP server.
- **New-project Remote Control thread** (runs on the local machine) — a local Claude Code session, so fleetdeck works
  there (confirmed by the owner).
- **New-project cloud thread** — runs on a cloud VM (hostname `vm`). Adding a local folder in the thread settings does
  not change that; it still runs in the cloud. It can't call fleetdeck, and since it leaves no session record and no
  inbox socket on the local machine, it doesn't appear in `list_cli_sessions`/`deck_status` and can't be a
  `send_to_session` target (tested).

| Item | Status | Background |
|---|---|---|
| Reach a cloud thread through a local Remote Control thread used as a relay: the cloud thread hands the work over, the Remote Control thread calls fleetdeck | todo | works today with no extra exposure; nothing to build, only to document as the recommended path |
| Run fleetdeck as an HTTP MCP server, expose it through a tunnel and register it as a claude.ai custom connector, so cloud threads call it without the Desktop app. **High risk:** it effectively opens a public command-execution entry point to this machine, so it needs strong authentication and a narrower tool set. It also needs an always-on process and tunnel, and opening new windows still needs a graphical session | decision needed | depends on "HTTP transport" in [§7](#7-optional); today the server is stdio only (`mcp.run()` in `main`, [fleetdeck/tools.py](fleetdeck/tools.py)) |
| Test again if new Projects gets an option to run a thread locally | todo | the cloud-thread findings above |

## 9. Orchestration and review

| Item | Status | Background |
|---|---|---|
| Task units: one record per task tying together the window and branch working on it, its state (`working` / `blocked` / `waiting_for_approval` / `done`) and a short summary of the result, so `deck_status` can be read as a task board; dependencies (when A is done, its result is handed to B); fan-out/fan-in — split work across several windows and collect the results | decision needed | proposed 12-20 (owner chat) |
| Review loop: a window other than the one that wrote the change reviews it; a task counts as `done` only after the server has checked that tests/build pass, not just because the window says it is finished; reports are marked `verified` or `claimed only` | decision needed | proposed 12-20 (owner chat) |
| Per-window budget: limits on tokens, time and number of turns per window; when one is exceeded the window is stopped and the owner notified | todo | proposed 12-20 (owner chat) |
| Approval audit record: a history of `grant_action` and `close_cli_window(force=true)` approvals (what, when, through which channel, outcome), with no secret values. Built: append-only `<state>/audit/approvals.jsonl` (0600) — `requested` / `decided` (approved, denied, timeout, expired, approved_not_done; channel phone / desktop / client-approval / elicitation) plus the hook's `grant_used` / `grant_denied` and `grant_unused`; whitelisted fields (time, request id, window session_id / name / cwd, action, target names, sender label + client); rotated to `.1` past 256 KB; `grant_action` / `close_cli_window` take an optional `sender`. Shown in `self_check` → `approval.audit` (last 5), not `deck_status`. Not tried in a real window | done (12-21, branch `feat/hardening-2`) | proposed 12-20 (owner chat); [docs/oob-approval.md §11a](docs/oob-approval.md#11a-audit-record-built-12-21) |

## 10. Done (12-11 – 12-15)

- (12-15) fleetdeck windows start with `--strict-mcp-config` (no MCP servers unless the settings profile lists them in `mcp_servers`); a window that hasn't registered is reported as `waiting_for_startup_prompt` (`open_cli_window`, `get_reply`, `deck_status`, one notice). Checked for real: neither the MCP question nor the "pre-approves MCP servers" trust question appeared ([docs/delegation-and-permissions.md](docs/delegation-and-permissions.md#mcp-servers-in-fleetdeck-windows-12-15))
- (12-15) Approval bot webhook check: the phone channel isn't used while the bot has a webhook (`getWebhookInfo` at start and every 5 minutes, getUpdates 409 counts the same), shown in `self_check` without the URL; the webhook is never removed ([docs/oob-approval.md §10](docs/oob-approval.md#10-polling))
- Approval channels behind one contract (`fleetdeck/approval_channels/`: `ApprovalChannel`, `REGISTRY`); Telegram and the desktop dialog as channel objects, contract tests over every channel ([docs/oob-approval.md §7b](docs/oob-approval.md#7b-channel-interface-and-adding-a-channel))
- English translation of the code, docs and tool descriptions
- Install entry point (`fleetdeck-mcp`), MIT license
- Security policy: allowed roots, refused broad `allowed_tools` rules, no bypass mode
- Completion notifications (desktop, ntfy, Telegram, webhook)
- Direct inbox-socket delivery, with the helper session as fallback
- Terminal adapters (Ptyxis, GNOME Terminal, Konsole, kitty, WezTerm, Alacritty, foot, xterm, tmux, custom template)
- Remote Control option for `open_cli_window`
- pytest suite and GitHub Actions CI
- Renamed from `claude-cli-mcp` to fleetdeck
- `deck_status` and `close_cli_window`
- `self_check`: effective settings with their source (`config`); only Claude Code's own executable counted, unregistered processes listed
- Adapter step 1: package split with no behavior change (snapshot test of every tool: 14 then, 15 now with `grant_action`)
- Snapshot-test process and temp-folder leaks fixed, with a leak check
- (12-12) Terminal launch: session environment, own scope, Ptyxis D-Bus activation, tab hint
- (12-12) Tab hint: number only when the agent's children and Ptyxis's pseudo-terminals agree; Alt+number / Ctrl+Shift+O instead of Ctrl+PageUp/PageDown; the launcher process is reaped (no zombie)
- (12-15) A turn ended by a refused permission prompt or Esc (Claude Code writes "[Request interrupted by user…]", no `turn_duration`) now ends fleetdeck's completion watch (`prompt_refused` / `interrupted` notice), shows as `turn_ended` in `get_reply` and `deck_status`, and no longer blocks `close_cli_window`
- (12-15) Small cleanup: `self_check.server_code`'s stale-code note now names the whole `fleetdeck` package and `fleetdeck_mcp.py` instead of "server.py"; finished `run_task` processes are reaped in the background without anyone polling them (`tests/test_task_reap.py`); the unused `_window_state` monkeypatch was removed from `tests/test_fresh_window.py`
- (12-15) Adapter step 2 (branch `feat/adapter-phase2`): `AgentAdapter` Protocol, common data shapes, `Capabilities` and errors in `fleetdeck/agents/base.py`, `registry.get()`, `ClaudeAdapter` wrapping today's functions; Claude-only folders (`PROJECTS_DIR`, `CLI_REGISTRY_DIR`, `DESKTOP_SESSIONS_DIR`) moved into the Claude adapter; `_window_options` moved to the tool layer, built from `discover()` sessions. Snapshot unchanged ([docs/adapters.md §7](docs/adapters.md#7-migration-plan))
- (12-15) `close_cli_window` right after a reply ends: a completion watch whose answer is already done no longer blocks the close (branch `fix/close-after-reply`); tool counts in the docs updated to 15
- (12-16) `cancel_task` checks the task's process start time before signalling, so a reused pid is never signalled (branch `fix/cancel-pid-reuse`)
- (12-16) `send_to_session(sender=…)`: which conversation sent a message, shown in the window's transcript, `read_cli_session`, `get_reply` and `deck_status`; `sender_warning` for two senders on one window within 10 minutes (branch `feat/sender-label`)

## 11. Done (12-20 – 12-21)

- (12-20) Session read scope (`FLEETDECK_SESSION_SCOPE`) and tool-call log redaction (`FLEETDECK_LOG_ARGS`, default `redact`) — details in [§5](#5-hardening) (branches `feat/read-scope-log-redact`, `feat/log-args-default-redact`)
- (12-20) One Ctrl+C / SIGTERM ends the server at once, without a traceback, by the signal's default action (branch `fix/clean-ctrl-c-exit`)
- (12-20) Run in a terminal, `fleetdeck-mcp` prints how to register it with a client and a one-line self-check, then exits; `--stdio` serves anyway, `--version` and `--help` added
- (12-20) Published to PyPI: 0.1.0 and 0.1.1
- (12-20) Trusted Publishing workflow: `.github/workflows/release.yml` tests, builds and publishes on a `vX.Y.Z` tag (OIDC, no stored token)
- (12-20) Ptyxis: windows fleetdeck opens show their tab bar (`--tab-with-profile= --new-window`; relies on undocumented Ptyxis behaviour) (branch `fix/ptyxis-tabbar`)
- (12-21) `FLEETDECK_PLACEMENT` (`tab` / `window`): `open_cli_window`'s placement when the call omits it; also the way around the Ptyxis fix if it breaks again (branch `release/v0.1.2`)
- (12-21) GitHub Actions on Node.js 24 releases, pinned by SHA: checkout v7.0.1, setup-uv v10.4.2, upload-artifact v7.0.2, download-artifact v8.0.2 (branch `release/v0.1.2`)
- (12-21) Released 0.1.2 (PyPI); GitHub Releases for v0.1.1 and v0.1.2 made by hand from the CHANGELOG
- (12-21) `release.yml` creates the GitHub Release after the PyPI upload (job `github-release`, `scripts/release_notes.py`) — see [§6](#6-release) (branch `feat/release-github-release`)
- (12-21) Approval audit record (`<state>/audit/approvals.jsonl`, `self_check` → `approval.audit`) — see [§9](#9-orchestration-and-review); desktop dialogs with zenity, kdialog or yad (`FLEETDECK_DESKTOP_DIALOG`) — see [§5](#5-hardening); `self_check` `known_good_version` 2.1.353 (branch `feat/hardening-2`)
