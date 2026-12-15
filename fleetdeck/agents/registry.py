"""Which agent adapters exist (docs/adapters.md §2, §7 step 2). Only Claude Code for now; entry points for
third-party adapters come in step 7."""

from __future__ import annotations

from . import base, claude

_ADAPTERS: dict[str, base.AgentAdapter] = {claude.ADAPTER.name: claude.ADAPTER}
DEFAULT = "claude"


def get(name: str = DEFAULT) -> base.AgentAdapter:
    """The adapter called `name`. Refuses an adapter whose interface version this host doesn't know."""
    a = _ADAPTERS.get(name)
    if a is None:
        raise ValueError(f"Unknown agent '{name}'. Known: {', '.join(sorted(_ADAPTERS))}")
    if a.interface_version != base.INTERFACE_VERSION:
        raise ValueError(f"Agent adapter '{name}' uses interface version {a.interface_version}; "
                         f"this fleetdeck knows version {base.INTERFACE_VERSION}")
    return a


def for_session(session_id: str | None) -> base.AgentAdapter:
    """The adapter that owns `session_id` (docs/adapters.md §7 step 4). Claude Code is the only adapter, so this is
    always it; session ids get an agent namespace when a second adapter arrives."""
    return get(DEFAULT)


def names() -> list[str]:
    return sorted(_ADAPTERS)
