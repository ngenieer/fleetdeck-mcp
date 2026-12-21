"""Is this fleetdeck server running inside a Claude Code session?

Registered with `claude mcp add`, Claude Code starts one fleetdeck server per session, as a child of that session.
A conversation in such a session could then call grant_action for a window — even for the very window it runs in, so
the window would ask for its own push or merge. grant_action refuses there (tools.grant_action, ROADMAP "Registered in
Claude Code").

How it is told, best effort (nothing here is an official interface):
- environment: Claude Code sets CLAUDECODE / CLAUDE_CODE_SESSION_ID / CLAUDE_CODE_ENTRYPOINT for the processes it
  starts — its Bash tool's commands and its MCP servers too (confirmed 2026-12-21, Claude Code 2.1.353, fleetdeck
  registered at user scope: self_check showed all three and ancestor:registered, the calling session known);
- ancestors: walking up the parent processes (/proc), an ancestor that has a Claude Code registry entry
  (~/.claude/sessions/<pid>.json, its sessionId) or whose executable is Claude Code itself.
Either sign is enough. Claude Desktop starts its servers with neither (observed 12-21: claude-desktop → disclaimer →
uv → python, no CLAUDE* variables).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

ENV_SIGNS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT")
_CLAUDE_EXE = re.compile(r"^(claude|\d+\.\d+\.\d+)$")  # native install: …/claude or …/versions/<x.y.z>
_JS_RUNTIMES = {"node", "nodejs", "bun"}  # npm / bun installs: counted only when the command line names claude
_MAX_DEPTH = 16


def _registry_dir() -> Path:
    return Path(os.environ.get("FLEETDECK_REGISTRY_DIR", Path.home() / ".claude/sessions"))


def _ppid(proc: Path, pid: int) -> int | None:
    try:
        stat = (proc / str(pid) / "stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def _is_claude(proc: Path, pid: int) -> bool:
    d = proc / str(pid)
    try:
        name = Path(os.readlink(d / "exe")).name.removesuffix(" (deleted)")
    except OSError:
        return False
    if _CLAUDE_EXE.match(name):
        return True
    if name in _JS_RUNTIMES:
        try:
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            return False
        return any(b"claude" in os.path.basename(a).lower() or b"claude-code" in a for a in argv[1:3])
    return False


def _registered_session(registry: Path, pid: int) -> str | None:
    try:
        d = json.loads((registry / f"{pid}.json").read_text())
    except (OSError, ValueError):
        return None
    sid = d.get("sessionId") if isinstance(d, dict) else None
    return str(sid).lower() if sid else None


def detect(env: dict | None = None, proc: Path | None = None, registry: Path | None = None,
           pid: int | None = None) -> dict | None:
    """None when no sign of Claude Code was found; else {"session_id": the calling session or None, "signs": [...]}.
    signs name what was found (env variable names, "ancestor:registered", "ancestor:claude"), never values."""
    env = os.environ if env is None else env
    proc = Path("/proc") if proc is None else proc
    registry = _registry_dir() if registry is None else registry
    signs = [k for k in ENV_SIGNS if env.get(k)]
    sid = (env.get("CLAUDE_CODE_SESSION_ID") or "").strip().lower() or None
    q = os.getpid() if pid is None else pid
    for _ in range(_MAX_DEPTH):
        q = _ppid(proc, q)
        if not q or q <= 1:
            break
        reg = _registered_session(registry, q)
        if reg:
            signs.append("ancestor:registered")
            sid = sid or reg
            break
        if _is_claude(proc, q):
            signs.append("ancestor:claude")
            break
    return {"session_id": sid, "signs": signs} if signs else None


def claude_code() -> dict | None:
    """detect() for this server process. Tests replace this (conftest)."""
    return detect()
