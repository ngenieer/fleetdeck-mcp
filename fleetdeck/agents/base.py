"""The agent adapter interface (docs/adapters.md §2), interface version 1.

An adapter is anything that satisfies `AgentAdapter` (a `typing.Protocol`; nothing has to be inherited). The data
shapes are frozen dataclasses; times are UTC epoch seconds. Errors form one hierarchy under `AdapterError`, which is a
`ValueError` so the text MCP clients see stays the same as before the interface existed.

Step 2 of docs/adapters.md §7: the Claude Code adapter (`agents/claude.py`, `ClaudeAdapter`) implements this by
wrapping its existing functions. Permissions are still Claude's own mode strings here; the abstract `PermissionLevel`
is handed out by the policy layer only from step 3.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, Protocol, runtime_checkable

INTERFACE_VERSION = 1


class PermissionLevel(str, Enum):
    """What the policy layer will hand adapters from step 3 (§2.1). There is deliberately no "bypass all"."""
    READ_ONLY = "read_only"
    ASK = "ask"      # the agent asks a human for every change
    EDIT = "edit"    # file edits automatic, commands ask
    PLAN = "plan"


# ── data shapes (§2.1) ──────────────────────────────────────────────────────────────────────────────────────────────

SessionStatus = Literal["idle", "busy", "waiting", "unknown"]


@dataclass(frozen=True)
class Session:
    agent: str
    session_id: str | None          # None: an open window that couldn't be paired with a transcript
    name: str | None = None
    cwd: str | None = None
    open: bool = False
    status: SessionStatus = "unknown"
    waiting_for: str | None = None
    host: str | None = None         # the app the window runs in
    pid: int | None = None
    started_at: float | None = None
    last_activity: float | None = None
    last_prompt: str | None = None   # last instruction a person typed in the window
    last_received: str | None = None  # last message that came from another session
    extra: dict = field(default_factory=dict)  # adapter-specific, passed through under `agent_extra`


@dataclass(frozen=True)
class Message:
    body: str
    msg_id: str
    sender_name: str = "fleetdeck"
    reply_hint: bool = True


@dataclass(frozen=True)
class Item:
    role: Literal["user", "assistant", "peer", "tool"]
    text: str
    at: float | None = None


@dataclass(frozen=True)
class Transcript:
    session: Session
    items: list[Item]
    format_warning: str | None = None
    truncated: bool = False
    extra: dict = field(default_factory=dict)  # adapter-specific; the tool layer spreads it into the result (step 4)


@dataclass(frozen=True)
class Toolset:
    """Tools connected to a session, as its agent last recorded them (step 4, for cli_session_tools)."""
    session: Session
    names: list[str]                 # every tool name, e.g. "Bash", "mcp__server__tool"
    recorded_at: str | None = None
    failed: list = field(default_factory=list)   # servers that failed to connect (adapter's records)
    pending: list = field(default_factory=list)  # servers still connecting
    extra: dict = field(default_factory=dict)


DeliveryStage = Literal["delivered", "queued", "held", "not_seen"]


@dataclass(frozen=True)
class Delivery:
    delivered: bool | None          # None: couldn't be checked (no transcript to confirm against)
    stage: DeliveryStage
    via: str                         # adapter-defined path id, e.g. "socket", "helper", "socket→helper"
    fallback_reason: str | None = None
    confirm_ms: int | None = None
    held_for_approval: bool = False
    notes: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # adapter-specific; the tool layer spreads it into the result (step 4)


@dataclass(frozen=True)
class ReplyAnchor:
    body: str | None = None          # the peer message text …
    typed: str | None = None         # … or the prefix of an instruction a person typed
    since: float = 0.0
    # For a watch that must stay on one instruction however many similar ones follow (fleetdeck/relay.py). Without
    # `exact`, the last matching instruction is the one answered.
    exact: bool = False              # the first match since `since`, not the last
    record: str | None = None        # with exact: the transcript record found earlier (ReplyProgress.record)
    skip: tuple[str, ...] = ()       # with exact: records other watches already answer for


@dataclass(frozen=True)
class Reply:
    status: Literal["done", "still_working", "waiting_for_user", "waiting_for_background", "message_not_found"]
    text: str | None = None
    message_at: str | None = None
    ended_by: str | None = None
    waiting_for: str | None = None
    extra: dict = field(default_factory=dict)  # adapter-specific; the tool layer spreads it into the result (step 4)


@dataclass(frozen=True)
class ReplyProgress:
    """One look at how far a window has got answering (step 4, for the completion watch). Pass it back as `previous`
    on the next look: an adapter may then skip re-reading what hasn't changed (`token`)."""
    readable: bool                   # the session's transcript could be read (False: not written yet)
    found: bool = False              # the message / instruction being answered is in it
    done: bool = False               # the answer to it has ended
    ended_by: str | None = None      # turn_end | prompt_refused | interrupted | user_typed_next
    text: str | None = None          # the answer so far
    background: dict | None = None   # {"tasks", "since"}: the turn ended while background work it started still runs
    token: object = None
    record: str | None = None        # for an `exact` anchor: which transcript record is being answered


@dataclass(frozen=True)
class LaunchRequest:
    prompt: str
    cwd: str                         # resolved and policy-checked
    name: str
    permission: PermissionLevel | str | None = None
    model: str | None = None
    placement: str | None = None
    remote_control: bool | None = None  # None = the adapter's default (Claude: FLEETDECK_REMOTE_CONTROL)
    sender: str | None = None           # the first-prompt envelope's sender line: who sent it, which MCP client
    client: str | None = None
    extra: dict = field(default_factory=dict)  # adapter-specific options (Claude: settings, settings_profile, mcp_servers)


@dataclass(frozen=True)
class Launch:
    session_id: str                  # chosen by the adapter
    argv: list[str]                  # the command started, for logs: the prompt and settings replaced by placeholders
    terminal_adapter: str
    opened_as: str
    ignored: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # Claude: terminal (TerminalPort.open's result), remote_control, sender,
                                               # window_mcp, mcp_servers


@dataclass(frozen=True)
class Close:
    closed: bool
    method: str | None = None
    exit_ms: int | None = None
    transcript_kept: bool = True
    registry: str | None = None
    terminal: str | None = None
    resume: str | None = None
    extra: dict = field(default_factory=dict)  # adapter-specific; the tool layer spreads it into the result (step 4)


@dataclass(frozen=True)
class RunRequest:
    prompt: str
    cwd: str | None = None
    permission: PermissionLevel | str | None = None  # step 2: Claude's mode string; step 3: PermissionLevel
    allowed_tools: list[str] | None = None            # already policy-checked; Claude-only (D5)
    resume_session_id: str | None = None
    model: str | None = None


@dataclass(frozen=True)
class TaskHandle:
    task_id: str


@dataclass(frozen=True)
class TaskStatus:
    task_id: str
    status: Literal["running", "done", "failed", "cancelled", "lost"]
    result: str | None = None
    error: str | None = None
    session_id: str | None = None
    cost_usd: float | None = None
    duration_s: int | None = None
    internal: bool = False          # a task the adapter started for its own use (e.g. a delivery helper)
    extra: dict = field(default_factory=dict)  # adapter-specific; the tool layer spreads it into the result (step 4)


@dataclass(frozen=True)
class Health:
    status: Literal["ok", "degraded", "broken", "unknown"]
    parts: dict = field(default_factory=dict)  # adapter-specific detail for self_check
    extra: dict = field(default_factory=dict)  # adapter-specific; self_check spreads it into its result (step 4)


# ── capabilities (§2.2) ─────────────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Capabilities:
    discover_open: bool
    read: bool
    deliver: Literal["none", "native", "tmux"]
    deliver_confirmed: bool
    await_reply: bool
    launch: bool
    close: bool
    run: bool
    resume: bool
    permission_levels: frozenset[PermissionLevel]
    remote_control: bool
    formats: dict[str, str] = field(default_factory=dict)  # e.g. {"transcript": "private"}


# ── errors (§2.3) ───────────────────────────────────────────────────────────────────────────────────────────────────

class AdapterError(ValueError):
    """Base of every adapter error. A ValueError, so tools keep raising the same text as before."""


class AgentUnsupported(AdapterError):
    def __init__(self, agent: str, capability: str):
        self.agent, self.capability = agent, capability
        super().__init__(f"The {agent} agent can't do this: {capability}")


class SessionNotFound(AdapterError):
    """Unknown session (not on disk, not open). The message is the adapter's usual text."""


class SessionNotReady(AdapterError):
    """Open but not readable yet (no transcript). Callers wait or report still_working, not an error to the user."""


class FormatChanged(AdapterError):
    """A private format no longer matches what the adapter knows."""


class PolicyRefused(AdapterError):
    """Raised only by the policy layer."""


class DeliveryUnsafe(AdapterError):
    """Not delivered and nothing typed, e.g. the receiving pane shows a permission dialog."""


class AgentError(AdapterError):
    """The agent's CLI failed; carries the tail of its error output."""


# ── the interface (§2) ──────────────────────────────────────────────────────────────────────────────────────────────

class TerminalPort(Protocol):
    """What an adapter may ask of the terminal layer: open this argv in a window named X in folder Y."""
    def open(self, argv: list[str], *, cwd: str, name: str, session_id: str) -> dict: ...


@runtime_checkable
class AgentAdapter(Protocol):
    name: str
    interface_version: int

    def capabilities(self) -> Capabilities: ...
    def discover(self, *, open_only: bool, limit: int) -> list[Session]: ...
    def read(self, session_id: str, *, last: int, include_tools: bool) -> Transcript: ...
    def deliver(self, session_id: str, message: Message, *, timeout: float) -> Delivery: ...
    def await_reply(self, session_id: str, anchor: ReplyAnchor, *, timeout: float) -> Reply: ...
    def launch(self, req: LaunchRequest, terminal: TerminalPort) -> Launch: ...
    def run(self, req: RunRequest) -> TaskHandle: ...
    def task_status(self, handle: TaskHandle) -> TaskStatus: ...
    def cancel(self, handle: TaskHandle) -> TaskStatus: ...
    def close(self, session_id: str, *, force: bool) -> Close: ...
    def health(self) -> Health: ...
