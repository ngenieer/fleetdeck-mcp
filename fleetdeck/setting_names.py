"""The names of fleetdeck's environment variables, and a check for misspelled ones (self_check → config.unknown_names).

A misspelled name is silently ignored, and the feature it should turn on stays off. Only names leave this module, never
values."""

from __future__ import annotations

import difflib
import os
import re

from . import state

# Without the FLEETDECK_ prefix. tests/test_setting_names.py compares this with the code and the README's table.
KNOWN = (
    "ALLOWED_ROOTS", "ALLOW_BROAD_WRITE", "ALLOW_UNRESTRICTED_BASH", "APPROVAL_CONFIG", "APPROVAL_DESKTOP",
    "APPROVAL_TELEGRAM_CHAT_ID", "APPROVAL_TELEGRAM_TOKEN", "APPROVAL_TELEGRAM_USER_ID", "APPROVAL_WAIT", "CLAUDE_BIN",
    "CLOSE_SCOPE", "CONFIRM", "CONFIRM_TIMEOUT", "CWD", "DELIVERY", "DESKTOP_DIALOG", "GRANT_CONFIRM", "LOG_ARGS", "NOTIFY",
    "NOTIFY_INCLUDE_TEXT", "NOTIFY_MAX_WATCHES", "NOTIFY_TIMEOUT", "NO_FALLBACK", "NTFY_TOKEN", "NTFY_TOPIC", "NTFY_URL",
    "PLACEMENT", "PROJECTS_DIR", "PROTECTED_BRANCHES", "REGISTRY_DIR", "RELAY_KEY_FILE", "RELAY_TIMEOUT", "RELAY_URL",
    "REMOTE_CONTROL", "SEND_MODEL", "SESSION_SCOPE", "SETTINGS_PROFILES", "SHELL", "STATE", "TELEGRAM_CHAT_ID",
    "TELEGRAM_TOKEN", "TERMINAL", "TERMINAL_CMD", "TERMINAL_SCOPE", "WEBHOOK_TOKEN", "WEBHOOK_URL", "WINDOW_MCP",
)


def _closest(suffix: str, cutoff: float) -> str | None:
    hit = difflib.get_close_matches(suffix, KNOWN, 1, cutoff)
    return state.ENV_PREFIX + hit[0] if hit else None


def _meant(name: str) -> str | None:
    """The setting a variable with another prefix seems to stand for. Both halves must be close to the real ones, so that
    other programs' variables (FLEET_URL, TELEGRAM_TOKEN, …) aren't reported."""
    prefix = state.ENV_PREFIX.rstrip("_")
    norm = re.sub(r"[^A-Z0-9]", "_", name.upper())
    for known in KNOWN:
        if norm.replace("_", "") == prefix + known.replace("_", ""):  # FLEETDECKRELAY_URL, fleetdeck_relay_url
            return state.ENV_PREFIX + known
    for m in re.finditer("_", norm):
        head = norm[:m.start()].replace("_", "")
        if difflib.SequenceMatcher(None, head, prefix).ratio() >= 0.85 and (hit := _closest(norm[m.end():], 0.8)):
            return hit
    return None


def unknown(environ=os.environ) -> list[dict]:
    """[{"name", "similar"}] for every variable that looks meant for fleetdeck but isn't one of its settings. similar: the
    closest real name, or None."""
    out = []
    for name in sorted(environ):
        if name.startswith(state.LEGACY_ENV_PREFIX):  # an old name: what counts is its rest
            suffix = name[len(state.LEGACY_ENV_PREFIX):]
        elif name.startswith(state.ENV_PREFIX):
            suffix = name[len(state.ENV_PREFIX):]
            if state.LEGACY_ENV_PREFIX + suffix in state._LEGACY_ENV["used"]:
                continue  # our own copy of an old name, which is reported itself
        else:
            if similar := _meant(name):
                out.append({"name": name, "similar": similar})
            continue
        if suffix not in KNOWN:
            out.append({"name": name, "similar": _closest(suffix.upper(), 0.6)})
    return out


def note(entry: dict) -> str:
    return "not a fleetdeck setting, so it is ignored" + (f"; did you mean {entry['similar']}?" if entry["similar"] else "")
