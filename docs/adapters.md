# Agent adapters — design

Status: **proposal** (no code changes yet). Written 2026-12-11 against `fleetdeck_mcp.py` at the `rename-fleetdeck` branch
(2,669 lines, single module), Claude Code 2.1.345, Codex CLI 0.141.0, Gemini CLI 0.41.2.

Goal: keep fleetdeck's tools and behavior exactly as they are for Claude Code, but split the code so that a second
coding agent (Codex CLI, Gemini CLI, …) can be added as a plug-in without touching the MCP tools or the safety policy.

Non-goals: agent-to-agent chat; remote (HTTP) transport; macOS. Those are separate decisions.

---

## 1. Layers

```
┌───────────────────────────────────────────────────────────────────────────┐
│ MCP tool layer        run_task, get_task, list_tasks, cancel_task,         │
│                       list_cli_sessions, read_cli_session, cli_session_tools│
│                       send_to_session, get_reply, suggest_window_setup,    │
│                       open_cli_window, self_check                          │
│  - argument validation, result keys (stable contract), tool docs           │
│  - picks the agent adapter (by session → agent, or an `agent=` argument)    │
├───────────────────────────────────────────────────────────────────────────┤
│ Common policy layer   allowed working folders, permission ceiling          │
│  (agent-independent)  (modes, allowed-tools rules), human confirmation     │
│                       (desktop dialog / client approval), completion       │
│                       notifications, logging, state dir, self_check glue   │
├──────────────────────────────────┬────────────────────────────────────────┤
│ Agent adapters                   │ Terminal adapters (exist today)         │
│  claude (built in), codex, gemini│  ptyxis, gnome-terminal, konsole, kitty,│
│  discover/read/deliver/…         │  wezterm, alacritty, foot, xterm, tmux, │
│                                  │  custom template                        │
└──────────────────────────────────┴────────────────────────────────────────┘
```

Rules between layers:

- The tool layer never touches agent files, sockets or CLIs directly; it calls the adapter interface.
- The policy layer is the **only** place that decides what is allowed. Adapters receive already-checked values
  (resolved working folder, an abstract permission level) and translate them to their CLI's flags. An adapter may
  *narrow* a permission but never widen it; it must refuse when it can't express the requested level safely.
- Agent adapters ask the terminal layer for "open this argv in a window named X in folder Y"; they never pick a
  terminal themselves.

## 2. The agent adapter interface

Python `typing.Protocol` (adapters don't have to inherit anything). Interface version: **1**.

```python
class AgentAdapter(Protocol):
    name: str                       # "claude", "codex", "gemini" — stable id, used in results and config
    interface_version: int          # = 1; the host refuses adapters with an unknown major version

    def capabilities(self) -> Capabilities: ...
    def discover(self, *, open_only: bool, limit: int) -> list[Session]: ...
    def read(self, session_id: str, *, last: int, include_tools: bool) -> Transcript: ...
    def deliver(self, session_id: str, message: Message, *, timeout: float) -> Delivery: ...
    def await_reply(self, session_id: str, anchor: ReplyAnchor, *, timeout: float) -> Reply: ...
    def launch(self, req: LaunchRequest, terminal: TerminalPort) -> Launch: ...
    def run(self, req: RunRequest) -> TaskHandle: ...           # headless background task
    def task_status(self, handle: TaskHandle) -> TaskStatus: ...
    def cancel(self, handle: TaskHandle) -> TaskStatus: ...
    def health(self) -> Health: ...                              # feeds self_check
```

### 2.1 Common data shapes

All are frozen dataclasses; times are UTC epoch seconds; text fields are already truncated by the adapter only where
noted (the tool layer does user-facing truncation).

| Shape | Fields |
|---|---|
| `Session` | `agent`, `session_id`, `name`, `cwd`, `open: bool`, `status: idle\|busy\|waiting\|unknown`, `waiting_for`, `host` (terminal app), `pid`, `started_at`, `last_activity`, `last_prompt`, `last_received`, `extra: dict` (adapter-specific, passed through to results under `agent_extra`) |
| `Message` | `body`, `sender_name` (always `"fleetdeck"`), `msg_id` (uuid), `reply_hint: bool` (append the "answer here" note) |
| `Transcript` | `session`, `items: list[Item]` (`role: user\|assistant\|peer\|tool`, `text`, `at`), `format_warning`, `truncated` |
| `Delivery` | `delivered: bool`, `stage: delivered\|queued\|held\|not_seen`, `via` (adapter-defined path id, e.g. `"socket"`, `"helper"`, `"tmux"`), `fallback_reason`, `confirm_ms`, `held_for_approval`, `notes: list[str]` |
| `ReplyAnchor` | `body` (peer message text) **or** `typed` (a human-typed instruction prefix), `since` |
| `Reply` | `status: done\|still_working\|waiting_for_user\|message_not_found`, `text`, `message_at`, `ended_by`, `waiting_for` |
| `LaunchRequest` | `prompt`, `cwd` (resolved, policy-checked), `name`, `permission: PermissionLevel`, `model`, `placement`, `remote_control` (adapter may ignore → reported in `Launch.ignored`) |
| `Launch` | `session_id`, `argv` (for logs), `terminal_adapter`, `opened_as`, `ignored: list[str]` |
| `RunRequest` | `prompt`, `cwd`, `permission`, `allowed_tools` (already policy-checked), `resume_session_id`, `model` |
| `TaskHandle` / `TaskStatus` | `task_id`; `status: running\|done\|failed\|cancelled\|lost`, `result`, `error`, `session_id`, `cost_usd`, `duration_s` |
| `PermissionLevel` | enum the policy layer hands out: `read_only`, `ask` (agent asks a human for every change), `edit` (file edits auto, commands ask), `plan`. **No "bypass all".** |

### 2.2 Capabilities (feature declaration)

```python
@dataclass(frozen=True)
class Capabilities:
    discover_open: bool          # can tell which sessions are running right now
    read: bool                   # can read transcripts
    deliver: Literal["none", "native", "tmux"]   # how a message reaches a running session
    deliver_confirmed: bool      # delivery can be verified in the transcript
    await_reply: bool
    launch: bool                 # can open a visible interactive window
    run: bool                    # headless background task
    resume: bool                 # run/launch can continue an existing session
    permission_levels: frozenset[PermissionLevel]
    remote_control: bool
    formats: dict[str, str]      # e.g. {"transcript": "private", "events": "documented"} — shown in self_check
```

The tool layer uses capabilities to (a) hide/reject operations per agent with a clear error (`AgentUnsupported`),
(b) describe each agent in `self_check`, and (c) decide which tools' docs mention which agents. Capabilities are
static per adapter version *plus* a runtime `health()` that can downgrade them (e.g. "socket format changed →
deliver falls back").

### 2.3 Errors

One exception hierarchy, mapped to the same `ValueError` messages the tools raise today (MCP clients see text):

| Exception | Meaning | Tool behavior |
|---|---|---|
| `AgentUnsupported(capability)` | adapter lacks the capability | error naming the agent and what it can't do |
| `SessionNotFound` | unknown id (not on disk, not open) | same text as today's "No transcript for session …" |
| `SessionNotReady` | open but not readable yet (no transcript) | not an error: callers wait / return `still_working` |
| `FormatChanged(detail)` | private format no longer matches | tools degrade (`format_warning`) or refuse, as today |
| `PolicyRefused(reason)` | raised only by the policy layer | today's refusal texts |
| `DeliveryUnsafe(reason)` | e.g. tmux pane shows a permission/trust dialog | not delivered, nothing typed, reason in result |
| `AgentError(stderr_tail)` | CLI failed | task `failed` with `error` |

Adapters must never raise for "not delivered" — that is a normal `Delivery(delivered=False, …)`.

## 3. Claude Code adapter: how each item is implemented today

| Interface | Today in `fleetdeck_mcp.py` | Mechanism | Format status |
|---|---|---|---|
| `discover` | `_open_sessions_registry` (824), `_open_sessions` (811), `_open_via_listagents` (772), `_interactive_claude_pids` (715), `_host_app` (691), `_proc_start` (673), `_summary` (891), `list_cli_sessions` (922) | `~/.claude/sessions/<pid>.json` checked against `/proc/<pid>/stat` start time; `ListAgents` helper as fallback; transcripts `~/.claude/projects/*/<id>.jsonl` | private |
| `read` | `read_cli_session` (967), `_read_head/_tail/_parse_lines` (495–540), `_transcript_check` (543), `_user_text` (575), `_peer_origin` (853), `_last_inputs` (868), `_resolve_session` (609), `_session_id` (641) | JSONL transcript | private |
| `deliver` | `_deliver` (1589), `_deliver_socket` (1517), `_peer_wire_line` (1437), `_socket_target` (1462), `_socket_send` (1483), `_socket_confirm` (1496), `_receiver_permission_mode` (1491), `_find_peer_delivery` (1142), `_deliver_result` (1652), helper `_SEND_PROMPT` path | inbox socket (`messagingSocketPath`), helper `claude -p` + `SendMessage` as fallback | socket line: private; `SendMessage`: official |
| `await_reply` | `_reply_scan` (1180), `_wait_reply` (1239), `_transcript_when_ready` (656), `_window_state` (1234) | transcript scan to `system/turn_duration`; registry `status=waiting` | private |
| `launch` | `open_cli_window` (2161, the claude-specific part: argv build, `--session-id`, `--name`, `--remote-control=`), `_rc_registered` (2121), `_opened_save/_load` (1872–1889) | interactive `claude` in a terminal adapter | CLI flags: official |
| `run` / `task_status` / `cancel` | `_start` (358), `_wait` (397), `_status` (321), `_is_running` (302), `cancel_task` (471), `_task_dir` (295) | detached `claude -p --output-format json` | official |
| `health` | `_registry_health` (736), `_transcript_check`, `_socket_delivery_check` (1567), `_cli_version` (2582), `_claude_bin_source` (279), `KNOWN_GOOD_CLI_VERSION` | | — |
| `capabilities` | implicit | all true; `permission_levels` = acceptEdits/auto/manual/dontAsk/plan mapped from `ALLOWED_MODES` | — |

Stays in the **policy layer**: `_allowed_roots`/`_check_cwd` (83–128), `_check_allowed_tools` and rule parsing
(129–210, today Claude-rule-syntax specific — see §7), `ALLOWED_MODES` (as the abstract `PermissionLevel` mapping),
`_native_choose`/`_native_env`/`_form_elicitation_supported` (human confirmation, 1291–1430), notifications
(2299–2545), `_default_cwd`, `_apply_legacy_env`, `_code_freshness`, logging.

Stays in the **tool layer**: the 12 `@mcp.tool` functions, their docstrings and result-key assembly,
`_window_options`/labels (1356–1405, agent-neutral once `Session` exists), `suggest_window_setup` (1958).

Already separate: terminal adapters (2014–2160) — becomes `fleetdeck/terminals.py` unchanged.

## 4. Registration, versioning, conformance tests

**Registration.** Python entry points, group **`fleetdeck.agents`**:

```toml
# in a third-party package's pyproject.toml
[project.entry-points."fleetdeck.agents"]
codex = "fleetdeck_codex:CodexAdapter"
```

The built-in Claude adapter is registered the same way from fleetdeck's own `pyproject.toml`, so there is one code
path. Terminal adapters get a parallel group **`fleetdeck.terminals`** later (not needed now). Selection:
`FLEETDECK_AGENTS=claude,codex` (default: all installed whose `health()` finds the CLI). An adapter that fails to
import or reports an unknown `interface_version` is skipped and listed in `self_check.agents[].error`.

**Versioning.** `interface_version` is an integer major version. Additive changes (new optional method with a default
in a base mixin, new optional dataclass field with a default) keep the version; anything else bumps it. The host
supports the current and the previous major for one release. Data shapes are dataclasses with defaults so old
adapters keep working when fields are added.

**Conformance tests.** A reusable pytest suite shipped as `fleetdeck.testing`:

- `adapter_contract(adapter_factory, fixtures)` parametrizes generic tests over a *fake environment* the adapter
  provides (temp home with sample session files, a stub CLI on `PATH`). Every adapter runs the same tests:
  discover returns well-formed `Session`s; `read` of a sample; unknown id → `SessionNotFound`; open-but-no-transcript
  → `SessionNotReady`; `deliver` never raises for "not delivered"; no duplicate delivery after a late confirmation;
  `run` → `task_status` → `done` with the stub CLI; `cancel` of a running stub; `launch` produces argv where the
  prompt is a single argument and nothing goes through a shell; permission levels outside `capabilities` are refused.
- Capability-gated: tests for capabilities the adapter declares false are skipped, and the suite checks the adapter
  raises `AgentUnsupported` for them.
- Live tests stay opt-in per adapter (`FLEETDECK_LIVE_TESTS=1`, marker `live`), as today.

## 5. Second adapter candidates

Sources: each CLI's `--help` on this machine, the session files on disk (record types only), and the official docs
(geminicli.com/docs; learn.chatgpt.com/docs — the developers.openai.com/codex pages redirect there).

### 5.1 Codex CLI (0.141.0)

| Interface | How | Confidence |
|---|---|---|
| `run` | `codex exec --json -C <cwd> --sandbox <…> [-m model] -- <prompt>`; `-o <file>` writes the final message; JSONL events `thread.started{thread_id}`, `turn.completed`, `turn.failed`, `item.completed` (`agent_message`). Exit codes **not documented** → judge by events | high |
| `resume` | `codex exec resume <SESSION_ID> <prompt>` (keeps cwd/sandbox) | high |
| `read` | rollouts `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl` (records `session_meta`, `event_msg` user_message/agent_message/task_complete, `response_item`…); `session_index.jsonl` (`id`, `thread_name`, `updated_at`). Layout and schema **not documented** → private, needs a format guard like Claude's | medium |
| `discover` (open) | no registry of running sessions found. Options: process scan for `codex` with `/proc/<pid>/cwd` + newest rollout mtime (heuristic), or only sessions we launched (we know the pid). Mark `discover_open` as "launched-by-fleetdeck only" | low |
| `deliver` | Documented: `codex queue --thread <id> --message …` — **not in 0.141.0** and needs a running daemon or `--remote` server. App-server JSON-RPC `turn/start` / `turn/steer` works only for sessions attached to an app-server (`codex --remote unix://PATH`); protocol "may change without notice". Plan: when fleetdeck launches Codex, start it as `codex --remote unix://<state>/codex-<id>.sock` against an app-server it owns → native delivery for its own windows; sessions started elsewhere → tmux fallback (§6) or unsupported | medium (own windows), low (others) |
| `await_reply` | rollout scan until `task_complete` (or app-server `turn/completed` for attached sessions) | medium |
| `launch` | `codex -C <cwd> [-m] [-s/-a] <prompt>` in a terminal adapter; no `--session-id` flag → learn the id from the newest rollout with matching cwd after start, or from the app-server `thread/start` result | medium |
| permissions | `--sandbox read-only\|workspace-write` + `--ask-for-approval on-request\|never`; map `read_only`→read-only, `edit`→workspace-write+on-request, `plan`→read-only. Never `danger-full-access` or `--dangerously-bypass-…` | high |
| `remote_control` | `codex remote-control` exists (daemon + pairing); different product — report `ignored` at first | — |

### 5.2 Gemini CLI (0.41.2)

Note from its docs: "Unpaid tier and Google One users: Gemini CLI was replaced by Antigravity CLI on June 18th, 2026."
The adapter's audience may shrink; weigh this before investing.

| Interface | How | Confidence |
|---|---|---|
| `run` | `gemini -p <prompt> --output-format json` → `{response, stats, error}`; `stream-json` events `init` (session id, model), `message`, `tool_use`, `tool_result`, `error`, `result`. Exit codes documented: 0, 1, 42 (input), 53 (turn limit). Use `stream-json` to get the session id | high |
| `resume` | `gemini -r <session-id> -p <prompt>` | high |
| `read` | `~/.gemini/tmp/<project_hash>/chats/session-*.jsonl` (first record: `sessionId`, `projectHash`, `startTime`, `lastUpdated`, `kind`). Location documented, format **not** → private | medium |
| `discover` (open) | no running-session registry documented; process scan heuristic or own windows only | low |
| `deliver` | **no official way** into a running interactive session. ACP (`--acp`, stdio JSON-RPC: `initialize`, `newSession`, `loadSession`, `prompt`, `cancel`) only for sessions the client itself spawned — a headless "attached" session, not a visible TUI. Visible windows: tmux fallback only | low |
| `await_reply` | chat file scan (format private) or ACP responses for ACP sessions | medium |
| `launch` | `gemini -i <prompt> [--session-id <uuid>] [--approval-mode …] [-m]` in a terminal adapter. `--session-id` is in `--help` but **not documented** on the docs site — verify before relying on it | medium |
| permissions | `--approval-mode default\|auto_edit\|plan` (never `yolo`); headless treats `ask_user` as deny, which is the safe default. Trusted folders: headless in an untrusted folder exits with `FatalUntrustedWorkspaceError` when folder trust is enabled; do not pass `--skip-trust` on the user's behalf | high |

### 5.3 Recommendation

Codex first: `exec --json` + `exec resume` give a solid `run`, and an app-server-attached window gives a real
(documented, if unstable) delivery path for windows fleetdeck opens. Gemini second, and only if the Antigravity
change doesn't make it moot.

## 6. tmux input for agents without a delivery channel

For sessions that run inside tmux and have no message API, `deliver` can type into the pane. Typing into a terminal
is blind by nature, so the adapter only does it when every check passes; otherwise it returns
`Delivery(delivered=False, stage="held", notes=[reason])` and types nothing.

Checks, in order, immediately before sending:

1. **Right pane.** The target pane id was recorded at launch (`tmux new-window -P -F '#{pane_id}'`). Re-verify
   `#{pane_pid}` is still the agent process (or its shell parent) and its start time matches what was recorded
   (the same `/proc` start-time check used for Claude sessions). Never target by window name alone.
2. **Not in copy/scroll mode, not zoomed into another pane**: `#{pane_in_mode}` = 0.
3. **Screen looks like an idle prompt.** `tmux capture-pane -p -J -t <pane>` (last ~40 lines) must match the
   adapter's *idle prompt* pattern and must **not** match any *blocking dialog* pattern: permission/approval
   prompts ("Allow …?", "Approve", "[y/N]", numbered option menus), trust dialogs ("Do you trust …", "Trust folder"),
   login/auth screens, "Bypass … mode" warnings, update prompts. Patterns are per adapter and versioned with it; an
   unknown screen counts as blocking.
4. **Agent not busy**: no spinner/"working" marker in the capture, and the session file hasn't changed in the last
   ~2 s.
5. **Single-shot input**: send the message with `tmux send-keys -l -t <pane> -- <text>` (literal mode, so nothing is
   interpreted as a key name), then a separate `send-keys Enter`. Multi-line text is sent via bracketed paste
   (`tmux load-buffer -` + `paste-buffer -p`) so newlines don't submit early. Reject control characters except `\n`.
6. **Confirm**: as with sockets — look for the message in the transcript within a short timeout; if not seen, capture
   the pane again and report; **never retype**.
7. **Never answer dialogs.** The adapter must not send `y`, Enter on a menu, or any approval keystroke on the user's
   behalf, even if asked by a caller. A blocking dialog is reported to the caller as `waiting_for_user`.

Also: only panes in the user's own tmux server (`$TMUX_TMPDIR`/default socket, owned by the uid); never `-S` to a
socket the user didn't configure.

## 7. Migration plan

Each step keeps all tool names, arguments and result keys, and the full test suite (plus live tests) green.

1. **Package layout, no behavior change.** `fleetdeck_mcp.py` → package `fleetdeck/` with `tools.py`, `policy.py`,
   `notify.py`, `terminals.py`, `agents/claude.py`, `state.py`. Keep `fleetdeck_mcp.py` as a thin module re-exporting
   `main` (and private names tests use, until tests are updated). Pure moves — reviewed as moves.
2. **Introduce the interface around Claude.** Add `fleetdeck/agents/base.py` (Protocol, dataclasses, errors,
   `Capabilities`). Make `agents/claude.py` implement it by wrapping today's functions; tools call
   `registry.get("claude")`. Snapshot test: every tool's result for a fixed fake environment is byte-identical
   before/after.
3. **Abstract permissions.** Policy layer hands adapters a `PermissionLevel`; Claude maps it to today's modes.
   `allowed_tools` stays Claude-only (documented as such); other adapters reject it with `AgentUnsupported` until a
   common rule form exists.
4. **Session → agent routing.** Session ids get an agent namespace in results (`agent` key added; ids unchanged for
   Claude). `list_cli_sessions` merges adapters; `send_to_session`/`get_reply` route by the session's agent. Default
   agent for `run_task`/`open_cli_window` = `claude`; new optional `agent=` argument.
5. **Conformance suite** (`fleetdeck.testing`) running against the Claude adapter with its fake environment.
6. **Codex adapter, read-only first**: `run`/`resume`/`read` + format guard, then `launch` with an owned app-server
   for delivery, then the tmux fallback behind `FLEETDECK_TMUX_DELIVERY=1` (off by default).
7. **Entry points** (`fleetdeck.agents`) and third-party adapters; `self_check.agents` lists each adapter's
   capabilities, health and format status.

Open questions for the owner: whether non-Claude agents justify the extra surface (security review of each CLI's
permission flags; private formats ×3); whether the tmux fallback should exist at all or stay limited to windows
fleetdeck launched itself.
