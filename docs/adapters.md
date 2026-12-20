# Agent adapters — design

Status: **step 1 done** (ba1d3a2, merged to main) — the package split with no behavior change. **Step 2 done**
(2026-12-15, merged) — the interface around the Claude code. **Step 4 done without its result changes** (2026-12-16,
branch `feat/adapter-phase4`) — the tools go through the adapter; step 3 and the `agent` key wait. What each step
covers and leaves for later is in §7. Owner decisions of
2026-12-11 are recorded in §0; what comes next is tracked in [ROADMAP.md](../ROADMAP.md). Written 2026-12-11 against Claude Code 2.1.345, Codex CLI 0.141.0,
Gemini CLI 0.41.2. Line numbers in §3 refer to `fleetdeck_mcp.py` at commit `d9de6ec` (3,099 lines, single module,
14 MCP tools at the time; 15 today with `grant_action`) — the last single-module version.

Goal: keep fleetdeck's tools and behavior exactly as they are for Claude Code, but split the code so that a second
coding agent (Codex CLI, Gemini CLI, …) can be added as a plug-in without touching the MCP tools or the safety policy.

Non-goals: agent-to-agent chat; remote (HTTP) transport; macOS. Those are separate decisions.

Related proposal: delegated instructions and one-time grants for windows fleetdeck opens —
[delegation-and-permissions.md](delegation-and-permissions.md) (Claude-only, like `allowed_tools` under D5; carried next to
`PermissionLevel` in `LaunchRequest`, not folded into it).

## 0. Decisions (owner, 2026-12-11)

| # | Question | Decision |
|---|---|---|
| D1 | Do non-Claude agents justify the extra surface? | **Step 1 goes ahead now** (the split is worth it on its own). Whether to build a Codex adapter is decided again after step 1. |
| D2 | tmux input fallback (§6) | **Decided:** only for windows fleetdeck itself launched (pane id recorded at launch), **off by default** (`FLEETDECK_TMUX_DELIVERY=1` to enable). Never for windows started elsewhere. |
| D3 | Gemini adapter (§5.2) | **On hold** (Antigravity replacement for unpaid tiers; no official delivery path). |
| D4 | Codex adapter scope, if built | **Read-only first**: `run`/`resume`/`read` + format guard. Owned app-server delivery and launch come later, as a separate decision. |
| D5 | `allowed_tools` | **Claude-only** (its rule syntax). Other adapters reject it with `AgentUnsupported`; no common rule form for now. |
| D6 | `deck_status`, `close_cli_window` (added after the first draft) | Both are **tool-layer** tools. The close mechanism itself (verify pid/start time, SIGTERM → optional SIGKILL, registry/terminal cleanup) is an **agent-adapter capability on the launch side**; who may be closed (scope, approval prompts, pending watches) and the human confirmation stay in the policy layer. See §3.1. |

---

## 1. Layers

```
┌───────────────────────────────────────────────────────────────────────────┐
│ MCP tool layer        run_task, get_task, list_tasks, cancel_task,         │
│ (15 tools)            list_cli_sessions, read_cli_session, cli_session_tools│
│                       send_to_session, get_reply, suggest_window_setup,    │
│                       open_cli_window, close_cli_window, deck_status,      │
│                       grant_action, self_check                             │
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
    def close(self, session_id: str, *, force: bool) -> Close: ...  # launch-side capability (D6); policy checked first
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
| `LaunchRequest` | `prompt`, `cwd` (resolved, policy-checked), `name`, `permission: PermissionLevel`, `model`, `placement`, `remote_control` (adapter may ignore → reported in `Launch.ignored`; `None` = adapter default), `sender`, `client` (first-prompt envelope), `extra: dict` (adapter-specific options) |
| `Launch` | `session_id` (chosen by the adapter), `argv` (for logs: prompt and settings replaced), `terminal_adapter`, `opened_as`, `ignored: list[str]`, `extra: dict` |
| `Close` | `closed: bool`, `method` (e.g. `"SIGTERM"`, `"SIGTERM → SIGKILL (force)"`), `exit_ms`, `transcript_kept`, `registry`, `terminal`, `resume` (command to continue the session) |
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
    close: bool                  # can end a window it launched (D6)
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
| `discover` | `_open_sessions_registry` (824), `_open_sessions` (811), `_open_via_listagents` (772), `_interactive_claude_pids` (715), `_host_app` (691), `_proc_start` (673), `_registry_entry` (1449), `_summary` (891), `_open_window_names` (2286), `_recent_cwds` (2305); used by `list_cli_sessions` (922), `deck_status` (2225), `suggest_window_setup` (2324) | `~/.claude/sessions/<pid>.json` checked against `/proc/<pid>/stat` start time; `ListAgents` helper as fallback; transcripts `~/.claude/projects/*/<id>.jsonl` | private |
| `read` | `read_cli_session` (967), `_read_head/_tail/_parse_lines/_read_tail_counted` (495–540), `_transcript_check` (543), `_user_text` (575), `_local_ts` (596), `_peer_origin` (853), `_last_inputs` (868), `_resolve_session` (609), `_session_id` (641), `_session_toolset` (1044, for `cli_session_tools` 1076), `_deck_scan` (2138, for `deck_status`) | JSONL transcript | private |
| `deliver` | `_deliver` (1589), `_deliver_socket` (1517), `_peer_wire_line` (1437), `_socket_target` (1462), `_socket_send` (1483), `_socket_confirm` (1496), `_receiver_permission_mode` (1491), `_find_peer_delivery` (1142), `_deliver_result` (1652), helper `_SEND_PROMPT` path (1123) | inbox socket (`messagingSocketPath`), helper `claude -p` + `SendMessage` as fallback | socket line: private; `SendMessage`: official |
| `await_reply` | `_reply_scan` (1180), `_wait_reply` (1239), `_transcript_when_ready` (656), `_window_state` (1234) | transcript scan to `system/turn_duration`; registry `status=waiting` | private |
| `launch` | `open_cli_window` (2531, the claude-specific part: argv build, `--session-id`, `--name`, `--remote-control=`), `_remote_control_wanted` (2484), `_rc_registered` (2491), `_opened_save/_load` (1872–1888) | interactive `claude` in a terminal adapter | CLI flags: official |
| `close` (D6) | `_close_window` (2006), `_pid_alive` (1925), `_wait_gone` (1935); terminal side `_tmux_cleanup` (1992) | SIGTERM to the registered pid after a `/proc` start-time check, SIGKILL only with `force`; registry entry removal; `claude --resume <id>` afterwards | signals: generic; registry `bridgeSessionId`: private |
| `run` / `task_status` / `cancel` | `_start` (358), `_wait` (397), `_status` (321), `_is_running` (302), `cancel_task` (471), `_task_dir` (295) | detached `claude -p --output-format json` | official |
| `health` | `_registry_health` (736), `_transcript_check`, `_socket_delivery_check` (1567), `_cli_version` (3008), `_claude_bin_source` (279), `KNOWN_GOOD_CLI_VERSION` (2916) | | — |
| `capabilities` | implicit | all true; `permission_levels` = acceptEdits/auto/manual/dontAsk/plan mapped from `ALLOWED_MODES` | — |

Stays in the **policy layer**: `_allowed_roots`/`_check_cwd` (83–106), `_check_allowed_tools` and rule parsing
(109–211, Claude-rule-syntax specific — Claude-only by D5), `ALLOWED_MODES` (74, as the abstract `PermissionLevel`
mapping), human confirmation `_native_env`/`_native_dialog_available`/`_native_choose` (1291–1353),
`_form_elicitation_supported` (1406), `_native_confirm` (1973), close policy `_close_scope`/`_close_refusal`
(1920, 1945). Shared state and settings: `_apply_legacy_env`/`STATE_DIR`/`_default_cwd` (35–72), `_log` (213),
`CONFIRM_MODE` (1287), `OPENED_FILE`/`_opened_*` (1869–1888), `_code_freshness` (2941). Notifications:
2659–2914.

Stays in the **tool layer**: the 15 `@mcp.tool` functions (14 when this table was written, plus `grant_action`), their docstrings and result-key assembly,
`_label_matches` (1401), `_deck_line`/`_deck_state`/`_deck_row` (2130–2221), `_unique_name`/`_suggest_name`
(2290–2302), `_config_report` (2971), `_startup_check`/`main` (3081–3095). `_window_options` (1356) builds labels
from Claude's open-window list; it moves to the tool layer once `Session` exists (step 2) and stays with the Claude
code until then. **Moved (step 2, 2026-12-15)**: `tools._window_options` builds the labels from the adapter's
`discover(open_only=True)` sessions; the Claude settings `PROJECTS_DIR`, `CLI_REGISTRY_DIR`, `DESKTOP_SESSIONS_DIR`
now live in `agents/claude.py`.

Already separate: terminal adapters (2380–2528) — becomes `fleetdeck/terminals.py` unchanged.

### 3.1 The two tools added after the first draft (D6)

| Tool | Layer | Uses |
|---|---|---|
| `deck_status` (2225) | tool | `discover` (open sessions + registry entry for `remote_control`), `read` (`_deck_scan`: last instruction, first answer line), `task_status` of running `run_task` tasks; pending notification watches from the notification module. Per-agent rows will carry `agent`. Agents without `discover_open` contribute only sessions fleetdeck launched. |
| `close_cli_window` (2067) | tool | target check like `send_to_session` (`_window_options`, `_label_matches`); **policy**: `_close_refusal` (scope `opened`/`all`, never a window on a permission prompt, busy/waiting/pending watch unless `force`) and the human confirmation (form or desktop dialog); **adapter** `close` capability does the actual shutdown. Agents without `close` → `AgentUnsupported`. |

### 3.2 Delivery and the inbox socket: can an official path be swapped in? (review 2026-12-15)

Question: if Anthropic opens an official way to message another session, can fleetdeck switch to it by changing the
Claude adapter only? Checked against the code on `main` (`86398cc`). (The line numbers in the table above are from
before the package split and are stale; the names are still right.)

**Where the socket knowledge lives — all in `fleetdeck/agents/claude.py`**: `_peer_wire_line` (the only code that
knows the wire format), `_socket_target` (registry `peerProtocol` / `messagingSocketPath`), `_socket_send`,
`_socket_listening` (`/proc/net/unix`), `_deliver_socket`, `_socket_confirm`, the outcome history
(`_socket_history`, `_socket_record`, `_format_verdict`), `_socket_delivery_check`, and the choice of path in
`_deliver`; the adapter exposes them only through `deliver()` / `delivery_health()`. A test (`test_only_send_to_session_and_self_check_reach_the_socket`) checks over the whole package that
only `send_to_session` and `self_check` can reach the socket code, and a runtime test checks that `list_cli_sessions`,
`read_cli_session` and `deck_status` work with a broken socket.

**Swapping the path**: today a new transport means one more branch in `_deliver` (before or instead of the socket),
its own confirmation (the transcript check `_socket_confirm` / `_find_peer_delivery` is transport-neutral and can be
reused), and a health section. Nothing in `run_task`, `open_cli_window`, `read_cli_session`, `deck_status`, grants or
approvals depends on the socket.

**Where the socket leaked out of the adapter, and what was done** (cleaned up 2026-12-15, branch
`refactor/delivery-interface`):

| # | Where | Was | Now |
|---|---|---|---|
| 1 | `tools.send_to_session` | called `claude._deliver` directly | calls `fleetdeck/agents/delivery.py` → `deliver()`, the transport-neutral seam; the adapter's entry points are `claude.deliver()` / `claude.delivery_health()` |
| 2 | `tools.send_to_session` | `via == "socket"` meant "queued behind the current work" | the adapter returns `stage` (`delivered` \| `queued` \| `held` \| `not_seen`, §2.1); the tool checks `stage == "queued"` |
| 3 | `tools.self_check` | section `socket_delivery`; `effects.send_to_session` built its own socket wording | section `delivery` = `{mode, status, summary, transports, affects, socket: {…windows, format…}}`; `effects.send_to_session` is the adapter's `summary` |
| 4 | tool descriptions of `send_to_session` | described the inbox socket and listed `via` values | describe delivery neutrally (direct path, helper fallback, `stage`, `via` names the path) |
| 5 | result keys | `socket_problem`, `socket_note` | `delivery_problem`, `delivery_note` |
| 6 | setting | `FLEETDECK_DELIVERY=auto\|socket\|helper` | `auto\|direct\|helper`; `socket` still accepted as the old name of `direct` |
| 7 | `fleetdeck/state.py` | `SEND_MODEL` comment named the socket | names "the adapter's direct delivery path" |

Kept on purpose: `via` values (`socket`, `helper`, `socket→helper`) — §2.1 defines `via` as the adapter's own path
id; and `msg_id`, `held_for_approval` (neutral already). Tests check that `tools.py` uses none of the socket
helpers and goes through `delivery.deliver`.

**Compatibility** (owner asked for a judgment): results are read by models, not programs, so the two result keys
were renamed without aliases (README notes the old names). `self_check` kept a one-line pointer at
`socket_delivery` ("moved to delivery …") for a release, since older notes and conversations named it; the full
structure wasn't duplicated. The pointer was removed after the 0.1.x releases (2026-12-21, branch
`feat/hardening-1`); only `delivery` remains. `FLEETDECK_DELIVERY=socket` keeps working indefinitely (one line of code; users set it in
their client config).

**Adding an official transport now**: a new branch in `claude._deliver` (and a health part in
`claude.delivery_health`, next to `socket`), chosen by `FLEETDECK_DELIVERY` (`auto` = official when available,
direct socket next, helper last — that order is the owner's call when it exists). Nothing in `tools.py` or
`delivery.py` changes. The full `AgentAdapter` (§2, §7 step 2) would later turn `delivery.py` into a lookup of the
session's adapter.

**What `self_check` can and can't tell** (added 2026-12-15): registry fields, the socket file, and whether a process
listens on it — all read-only, no connection made. The wire format can only be confirmed by a real send, so
`delivery.socket.format` reports the recorded outcomes of earlier sends (kept in `<state>/socket_history.json`, last
20, no message text or path): `ok` (last confirmed on a version), `not yet confirmed on <version>` (windows run a
newer Claude Code than the last confirmed send), `unknown` (no send recorded yet) or `suspect` (the last 3 socket
writes were never recorded by the receivers while the helper's copies arrived — the pattern of a format change).
With no open window the status is `unknown: no open windows to check`. `delivery.affects` names the tools that
depend on it.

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
change doesn't make it moot. (Decided: Codex is reconsidered after step 1, read-only first — D1, D4; Gemini on hold — D3.)

## 6. tmux input for agents without a delivery channel

For sessions that run inside tmux and have no message API, `deliver` can type into the pane. Typing into a terminal
is blind by nature, so the adapter only does it when every check passes; otherwise it returns
`Delivery(delivered=False, stage="held", notes=[reason])` and types nothing.

**Scope (D2, decided):** only panes of windows fleetdeck itself launched (their pane id is recorded at launch), and
only when `FLEETDECK_TMUX_DELIVERY=1` — off by default. A session started anywhere else is never typed into; it gets
`deliver="none"` for that session.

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

1. **Package layout, no behavior change** — **done** (ba1d3a2, merged). `fleetdeck_mcp.py` → package `fleetdeck/` with `tools.py`,
   `policy.py`, `notify.py`, `terminals.py`, `agents/claude.py`, `state.py`. `fleetdeck_mcp.py` stays as a thin module
   re-exporting `main` (the `fleetdeck-mcp` script and the `server.py` shim keep working). No Protocol or dataclasses
   yet — pure moves, reviewed as moves. Rules for the split:
   - Settings read from the environment at import live in **one** module (`state.py`), and every cross-module
     reference is qualified (`state.CONFIRM_MODE`, `claude._start(...)`), never `from … import name`, so a value or
     function exists in exactly one place and replacing it (tests, monkeypatch) affects every caller.
   - Tests patch the module that defines a name; each patch is shown to take effect (a deliberately broken stub
     makes the test fail).
   - A snapshot test of every tool (14 then; 15 now — `grant_action` was added later and is in the snapshot) against
     a fake home and a fake `claude` is recorded **before** the move and must match byte for byte after it.
2. **Introduce the interface around Claude.** Add `fleetdeck/agents/base.py` (Protocol, dataclasses, errors,
   `Capabilities`). Make `agents/claude.py` implement it by wrapping today's functions; tools call
   `registry.get("claude")`. Snapshot test: every tool's result for a fixed fake environment is byte-identical
   before/after.
   **Done (2026-12-15, branch `feat/adapter-phase2`)**, snapshot byte-identical. What was built and where it differs
   from the plan above:
   - `fleetdeck/agents/base.py` (Protocol, §2.1 shapes, `PermissionLevel`, `Capabilities`, §2.3 errors — all
     subclasses of `AdapterError(ValueError)`, so tool texts stay the same), `fleetdeck/agents/registry.py`
     (`get(name)`, refuses an unknown interface version), `ClaudeAdapter` / `claude.ADAPTER` wrapping today's
     functions; tests in `tests/test_adapter_interface.py`.
   - The tools call `registry.get()` only for their window list (`_window_options`, now in the tool layer and built
     from `discover()` sessions). Everywhere else they still call `claude.*` functions directly, because those
     results carry Claude-specific keys that the common shapes don't have (e.g. `helper_task_id`,
     `target_status_before`, `state_hint`); turning every result into a common shape and back would change results.
     That routing is left to step 4 (results get an `agent` key there anyway). `delivery.py` likewise still calls
     `claude.deliver()` with the window dict.
   - `launch` raised `AgentUnsupported` (moved later, see step 4 "Launch"): `open_cli_window` still built the claude argv and picked the terminal
     itself; moving that into the adapter is separate work. `run` takes Claude's mode string; a `PermissionLevel` is
     refused until step 3. `PermissionLevel.read_only` has no Claude mode chosen for it, so it isn't in
     `capabilities().permission_levels`.
   - Moved into the adapter: transcript parsing for `read_cli_session` (`_transcript_items`) and the body of
     `cancel_task` (`_cancel`), so `read()` / `cancel()` share them with the tools.
   - Claude-only folders (`PROJECTS_DIR`, `CLI_REGISTRY_DIR`, `DESKTOP_SESSIONS_DIR`) moved from `state.py` to
     `agents/claude.py` (§3). This relaxes step 1's rule "settings read at import live in one module": adapter-owned
     settings now live in their adapter; agent-independent ones stay in `state.py`.
3. **Abstract permissions.** Policy layer hands adapters a `PermissionLevel`; Claude maps it to today's modes.
   `allowed_tools` stays Claude-only (D5); other adapters reject it with `AgentUnsupported`.
4. **Session → agent routing.** Session ids get an agent namespace in results (`agent` key added; ids unchanged for
   Claude). `list_cli_sessions` merges adapters; `send_to_session`/`get_reply` route by the session's agent. Default
   agent for `run_task`/`open_cli_window` = `claude`; new optional `agent=` argument.
   **Done without the result changes (2026-12-16, branch `feat/adapter-phase4`)**, snapshot byte-identical. Owner
   decisions of 12-16: Claude-only result keys ride in `extra` and the tool layer spreads them (option A); the `agent`
   key and `agent=` argument wait for a second adapter; `launch` moves separately; step 3 comes later (`run` still
   takes Claude's mode string). What was built and where it differs from the plan above:
   - `registry.for_session(id)` picks the adapter for a session (always Claude today); the tools call it, or
     `registry.get()` where there is no session yet. The launch side (`open_cli_window`, `suggest_window_setup`, the
     settings report) moved separately, see "Launch" below; `tools.py` no longer imports the Claude module.
   - `extra`: `Transcript`, `Delivery`, `Reply`, `TaskStatus`, `Close`, `Toolset` and `Health` got an `extra` dict
     (`Session` had one). The Claude adapter puts its **whole** native result there, not only the keys the common
     shape lacks, so the tools can return it with the keys in their old order; the common fields are the
     agent-independent view of the same values. A second adapter fills the common fields; the tools then add what its
     `extra` lacks (to be written with that adapter). `Session.extra` is spread, not nested under `agent_extra` (§2.1).
   - Methods the §2 Protocol didn't have, added to `ClaudeAdapter` (to be added to the Protocol with the conformance
     suite, step 5): `resolve` (id or prefix → session id), `sessions` (list_cli_sessions' rows, separate from
     `discover`, whose `open_only=True` result the window list needs as it is), `toolset`, `last_reply` (get_reply),
     `startup_prompt`, the message envelope (`message_problem`, `clean_label`, `envelope`, `recent_senders`),
     `registration` (the window's registry entry, which the close policy and the phone-approval checks read),
     `overview` (deck_status), `wait_task`, `task_meta`, `window`, `reply_progress` (the completion watch; returns a
     `ReplyProgress` and re-reads the transcript only when it grew) and `background_wait_max_s`.
     `TaskStatus.internal` marks the adapter's own helper tasks (hidden in deck_status).
   - `deliver` and `close` take an optional `target` Session: the window the person picked, so delivery reports the
     status they saw (`target_status_before`) and a ListAgents-fallback window without a session id can still be
     reached. `delivery.deliver(target, Message, wait)` returns a `Delivery`.
   - The adapter is still one Claude module; `grant_action`'s window check uses `resolve`/`registration` too.
   - Tests: `tests/test_adapter_routing.py` — patches on `claude.<name>` still reach each tool (a raising stub must
     surface), and the result keys of branches the snapshot doesn't see (ListAgents fallback rows, error texts, socket
     held / queued, helper delivery, busy window, get_reply without a transcript, deck rows for waiting / closed /
     no-transcript windows and running tasks, close refusal, task errors, watch events, self_check). Each commit's
     new tests also passed on the commit before it.
   **Launch (2026-12-16, branch `feat/adapter-launch`)**, snapshot byte-identical; owner decisions of 12-16 (selection
   card): the terminal code goes to `terminals.py`, `LaunchRequest` gets `sender` / `client` and an `extra` for
   Claude-only options, `permission` stays Claude's mode string until step 3.
   - `terminals.port(env, placement)` picks the terminal and refuses when no window can be opened; `Port.open(argv,
     cwd=, name=, session_id=)` is the `TerminalPort`: shell wrap, session environment, D-Bus activation, tab or window
     (decided from the terminal's state before activation), the Ptyxis tab count, the systemd scope (named after the
     session id, hence the extra `session_id` argument), tmux or Popen. It returns the terminal side of the launch
     (`adapter`, started `argv`, `terminal`, `as_tab`, `was_running`, `launch`, `layout`, `tmux_target`).
   - `ClaudeAdapter.launch(req, port)` chooses the session id and builds the claude command; `req.extra` carries
     `settings` (the checked profile, passed inline with `--settings`), `settings_profile` (its name, for the log) and
     `mcp_servers`; `req.remote_control=None` means the adapter's default. `Launch.argv` is the started command with the
     prompt, the settings and the MCP config file replaced (what the log records); `Launch.extra` has the port's
     result, `remote_control`, `sender`, `window_mcp`, `mcp_servers`. A `PermissionLevel` is refused until step 3.
   - The tool layer still checks the input, the folder policy and the name, logs, starts the completion watch, saves
     the opened-window record, waits for the window (`window()`) and builds the result in its old key order. Added to
     `ClaudeAdapter`: `open_window_names`, `recent_cwds`, `launch_settings` (self_check's config),
     `remote_control_registered`; the first answer comes from `await_reply(ReplyAnchor(typed=prompt))`.
   - Tests: `tests/test_adapter_launch.py` — the started command, its folder, the log entry and the result for 13 cases
     (plain, Remote Control + model + mode + sender, settings profile + MCP servers, shell wrap, custom terminal, tmux
     tab / window, Ptyxis tab / activated / activation failed, registered with and without the first answer, stopped on
     a startup question) against `tests/snapshots/launch.json`, recorded before the move; probe order; refused calls
     start and log nothing; patches on `claude.<name>` and `terminals.<name>` still reach the tools; `tools.py` has no
     `claude` import. Test patches of `Popen` moved from `tools.subprocess` to `terminals.subprocess` (the same module
     object, so nothing changed in what they stub).
5. **Conformance suite** (`fleetdeck.testing`) running against the Claude adapter with its fake environment.
6. **Codex adapter, read-only first** (only if D1 says go): `run`/`resume`/`read` + format guard. Later, as separate
   decisions: `launch` with an owned app-server for delivery, then the tmux fallback for its own windows behind
   `FLEETDECK_TMUX_DELIVERY=1` (off by default, D2).
7. **Entry points** (`fleetdeck.agents`) and third-party adapters; `self_check.agents` lists each adapter's
   capabilities, health and format status.

Steps 6–7 depend on D1: after step 1 the owner decides whether a Codex adapter is built (scope then per D4).
Previously open questions (non-Claude agents, tmux fallback scope, Gemini, `allowed_tools`, placement of the two new
tools) are decided in §0.
