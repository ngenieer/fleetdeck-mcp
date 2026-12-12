# Roadmap

What is planned for fleetdeck, what still needs an owner's decision, and what has been put off. Items are grouped by
priority, highest first. Each item says what it is, its status, and where the background is. For the steps of the
agent-adapter work, see [docs/adapters.md §7 Migration plan](docs/adapters.md#7-migration-plan).

Status:

- **todo** — agreed, not started.
- **decision needed** — waiting for the owner to choose.
- **deferred** — consciously put off; revisit later.
- **done** — finished (see the last section).

## 1. Small cleanup

| Item | Status | Background |
|---|---|---|
| Reword the stale-code note in `self_check.server_code`: it still says "server.py changed on disk", but the fingerprint now covers every file of the `fleetdeck` package plus `fleetdeck_mcp.py` | todo | `_code_freshness` in [fleetdeck/state.py](fleetdeck/state.py); the snapshot normalizes this block, so [tests/snapshots/tools.json](tests/snapshots/tools.json) doesn't change |
| Reap finished `run_task` processes even if nobody asks for their status: today a finished task stays a zombie of the server until `get_task`/`list_tasks`/`deck_status` polls it (`_procs` in [fleetdeck/agents/claude.py](fleetdeck/agents/claude.py)); the terminal launch path is already reaped | todo | found while fixing the launcher zombie (12-12) |
| Remove (or make meaningful) the `_window_state` monkeypatch in [tests/test_fresh_window.py](tests/test_fresh_window.py): the code path under test never calls it (already so before the package split) | todo | found by the patch-poisoning check during step 1 |

## 2. Adapter phase 2

| Item | Status | Background |
|---|---|---|
| Add the adapter interface around the Claude code: `AgentAdapter` Protocol, the common data shapes, `Capabilities`, the error classes | todo | [docs/adapters.md §2](docs/adapters.md#2-the-agent-adapter-interface), step 2 of [§7](docs/adapters.md#7-migration-plan) |
| Move Claude-only settings (`PROJECTS_DIR`, `CLI_REGISTRY_DIR`, `DESKTOP_SESSIONS_DIR`) from `fleetdeck/state.py` into the Claude adapter, and `_window_options` to the tool layer once `Session` exists | todo | [docs/adapters.md §3](docs/adapters.md#3-claude-code-adapter-how-each-item-is-implemented-today) |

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

| Item | Status | Background |
|---|---|---|
| Confirmation dialogs without zenity: `kdialog` (KDE) or `yad` as alternatives | todo | [README: Choosing the receiving window](README.md#choosing-the-receiving-window) |
| Option to limit which sessions can be read (`read_cli_session`, `list_cli_sessions`, …) to sessions whose folder is inside the allowed roots | todo | [README: Security policy](README.md#security-policy) |
| Option to turn off or redact prompts in the server log (tool calls are logged with their raw arguments) | todo | `_LoggedFastMCP` in [fleetdeck/tools.py](fleetdeck/tools.py) |
| Document what `run_task(resume_session_id=…)` can reach: any session on the machine, not only ones inside the allowed roots | todo | [README: How it behaves](README.md#how-it-behaves) |

## 6. Release

| Item | Status | Background |
|---|---|---|
| Make the repository public | decision needed | |
| Publish to PyPI as `fleetdeck-mcp` (the name was free when the project was renamed — check again before publishing) | decision needed | [NOTES.md, renamed to fleetdeck](NOTES.md#12-11--renamed-to-fleetdeck) |
| Relax the `mcp==1.30.0` pin to a range, after CI tests new `mcp` versions | decision needed | [README: Environment variables](README.md#environment-variables) (the pin is noted at the end of that section) |

## 7. Optional

| Item | Status | Background |
|---|---|---|
| macOS support (`/proc` is used for open-window detection, task liveness and host detection) | deferred | [README: Requirements](README.md#requirements) |
| HTTP transport (authentication required) | deferred | non-goal of [docs/adapters.md](docs/adapters.md) |
| tmux input as a delivery fallback for agents without a message channel — only for windows fleetdeck launched, off by default | deferred | [docs/adapters.md §0 (D2)](docs/adapters.md#0-decisions-owner-2026-12-11), [§6](docs/adapters.md#6-tmux-input-for-agents-without-a-delivery-channel) |
| Rename the state folder `~/.local/state/claude-cli-mcp` to `~/.local/state/fleetdeck`, moving existing task results and opened-window records | deferred | [README: Environment variables](README.md#environment-variables) (`FLEETDECK_STATE`) |

## 8. Done (12-11, 12-12)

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
- Adapter step 1: package split with no behavior change (snapshot test of all 14 tools)
- Snapshot-test process and temp-folder leaks fixed, with a leak check
- (12-12) Terminal launch: session environment, own scope, Ptyxis D-Bus activation, tab hint
- (12-12) Tab hint: number only when the agent's children and Ptyxis's pseudo-terminals agree; Alt+number / Ctrl+Shift+O instead of Ctrl+PageUp/PageDown; the launcher process is reaped (no zombie)
