"""Out-of-band approval channels (docs/oob-approval.md §7b) and THE place where they are registered.

To add a channel: write `fleetdeck/approval_channels/<name>.py` with a class meeting `base.ApprovalChannel`, and add
the class to `REGISTRY` below. Nothing else changes: the service, the tools and self_check read the channels from
here. `tests/test_approval_channels.py` runs the shared contract tests over every registered channel.
"""

from __future__ import annotations

import os

from fleetdeck import approvals as _core  # noqa: F401 — import the core first (the channel modules use it)
from fleetdeck.approval_channels.base import ApprovalChannel, ChannelError, Hub
from fleetdeck.approval_channels.desktop import DesktopChannel
from fleetdeck.approval_channels.telegram import TelegramChannel

# Registration point. Order = the order in reports and messages; requests are shown by `ask_priority`.
REGISTRY: list[type] = [TelegramChannel, DesktopChannel]


def names() -> list[str]:
    return [c.name for c in REGISTRY]


def where(via: str | None) -> str:
    """'on the phone' for decided_via 'telegram', … ('' if unknown)."""
    return next((c.where for c in REGISTRY if c.via == via), "")


def label(name: str) -> str:
    return next((c.label for c in REGISTRY if c.name == name), name)


def describe(env=os.environ, given: dict | None = None, svc=None) -> dict:
    """{name: the channel's self_check section} for every registered channel (the running service's channel
    objects when there is one, so runtime fields such as the poller are current)."""
    built, reports = build(env, given)
    by_name = {c.name: c for c in built}
    out = {}
    for cls in REGISTRY:
        ch = (svc.channel(cls.name) if svc is not None else None) or by_name.get(cls.name)
        out[cls.name] = cls.describe(env, ch, reports[cls.name])
    return out


def build(env=os.environ, given: dict | None = None, tuning: dict | None = None) -> tuple[list, dict]:
    """The channels that are set up, from their settings (or from `given`, keyed by channel name).
    → (channel objects in REGISTRY order, {name: report for self_check})."""
    given, tuning = given or {}, tuning or {}
    out, reports = [], {}
    for cls in REGISTRY:
        ch, rep = cls.from_settings(env, given, tuning)
        reports[cls.name] = rep
        if ch is not None:
            out.append(ch)
    return out, reports


__all__ = ["REGISTRY", "ApprovalChannel", "ChannelError", "DesktopChannel", "Hub", "TelegramChannel", "build",
           "describe", "label", "names", "where"]
