"""Settings and process state shared by every layer (docs/adapters.md §3).

Every agent-independent setting read from the environment at import lives here (an agent adapter's own folders
live in that adapter, e.g. agents/claude.py), after the legacy CLAUDE_CLI_MCP_* names are copied to
FLEETDECK_* (which must happen before any setting is read). Other modules refer to these values as `state.NAME`, never
by copying them, so a value exists in one place only. Also: logging, the record of windows opened by fleetdeck, the
registry of running completion-notice watches, small text helpers, and the code fingerprint for self_check."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

# Environment variables are FLEETDECK_*. The old CLAUDE_CLI_MCP_* names still work for now: each is copied to its new
# name unless the new one is set (the new name wins). self_check warns about them.
ENV_PREFIX, LEGACY_ENV_PREFIX = "FLEETDECK_", "CLAUDE_" + "CLI_MCP_"


def _apply_legacy_env(environ=os.environ) -> dict:
    used, ignored = [], []
    for k in [k for k in environ if k.startswith(LEGACY_ENV_PREFIX)]:
        new = ENV_PREFIX + k[len(LEGACY_ENV_PREFIX):]
        if new in environ:
            ignored.append(k)
        else:
            environ[new] = environ[k]
            used.append(k)
    return {"used": sorted(used), "ignored": sorted(ignored)}


_LEGACY_ENV = _apply_legacy_env()


def _default_state_root() -> Path:
    """~/.local/state/fleetdeck; keeps using the pre-rename ~/.local/state/claude-cli-mcp if only that exists
    (so tasks and opened windows recorded before the rename stay visible)."""
    new, old = Path.home() / ".local/state/fleetdeck", Path.home() / ".local/state/claude-cli-mcp"
    return old if old.exists() and not new.exists() else new


STATE_DIR = Path(os.environ.get("FLEETDECK_STATE", _default_state_root())) / "tasks"
DEFAULT_CWD = os.environ.get("FLEETDECK_CWD", str(Path.home() / "Projects"))  # as configured; use _default_cwd()


def _default_cwd() -> str:
    """The default working folder: FLEETDECK_CWD (default ~/Projects) if it exists, else the home folder."""
    p = os.path.expanduser(DEFAULT_CWD)
    return p if os.path.isdir(p) else str(Path.home())


def _default_cwd_info() -> dict:
    used = _default_cwd()
    info = {"configured": DEFAULT_CWD, "used": used, "fallback": used != os.path.expanduser(DEFAULT_CWD)}
    if info["fallback"]:
        info["note"] = f"{DEFAULT_CWD} doesn't exist, so the home folder is used as the default working folder."
    return info


MAX_WAIT = 50  # keep below Desktop's tool-call timeout


def _log(event: str, **kw) -> None:
    """Log to stderr (Desktop keeps it in logs/mcp-server-<name in the client config>.log)."""
    print(f"[fleetdeck] {event} {json.dumps(kw, ensure_ascii=False, default=str)[:600]}",
          file=sys.stderr, flush=True)


_CONFIRM_MODE_AT_START = os.environ.get("FLEETDECK_CONFIRM", "auto")


# Claude Code's own folders (PROJECTS_DIR, DESKTOP_SESSIONS_DIR, CLI_REGISTRY_DIR) live in the Claude adapter,
# agents/claude.py (docs/adapters.md §3); they are read there at import, after _apply_legacy_env above has run.


# Model of the helper session that relays messages when the adapter's direct delivery path can't be used
# (agents/claude.py; FLEETDECK_DELIVERY)
SEND_MODEL = os.environ.get("FLEETDECK_SEND_MODEL", "haiku")


def _norm(t: str) -> str:
    return " ".join((t or "").split())


# A person confirms the receiving window (owner decision 12-10: avoid messages going to the wrong window when several are open).
# Confirmation methods in order of preference (FLEETDECK_CONFIRM=auto):
#  1) client selection form (elicitation form) — a dropdown inside the chat
#  2) desktop confirmation dialog (zenity, kdialog or yad: dialogs.py) — the server shows it directly. The model cannot click it.
#     (Claude Desktop, observed 12-10: no elicitation declared and no tool-approval prompt → this is the real confirmation step)
#  3) if neither is possible, don't send.
# With FLEETDECK_CONFIRM=client-approval, 2) is replaced by a target_label check + the client's approval UI (no guarantee of confirmation).
CONFIRM_MODE = os.environ.get("FLEETDECK_CONFIRM", "auto")
# How grant_action has the owner approve a grant (docs/grant-action.md G15/G16, docs/oob-approval.md D3): unset
# ("default") = out-of-band when the approval bot is configured, else off. off writes no grants — the owner approves
# pushes in the window's own prompt; out-of-band asks the owner's phone through the dedicated approval bot;
# client-approval relies on the client's tool-approval prompt, which a client in auto mode skips without the server
# knowing; elicitation requires a confirmation form through the client; auto uses the form when the client declares
# it, else client-approval.
GRANT_CONFIRM_MODES = ("off", "out-of-band", "client-approval", "auto", "elicitation")
GRANT_CONFIRM = os.environ.get("FLEETDECK_GRANT_CONFIRM", "default")
# Branches a merge into is asked in grant windows without a merge grant (docs/grant-action.md §12.4); comma-separated.
PROTECTED_BRANCHES = os.environ.get("FLEETDECK_PROTECTED_BRANCHES", "")


def _env_wait(name: str, default: int, hi: int) -> int:
    try:
        return max(0, min(hi, int(os.environ.get(name, default))))
    except ValueError:
        return default


# How long grant_action / close_cli_window(force) wait for the owner's phone answer before returning "pending_owner"
APPROVAL_WAIT = _env_wait("FLEETDECK_APPROVAL_WAIT", 45, 55)
NATIVE_TIMEOUT = int(os.environ.get("FLEETDECK_CONFIRM_TIMEOUT", "55"))  # keep below the client's tool timeout


OPENED_FILE = STATE_DIR.parent / "opened_windows.json"  # windows opened by open_cli_window → first instruction


def _opened_load() -> dict:
    try:
        return json.loads(OPENED_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _opened_save(sid: str, prompt: str, terminal: str | None = None, tmux_target: str | None = None,
                 settings_profile: str | None = None, name: str | None = None, cwd: str | None = None,
                 sender: dict | None = None) -> None:
    d = _opened_load()
    d[sid] = {"prompt": prompt[:4000], "at": datetime.now().isoformat(timespec="seconds"),
              **({"terminal": terminal} if terminal else {}), **({"tmux_target": tmux_target} if tmux_target else {}),
              **({"settings_profile": settings_profile} if settings_profile else {}),
              **({"name": name} if name else {}), **({"cwd": cwd} if cwd else {}),
              **({"sender": sender} if sender else {})}
    d = dict(sorted(d.items(), key=lambda kv: kv[1]["at"])[-200:])  # keep the latest 200 only
    OPENED_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OPENED_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    tmp.replace(OPENED_FILE)


def _deck_line(text: str | None, n: int = 120) -> str | None:
    for line in (text or "").splitlines():
        if line.strip():
            line = line.strip()
            return line if len(line) <= n else line[: n - 1] + "…"
    return None


_watch_lock = threading.Lock()
_watches: dict[str, dict] = {}  # watch key → {"source", "started"}
# window session id → one check per running window watch (notify._watch_window): returns True once the watched reply
# is done. The watch polls only every few seconds and then sends its notice, so it stays registered after the answer
# ends; close_cli_window asks these checks instead of trusting the registration alone.
_watch_checks: dict[str, list] = {}


def _window_watch_pending(sid: str) -> bool:
    """Whether a completion watch on window `sid` is still waiting for its answer. A watch that hasn't taken its first
    look yet (no check registered) counts as pending; a check that fails counts as pending too."""
    with _watch_lock:
        n_watches = sum(1 for k in _watches if k.startswith(("open:", "msg:")) and k.split(":")[1] == sid)
        checks = list(_watch_checks.get(sid, ()))
    if not n_watches:
        return False
    if len(checks) < n_watches:
        return True
    for done in checks:
        try:
            if not done():
                return True
        except Exception:  # noqa: BLE001 — can't tell: stay on the safe side
            return True
    return False


def _code_fingerprint() -> dict:
    """sha256 of the server's code as it is on disk now — every .py file of the fleetdeck package plus fleetdeck_mcp.py,
    in path order (one hash, so a change to any module counts) — and the git HEAD of the folder holding them (None
    outside a git checkout)."""
    pkg = Path(__file__).resolve().parent
    root = pkg.parent
    try:
        import hashlib
        h = hashlib.sha256()
        for f in sorted([*pkg.rglob("*.py"), *([root / "fleetdeck_mcp.py"] if (root / "fleetdeck_mcp.py").exists() else [])]):
            h.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes() + b"\0")
        sha = h.hexdigest()[:12]
    except OSError:
        sha = None
    commit = None
    if (root / ".git").exists():
        try:
            r = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                               timeout=5, stdin=subprocess.DEVNULL)
            commit = r.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"file_sha256": sha, "commit": commit}


_LOADED_CODE = {**_code_fingerprint(), "loaded_at": datetime.now().isoformat(timespec="seconds")}


def _code_freshness() -> dict:
    """Whether the code this server process runs is still the code on disk (e.g. after a git pull or merge, the MCP
    client must restart the server — observed 12-11: a Desktop server kept running pre-merge code for hours)."""
    now = _code_fingerprint()
    out = {"loaded_at": _LOADED_CODE["loaded_at"], "loaded_commit": _LOADED_CODE["commit"], "current_commit": now["commit"],
           "loaded_file_sha256": _LOADED_CODE["file_sha256"], "current_file_sha256": now["file_sha256"],
           "up_to_date": _LOADED_CODE["file_sha256"] == now["file_sha256"]}
    if not out["up_to_date"]:
        out["note"] = ("The server's code (the fleetdeck package or fleetdeck_mcp.py) changed on disk since this server "
                       "started; it is still running the old code. "
                       "Restart the MCP client (e.g. quit and reopen Claude Desktop) to load the new code.")
    return out


# Settings whose values must never appear in self_check (or logs): only whether they are set.
_SECRET_ENV = ("NTFY_TOPIC", "NTFY_TOKEN", "NTFY_URL", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "WEBHOOK_URL", "WEBHOOK_TOKEN")
# The approval bot's settings (docs/oob-approval.md): kept apart from the notification bot's
_APPROVAL_SECRET_ENV = ("APPROVAL_TELEGRAM_TOKEN", "APPROVAL_TELEGRAM_CHAT_ID", "APPROVAL_TELEGRAM_USER_ID")


def _env_source(suffix: str) -> str:
    """Where setting <suffix> came from: its FLEETDECK_* name, the old CLAUDE_CLI_MCP_* name (copied at startup), or default."""
    if LEGACY_ENV_PREFIX + suffix in _LEGACY_ENV["used"]:
        return LEGACY_ENV_PREFIX + suffix
    if ENV_PREFIX + suffix in os.environ:
        return ENV_PREFIX + suffix
    return "default"


def _setting(value, suffix: str) -> dict:
    return {"value": value, "from": _env_source(suffix)}
