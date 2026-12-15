"""The contract every out-of-band approval channel meets (docs/oob-approval.md §7b).

A channel shows a request to the owner somewhere the model can't answer (a phone message, a dialog on this screen)
and hands the owner's answer to the service's one decision path, `hub.decide(request_id, "approve"|"deny", via)`.
It never changes a request's state itself. The service knows only this interface; everything specific to a channel
(its API, its program, its settings) stays in the channel's own module.
"""

from __future__ import annotations

from typing import Callable, Protocol, runtime_checkable


class ChannelError(Exception):
    """A channel call failed. The message is only a kind ("http 409", "URLError", "api error") — never a URL or token."""


class Hub(Protocol):
    """What the service offers a channel (ApprovalService implements it)."""

    root: object
    clock: Callable[[], float]

    def decide(self, rid: str, action: str, via: str) -> tuple[str, dict | None]:
        """The one decision path: → (approved | denied | failed | already_decided, record)."""

    def expire_due(self) -> int:
        """Expire pending requests whose time is up (and tidy up every channel)."""

    def channel_lost(self, rid: str, name: str, reason: str) -> None:
        """This channel can no longer answer `rid`; the request expires if no other channel reached it."""

    def pending(self) -> list[dict]:
        """The pending request records."""

    def stopped(self) -> bool:
        """True once the service is stopping."""


@runtime_checkable
class ApprovalChannel(Protocol):
    """One out-of-band channel. Class attributes:
    name  — key in the record's "channels" / "reached" ("phone", "desktop"); also used in self_check
    via   — the record's "decided_via" when this channel's answer decides ("telegram", "desktop")
    where — how a decision here is described ("on the phone")
    label — how the channel is named in summaries ("phone", "desktop dialog")
    (and title, asked_where, ask_priority below)"""

    name: str
    via: str
    where: str
    label: str
    title: str          # "the approval bot" — in "neither … nor …"
    asked_where: str    # "on their phone" — in "The owner was asked … to approve"
    ask_priority: int   # lower is asked first

    @classmethod
    def describe(cls, env, ch: ApprovalChannel | None, report: dict) -> dict:
        """The channel's self_check section (also when it isn't set up: ch None). Never a secret or a variable's value."""

    @classmethod
    def from_settings(cls, env, given: dict, tuning: dict) -> tuple[ApprovalChannel | None, dict]:
        """Build the channel from its settings (or from what `given[name]` supplies: tests, explicit callers).
        → (channel or None when not set up, report for self_check — never a secret)."""

    def status(self) -> dict:
        """{"available": bool, "reason": str|None, ...runtime fields}. No network calls, no secrets."""

    def attach(self, hub: Hub) -> None:
        """Called once by the service before the first request."""

    def ask(self, rec: dict, nonce: str) -> tuple[bool, str]:
        """Show the request (same match code and text everywhere: approvals.render) and start receiving the answer
        (a poller, a watcher thread) that goes to hub.decide. → (reached, what happened: "sent", "shown", "off",
        "failed (…)", "unavailable (…)", "skipped (…)"). Must not raise for channel failures."""

    def withdraw(self, rid: str) -> None:
        """Take the question away now (the request was approved and its action is about to run). Idempotent."""

    def finish(self, rec: dict) -> None:
        """The request was decided or expired (maybe on another channel): show the final state or close what is
        open. Called for every channel, also for requests it never showed. Idempotent; must not raise."""

    def failing_since(self, t: float) -> bool:
        """Has this channel been unable to receive answers since time t? (an expiry then counts as channel_error)"""

    def stop(self) -> None:
        """End threads and close what is open (tests; the server just exits)."""
