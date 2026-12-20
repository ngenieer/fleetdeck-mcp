"""Approval audit record (ROADMAP §9): an append-only JSONL history of the owner approvals fleetdeck asks for.

What is recorded, one JSON object per line in `<state>/audit/approvals.jsonl` (folder 0700, file 0600):
- `requested`: grant_action or close_cli_window(force=true) asked the owner (request id, kind, action, target window,
  the requesting conversation's sender label, the channels reached);
- `decided`: the request's outcome (approved / denied / timeout / expired / approved_not_done) and the channel that
  decided it (phone, desktop, client-approval, elicitation), or why it ended without an answer (restart, replaced,
  channel_error, window_closed);
- `grant_used` / `grant_denied`: the grant hook allowed a command with a grant, or denied one in a grant window;
  `grant_unused`: an approved grant ran out without being used.

Never recorded: tokens, chat ids, remote URLs, match codes, nonces, the request's message text or a window's
instructions. Every entry goes through a whitelist of fields (`_clean`).

Size limit: when the file passes MAX_BYTES it is renamed to `approvals.jsonl.1` (replacing the older one), so at most
two files (≈ 2 × MAX_BYTES) are kept; `recent()` reads both.

Standard library only and nothing from the rest of the package: the grant hook (fleetdeck/grants.py) writes here too,
and it must start fast and work without the server's settings. Writing never raises: an audit failure must not
change an approval's outcome (it is logged to stderr instead).
"""

from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

FILE = "approvals.jsonl"
MAX_BYTES = 256 * 1024
EVENTS = ("requested", "decided", "grant_used", "grant_denied", "grant_unused")
# Top-level fields an entry may carry, and the fields allowed inside its nested objects. Anything else is dropped.
_FIELDS = ("event", "request_id", "kind", "action", "window", "sender", "channels", "channel", "outcome", "reason",
           "grant_id", "target")
_WINDOW = ("session_id", "window_name", "cwd")
_SENDER = ("sender", "client")
_TARGET = ("remote", "branch", "source", "into")
_TEXT_MAX = 200


def audit_dir(root) -> Path:
    return Path(root) / "audit"


def path(root) -> Path:
    return audit_dir(root) / FILE


def _text(v) -> str | None:
    if v is None:
        return None
    t = " ".join("".join(ch if ch.isprintable() else " " for ch in str(v)).split())
    return t[:_TEXT_MAX] or None


def _sub(d, keys) -> dict | None:
    if not isinstance(d, dict):
        return None
    out = {k: _text(d.get(k)) for k in keys if d.get(k) not in (None, "")}
    return out or None


def _clean(entry: dict) -> dict:
    out: dict = {}
    for k in _FIELDS:
        v = entry.get(k)
        if v in (None, "", [], {}):
            continue
        if k == "window":
            v = _sub(v, _WINDOW)
        elif k == "sender":
            v = _sub(v, _SENDER)
        elif k == "target":
            v = _sub(v, _TARGET)
        elif k == "channels":
            v = [t for c in v if (t := _text(c))] if isinstance(v, (list, tuple)) else None
        else:
            v = _text(v)
        if v:
            out[k] = v
    return out


def append(root, entry: dict, now: float | None = None) -> bool:
    """Append one entry (whitelisted fields only). → True when written; never raises."""
    if entry.get("event") not in EVENTS:
        return False
    t = time.time() if now is None else now
    line = {"at": datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds"), "ts": round(t, 3),
            **_clean(entry)}
    try:
        d = audit_dir(root)
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = os.open(d / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)  # several servers and hooks may share the state folder
            p = d / FILE
            try:
                if p.stat().st_size > MAX_BYTES:
                    os.replace(p, d / (FILE + ".1"))
            except FileNotFoundError:
                pass
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, (json.dumps(line, ensure_ascii=False) + "\n").encode())
            finally:
                os.close(fd)
        finally:
            os.close(lock)
        return True
    except OSError as e:
        print(f"[fleetdeck] audit_write_failed {json.dumps({'error': type(e).__name__})}", file=sys.stderr, flush=True)
        return False


def recent(root, n: int = 5) -> list[dict]:
    """The last n entries, oldest first (reads the rotated file too when the current one has fewer)."""
    out: list[dict] = []
    for p in (audit_dir(root) / (FILE + ".1"), path(root)):
        try:
            lines = p.read_text().splitlines()
        except OSError:
            continue
        for ln in lines:
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if isinstance(e, dict):
                out.append(e)
    return out[-n:] if n > 0 else []


def window_fields(window: dict | None) -> dict:
    """{session_id, window_name, cwd} from an approval request's window record."""
    w = window or {}
    return {"session_id": w.get("session_id"), "window_name": w.get("name") or w.get("window_name"), "cwd": w.get("cwd")}


def target_fields(params: dict | None) -> dict:
    """{remote, branch} or {source, into} — names only, never the remote URL or a commit."""
    p = params or {}
    return {k: p.get(k) for k in _TARGET if p.get(k)}
