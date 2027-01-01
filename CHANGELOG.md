# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `self_check` → `server`: the fleetdeck and `mcp` SDK versions the running server loaded (`fleetdeck_version`,
  `mcp_version`, `mcp_major`, from the installed package metadata; `"unknown"` if missing), the compatibility path
  in use (`mcp_compat`: `1.x (mcp.server.fastmcp.FastMCP)` or `2.x (mcp.server.mcpserver.MCPServer)`) and the
  Python version. If the installed `mcp` changes after the server started, `mcp_installed_now` and a note say to
  restart it.
- Completion relay, off by default: with `FLEETDECK_RELAY_URL` set, a claude.ai chat can wait for work it started through
  fleetdeck and go on when it finishes, stops for the user or its window closes. Needs the user's own Cloudflare Worker
  (`relay/`), added to claude.ai as a custom connector. Unfinished results of `send_to_session`, `open_cli_window` and `run_task`
  then have a `relay` key; only a random id, a state, a number and durations are sent, signed. Watches survive a restart.
  New settings `FLEETDECK_RELAY_URL`, `FLEETDECK_RELAY_KEY_FILE`, `FLEETDECK_RELAY_TIMEOUT`; `self_check` → `config.relay`. See
  the README's "Completion relay" and `docs/completion-relay.md`.
- `self_check` names misspelled settings: a variable such as `FLEEDECK_RELAY_URL` shows in `config.unknown_names` and
  `config_warning` with the closest real name, never its value. While the relay is off because its address isn't set,
  `config.relay.why_off` says so, and names such a misspelling.
- Quick start at the top of the README; `relay/README.md` rewritten as a guide from the accounts to a first test, with a
  troubleshooting table. Korean guides: `README.ko.md` and `relay/README.ko.md` (the English ones are authoritative).
- `get_reply(watch_id=…)` reads the answer to exactly one instruction. `get_reply(cli_session_id)` works as before;
  `cli_session_id` is now optional in the schema, because one of the two is needed.

### Changed

- `mcp` 2.x is supported: the dependency is now `mcp>=1.30,<3`, and `uv.lock` pins `mcp` 2.4.0. The 1.x/2.x
  differences are in `fleetdeck/mcp_compat.py` (`FastMCP` → `MCPServer`, `call_tool`'s new `context` argument
  instead of `get_context()`, snake_case protocol fields). CI runs the tests on the locked 2.x and on `mcp==1.30.0`.
  Tool results are the same on both. One difference is visible on 2.x: tool input/output schemas no longer carry
  the titles pydantic derives from names (`"title": "Cwd"`, `"run_taskArguments"`); 2.x leaves them out itself.
- On `mcp` 2.x, a refused or failed tool call still reaches the client as `Error executing tool <name>: <reason>`
  (2.x alone would send only `Error executing tool <name>`), and plain-function tools still run one at a time,
  as on 1.x, though no longer on the event loop.
- On `mcp` 2.x, a client connected with the 2026-07-28 protocol gets no elicitation forms (`self_check` →
  `client.form_elicitation: false`), because that protocol has no server-initiated requests; window choice, close
  confirmation and grants then use the dialog / client-approval / out-of-band paths. The server reports fleetdeck's
  own version in `serverInfo` (1.x reported the `mcp` package's version).

## [0.1.3] - 2026-12-21

### Added

- `grant_action` is refused when the fleetdeck server runs inside a Claude Code session (registered with
  `claude mcp add`): outcome `refused_self_target` when the target window is the calling session itself,
  `refused_in_claude_code` otherwise. Told from `CLAUDECODE` / `CLAUDE_CODE_SESSION_ID` / `CLAUDE_CODE_ENTRYPOINT`
  or an ancestor process that is Claude Code (registry entry or executable), best effort. `self_check` →
  `config.claude_code_host` shows what was found (names only).
- A settings profile whose `mcp_servers` would start fleetdeck itself (by command, script, package or module name, a
  git URL of the repository, or a server named `fleetdeck…`) is refused, with the reason in `self_check` →
  `settings_profiles.refused`.

- The release workflow also creates the GitHub Release for the tag, after the PyPI upload succeeds (job
  `github-release`, `contents: write` only, the run's own token). Its body is the version's CHANGELOG section plus a
  PyPI link line, built by `scripts/release_notes.py`, which fails when the section is missing or empty. A release
  that already exists for the tag gets its body updated instead. No files are attached.
- `deck_status`: a window in `waiting_for_approval` or `waiting_for_user` gets `approve_in_window` — a short note
  telling the client to ask the user to approve, deny or answer in that window (or in the Claude app's Code tab when Remote Control is on),
  with the window's host, name, folder, Remote Control flag and, for Ptyxis / GNOME Terminal / tmux, how to find the
  tab. fleetdeck still never sends an approval itself.
- Approval audit record: `grant_action` and `close_cli_window(force=true)` requests and their outcomes (approved,
  denied, timeout, expired, approved but not done; the deciding channel: phone, desktop, client-approval or
  elicitation), and the grant hook's allow/deny, are appended to `<state>/audit/approvals.jsonl` (0600). Each entry has
  the time, request id, action, target window (session id, name, folder), the asking conversation's label and the
  channel — never a token, chat id, remote URL, match code or message text. Rotated to `.1` past 256 KB.
  `self_check` → `approval.audit` shows the file and the last 5 entries.
- Desktop dialogs without zenity: the window-choice, close-confirmation and approval dialogs use the first installed of
  `zenity`, `kdialog` (KDE) and `yad`, or the one `FLEETDECK_DESKTOP_DIALOG` names (`auto` by default; an unknown
  value counts as `auto`). Exit codes and timeouts are evened out per program (kdialog has no timeout: fleetdeck ends
  it at the deadline). `self_check` shows the program in use (`approval.desktop.program`) and the setting
  (`config.desktop_dialog`).
- `grant_action` and `close_cli_window` take an optional `sender` label (as `send_to_session`), recorded in the audit
  record with the client name.

### Changed

- `self_check` `known_good_version` is now 2.1.353 (the format checks passed on that Claude Code version, 12-21).

### Removed

- `self_check.socket_delivery`, the one-line pointer to the `delivery` section kept since the rename (12-15), now
  that 0.1.x releases are out.

## [0.1.2] - 2026-12-21

### Added

- `FLEETDECK_PLACEMENT` (`tab`, the default, or `window`): where `open_cli_window` opens when the call omits
  `placement`. A `placement` given in the call still wins. An unknown value counts as `tab`, and `self_check` warns
  about it (`config_warning`); `config.placement` shows the value in use and its source. In the tool schema,
  `placement` now defaults to null (meaning "use the server setting") instead of `"tab"`. If the Ptyxis tab-bar fix
  below breaks with a later Ptyxis, `FLEETDECK_PLACEMENT=window` is the way around it.

### Changed

- CI and release workflows: GitHub Actions moved to releases that run on Node.js 24, pinned by commit SHA
  (checkout v7.0.1, setup-uv v10.4.2, upload-artifact v7.0.2, download-artifact v8.0.2). CI's checkout no longer
  keeps the token in the git config (`persist-credentials: false`, as the release workflow already did).

### Fixed

- Ptyxis: a window fleetdeck opened (when no Ptyxis window existed, or with `placement="window"`) never showed a tab
  bar, so tabs added to it later looked like they replaced the earlier session; only Alt+1…9 switched between them.
  On Ptyxis 50, `ptyxis --new-window -- <command>` makes a command window that keeps its tab bar hidden. New windows
  are now opened with `--tab-with-profile= --new-window` (the default profile), which makes a regular window whose
  tab bar appears once it has two tabs. Windows opened before this fix stay as they are.

## [0.1.1] - 2026-12-20

### Added

- `fleetdeck-mcp --stdio` serves over stdio even when stdin is a terminal. `--version` and `--help` were added too.
  Arguments it doesn't know are still ignored, as before, so existing client configs keep working.

### Changed

- Run in a terminal (stdin is a TTY), `fleetdeck-mcp` no longer sits waiting for MCP input. It prints how to register
  it with a client, plus a one-line self-check (status and Claude Code version), and exits with 0. Started by a
  client (stdin is a pipe), it serves as before.
- README: the install section now explains registering the server with a client instead of running it.
  `uv tool install fleetdeck-mcp` is listed for installing ahead of time. The README also notes that Claude Code
  starts one server per session.

### Fixed

- Stopping a server started by hand (`uvx fleetdeck-mcp`, now `uvx fleetdeck-mcp --stdio` in a terminal) needed several Ctrl+C presses and printed two
  `KeyboardInterrupt` tracebacks, because the MCP SDK reads stdin in a non-daemon worker thread. Now one Ctrl+C or
  SIGTERM ends it at once with no traceback: it dies by that signal, so shells show 130 / 143. stdin closing still
  exits with 0. Running `run_task` processes and opened windows are left running, as before. A task's `meta.json` is
  now written to a temporary file and renamed into place, so an interrupted write can't leave it half-written.

## [0.1.0] - 2026-12-20

First public release on PyPI as `fleetdeck-mcp` (Linux only, alpha).

### Added

- MCP server (`fleetdeck-mcp`) that lets one conversation direct several local Claude Code sessions: `run_task` /
  `get_task` / `cancel_task`, `list_cli_sessions`, `read_cli_session`, `send_to_session` (via Claude Code's inbox
  socket, helper session as fallback), `get_reply`, `open_cli_window`, `close_cli_window`, `deck_status`, `self_check`
  and more.
- Terminal adapters: Ptyxis, GNOME Terminal, Konsole, kitty, WezTerm, Alacritty, foot, xterm, tmux and a custom template;
  optional Remote Control for new windows.
- Settings profiles for opened windows; windows start with `--strict-mcp-config` and get MCP servers only from their profile.
- Security policy: allowed roots, refused broad `allowed_tools` rules, no bypass mode.
- One-time grants (`grant_action`: `git_push`, `git_merge`) with out-of-band owner approval (desktop dialog, Telegram
  bot) and the `fleetdeck-grant-hook` entry point.
- Completion notifications (desktop, ntfy, Telegram, webhook).
- Sender labels for `send_to_session` messages and for `open_cli_window`'s first instruction.
- `FLEETDECK_SESSION_SCOPE` to limit which sessions can be read, and `FLEETDECK_LOG_ARGS` (default `redact`) for
  tool-call logging.
- Agent adapter interface (`fleetdeck/agents/`) with the Claude Code adapter.

### Changed

- Renamed from `claude-cli-mcp` to fleetdeck; old `CLAUDE_CLI_MCP_*` variables and `server.py` still work for now.
- Dependency `mcp` relaxed from `==1.30.0` to `>=1.30,<2`.
