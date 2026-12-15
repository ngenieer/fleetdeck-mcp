"""The transport-neutral delivery seam (docs/adapters.md §2.1, §3.2).

The tool layer sends messages to open windows and reports delivery health only through `deliver()` and `health()`
here; it never sees how a message travels. The adapter picks the transport (for Claude Code today: the inbox socket,
with a helper session as fallback) and returns a result whose meaning doesn't depend on it:

- `delivered`: the same body was confirmed in the receiving window's transcript (or queue).
- `stage`: `delivered` | `queued` (arrived, waiting behind the window's current work — it reaches the transcript as a
  message only when dequeued) | `held` (waiting for the user's approval in that window; not resent) | `not_seen`.
- `via`: the adapter's id of the path used (e.g. "socket", "helper", "socket→helper"), `fallback_reason`,
  `delivery_problem` and `delivery_note` when there is something to say.

An official session-to-session path would be one more transport inside the adapter; nothing here or in the tools
would change.
"""

from __future__ import annotations

from . import base, claude, registry

STAGES = ("delivered", "queued", "held", "not_seen")


def deliver(target: base.Session, message: base.Message, wait_seconds: int) -> base.Delivery:
    """Deliver `message` to the open window `target` (a Session from the adapter's window list, picked by a person),
    through the adapter that owns it. The adapter's own result keys are in `extra`. Raises ValueError when it can't be
    sent at all (e.g. the window can't be told apart, or FLEETDECK_DELIVERY forbids the only usable path)."""
    return registry.for_session(target.session_id).deliver(target.session_id, message, timeout=wait_seconds,
                                                          target=target)


def health() -> dict:
    """For self_check: {"mode", "status", "summary", "affects", <transport details>} — read-only."""
    return claude.delivery_health()


def mode() -> str:
    """FLEETDECK_DELIVERY as the adapter reads it: auto | direct | helper."""
    return claude._delivery_mode()
