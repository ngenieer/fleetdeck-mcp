"""The policy layer: the only place that decides what is allowed (docs/adapters.md §1).

Allowed working folders, the permission-mode ceiling, allowed_tools rules (Claude rule syntax — Claude-only, D5),
human confirmation (desktop dialogs, client selection forms) and which windows may be closed."""

from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

from . import dialogs, state
from .mcp_compat import Context, can_send_request

# bypassPermissions is left out on purpose: in non-interactive mode it would open every tool without approval.
ALLOWED_MODES = {"acceptEdits", "auto", "manual", "dontAsk", "plan"}


# ---------------------------------------------------------------------------
# Security policy: where tasks may run, and which allowed_tools rules a client may grant.
# Environment variables are read on every call, so changing them needs no code change (only a server restart).
# ---------------------------------------------------------------------------

def _allowed_roots() -> list[Path]:
    """Folders tasks and windows may run in: FLEETDECK_ALLOWED_ROOTS (os.pathsep-separated), default: home."""
    raw = os.environ.get("FLEETDECK_ALLOWED_ROOTS", "")
    roots = [Path(os.path.expanduser(x.strip())).resolve() for x in raw.split(os.pathsep) if x.strip()]
    return roots or [Path.home().resolve()]


def _check_cwd(cwd: str | None) -> Path:
    """Validate a working folder for run_task and open_cli_window.
    The path is fully resolved first (symlinks followed, '..' collapsed), so a symlink or '..' inside an allowed
    root that points outside it is refused. Returns the resolved path."""
    raw = os.path.expanduser(cwd or state._default_cwd())
    p = Path(raw).resolve()
    if not p.is_dir():
        raise ValueError(f"Working folder does not exist or is not a directory: {raw}")
    roots = _allowed_roots()
    if not any(p == r or r in p.parents for r in roots):
        via = f" (given as {raw!r}, which resolves through a symlink or '..')" if str(p) != os.path.abspath(raw) else ""
        raise ValueError(
            f"Working folder {p}{via} is outside the allowed roots: {', '.join(map(str, roots))}. "
            "Tasks and windows may only run inside these folders. To allow other folders, set "
            "FLEETDECK_ALLOWED_ROOTS to a list of folders separated by "
            f"{os.pathsep!r} in the server's environment (default: your home folder).")
    return p


# Which sessions the reading/listing tools may see (FLEETDECK_SESSION_SCOPE): "all" (default — every session on the
# machine, as before) or "allowed_roots" (only sessions whose working folder resolves inside the allowed roots).
SESSION_SCOPES = ("all", "allowed_roots")


def _session_scope() -> str:
    """FLEETDECK_SESSION_SCOPE. An unknown value counts as "allowed_roots": a typo must not widen what can be read."""
    v = os.environ.get("FLEETDECK_SESSION_SCOPE", "all").strip().lower() or "all"
    return v if v in SESSION_SCOPES else "allowed_roots"


def _in_allowed_roots(cwd: str | None) -> bool:
    """Whether folder `cwd` (as a session recorded it; '~' allowed) resolves inside an allowed root. An unknown
    folder (None/empty) is outside."""
    if not cwd:
        return False
    try:
        p = Path(os.path.expanduser(cwd)).resolve()
    except (OSError, RuntimeError):
        return False
    return any(p == r or r in p.parents for r in _allowed_roots())


def _session_in_scope(cwd: str | None) -> bool:
    return _session_scope() == "all" or _in_allowed_roots(cwd)


def _session_scope_error(session_id: str | None) -> str:
    """The refusal for a session outside the scope. The session's folder is not named (it is what the scope hides)."""
    sid = (session_id or "?")[:8]
    return (f"Session {sid}… is outside the session scope: its working folder is not inside the allowed roots "
            "(FLEETDECK_SESSION_SCOPE=allowed_roots on this server, so sessions elsewhere can't be read, messaged or "
            "resumed). Pick a session from list_cli_sessions or deck_status.")


# What the server log keeps of each tool call's arguments (FLEETDECK_LOG_ARGS): "redact" (default — long text
# arguments such as prompts and messages are replaced by their length and a short hash), "full" (the raw arguments;
# only when set explicitly — the default until 12-20) or "off" (only the argument names).
LOG_ARGS_MODES = ("full", "redact", "off")
_REDACT_KEYS = {"prompt", "message", "watch_id"}  # always reduced in "redact" mode, whatever their length
_REDACT_MIN_CHARS = 120               # any other string argument this long is reduced too


def _log_args_mode() -> str:
    """FLEETDECK_LOG_ARGS. An unknown value counts as "redact": a typo must not put prompts in the log."""
    v = os.environ.get("FLEETDECK_LOG_ARGS", "redact").strip().lower() or "redact"
    return v if v in LOG_ARGS_MODES else "redact"


def _redact_text(s: str) -> str:
    import hashlib
    return f"<redacted: {len(s)} chars, sha256 {hashlib.sha256(s.encode('utf-8', 'replace')).hexdigest()[:12]}>"


def _redact_value(v, key: str | None = None):
    if isinstance(v, str):
        return _redact_text(v) if (key in _REDACT_KEYS or len(v) >= _REDACT_MIN_CHARS) else v
    if isinstance(v, dict):
        return {k: _redact_value(x, k) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_redact_value(x) for x in v]
    return v


def _logged_args(arguments) -> dict:
    """The fields of the "call" log line for these tool arguments, per FLEETDECK_LOG_ARGS."""
    mode = _log_args_mode()
    if mode == "full":
        return {"args": arguments}
    if mode == "off":
        return {"arg_names": sorted(arguments) if isinstance(arguments, dict) else []}
    return {"args": _redact_value(arguments)}


# Shells and interpreters: a Bash rule that is just one of these (optionally with an "execute this string" flag
# such as -c / -e) lets the agent run any command or code — as broad as an unrestricted Bash rule.
# "bash scripts/build.sh:*" or "python -m pytest:*" name a fixed script/module and stay allowed.
_SHELL_RUNNERS = {
    "sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh", "busybox",
    "python", "python3", "python2", "node", "nodejs", "deno", "bun", "perl", "ruby", "php", "lua", "osascript",
    "npx", "uvx", "pipx",
}
# Wrappers run whatever command follows them (sudo -u root …, env FOO=1 …, timeout 10 …, xargs …), so any
# wildcard in a rule starting with one of these opens every command. An exact rule without a wildcard is allowed.
_WRAPPERS = {
    "env", "sudo", "doas", "su", "pkexec", "runuser", "xargs", "eval", "exec", "command", "builtin",
    "nohup", "timeout", "nice", "ionice", "setsid", "stdbuf", "script", "watch", "flock", "systemd-run",
    "chroot", "unshare", "nsenter", "firejail", "time", "strace", "ltrace", "parallel",
}
_EXEC_FLAGS = re.compile(r"^-{1,2}[a-z]*[ce][a-z]*$|^--(command|eval|exec)$", re.I)
_WRITE_TOOLS = {"edit", "write", "multiedit", "notebookedit"}
_RULE_RE = re.compile(r"^([A-Za-z0-9_*.-]+)(?:\((.*)\))?$", re.S)


def _split_rules(items: list[str]) -> list[str]:
    """--allowedTools also splits each argument on commas/whitespace outside parentheses: check every piece."""
    out: list[str] = []
    for item in items:
        depth, cur = 0, ""
        for ch in str(item):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            if depth == 0 and (ch == "," or ch.isspace()):
                if cur:
                    out.append(cur)
                cur = ""
            else:
                cur += ch
        if cur:
            out.append(cur)
    return out


def _bash_rule_problem(spec: str | None) -> str | None:
    if spec is None:
        return "a Bash rule with no command pattern allows every shell command"
    pat = spec.strip()
    pat = pat[:-2] if pat.endswith(":*") else pat  # legacy prefix syntax "cmd:*"
    words = pat.split()
    if not words or all(set(w) <= set("*:") for w in words):
        return "a Bash rule whose pattern is only wildcards allows every shell command"
    if words[0].startswith("*"):
        return "a Bash rule starting with a wildcard matches any command"
    first = words[0].rstrip("*").rsplit("/", 1)[-1].lower()
    rest = [w for w in words[1:] if w not in ("*",)]
    if first in _WRAPPERS and "*" in spec:
        return (f"'{words[0]}' runs whatever command follows it, so a wildcard here allows every command")
    if first in _SHELL_RUNNERS and all(_EXEC_FLAGS.match(w) for w in rest):
        return (f"'{words[0]}' runs arbitrary commands or code, so this rule is as broad as an unrestricted Bash rule")
    return None


def _write_rule_problem(tool: str, spec: str | None) -> str | None:
    if spec is None:
        return None  # bare Edit/Write: Claude Code's own working-directory scoping applies (documented usage)
    pat = spec.strip().rstrip("/")
    if pat in ("", "*", "**", "/", "//", "/*", "/**", "//*", "//**", "~", "~/*", "~/**"):
        return (f"{tool}({spec}) allows writing anywhere on the filesystem or anywhere in the home folder "
                "(shell startup files, SSH keys, other projects)")
    return None


def _check_allowed_tools(items: list[str] | None) -> list[str]:
    """Refuse allowed_tools rules broader than the server policy. Returns the original list unchanged when allowed."""
    if not items:
        return items or []
    problems: list[str] = []
    allow_bash = os.environ.get("FLEETDECK_ALLOW_UNRESTRICTED_BASH") == "1"
    allow_write = os.environ.get("FLEETDECK_ALLOW_BROAD_WRITE") == "1"
    for rule in _split_rules(items):
        m = _RULE_RE.match(rule)
        if not m:
            problems.append(f"{rule!r}: not a recognizable permission rule")
            continue
        tool, spec = m.group(1), m.group(2)
        low = tool.lower()
        if "*" in tool:
            if not allow_bash:
                problems.append(f"{rule!r}: a wildcard tool name can match Bash and every other tool "
                                "[allow with FLEETDECK_ALLOW_UNRESTRICTED_BASH=1]")
        elif low == "bash":
            why = _bash_rule_problem(spec)
            if why and not allow_bash:
                problems.append(f"{rule!r}: {why} [allow with FLEETDECK_ALLOW_UNRESTRICTED_BASH=1]")
        elif low in _WRITE_TOOLS:
            why = _write_rule_problem(tool, spec)
            if why and not allow_write:
                problems.append(f"{rule!r}: {why} [allow with FLEETDECK_ALLOW_BROAD_WRITE=1]")
    if problems:
        raise ValueError(
            "allowed_tools refused by this server's policy:\n- " + "\n- ".join(problems) +
            "\nUse narrower rules instead, e.g. \"Bash(git log:*)\", \"Bash(npm test)\", \"Edit(src/**)\". "
            "The server operator can lift a restriction by setting the named environment variable to 1 "
            "in the server's environment (e.g. the \"env\" block of the MCP client config) and restarting it.")
    return items


# ---------------------------------------------------------------------------
# Settings profiles for open_cli_window: named Claude Code settings the server's user wrote in advance
# (docs/delegation-and-permissions.md). A caller only picks a name; it can never pass settings of its own.
# ---------------------------------------------------------------------------

_PROFILE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_PROFILE_MAX_BYTES = 64 * 1024
# Only these keys may appear. Everything else (env, apiKeyHelper, additionalDirectories, statusLine, MCP and plugin
# settings, skipDangerousModePermissionPrompt, …) is refused: an allowlist, so unknown keys can't widen a window.
_PROFILE_KEYS = {"hooks", "permissions", "fleetdeck", "mcp_servers"}
# "mcp_servers" is fleetdeck's, like "fleetdeck": the MCP servers a window opened with this profile gets, in .mcp.json's
# mcpServers shape. fleetdeck removes it from the settings and hands it to the window with --mcp-config (written to a
# 0600 file) next to --strict-mcp-config, so the window loads these servers and no .mcp.json / pre-approval it finds
# (docs/delegation-and-permissions.md "MCP servers in fleetdeck windows").
_FLEETDECK_ONLY_KEYS = {"fleetdeck", "mcp_servers"}
_MCP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MCP_MAX_SERVERS = 20
_MCP_STDIO_KEYS = {"type", "command", "args", "env"}
_MCP_REMOTE_KEYS = {"type", "url", "headers"}
_PROFILE_PERMISSION_KEYS = {"allow", "ask", "deny", "defaultMode"}
# "fleetdeck" holds fleetdeck's own notes about the profile and is removed before the settings reach Claude Code.
# Its only key, test_profile: true, marks a profile made for testing hook behavior: such a profile may have
# PreToolUse hooks without "onFailure": "block" (see _pretooluse_problems).
_PROFILE_META_KEYS = {"test_profile", "grant_hook"}
# "grant_hook": true marks a grant profile (docs/grant-action.md §6): windows opened with it can receive grant_action
# grants, so it must run the fleetdeck-grant-hook program on Bash calls and must not ask for git push by rule (an ask
# rule wins over the hook's allow — check T5).


def _settings_profiles_dir() -> Path:
    """FLEETDECK_SETTINGS_PROFILES, default ~/.config/fleetdeck/settings-profiles. Read on every call."""
    raw = os.environ.get("FLEETDECK_SETTINGS_PROFILES", "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".config/fleetdeck/settings-profiles"


def _owner_only_problem(p: Path) -> str | None:
    """The profile (and its folder) must belong to this user and not be writable by group/others, so only the
    user can add or change what a window may do."""
    try:
        st = p.stat()
    except OSError as e:
        return f"can't read {p}: {e.strerror}"
    if st.st_uid != os.getuid():
        return f"{p} is not owned by this user"
    if st.st_mode & 0o022:
        return f"{p} is writable by group or others (chmod go-w)"
    return None


def _pretooluse_problems(entries, *, test: bool) -> list[str]:
    """A PreToolUse hook can return allow/ask/deny. Claude Code lets the tool call go ahead when such a hook fails
    (non-zero exit other than 2) or times out — fail-open, confirmed in check 2. So every PreToolUse hook must say
    "onFailure": "block", unless the profile is marked as a test profile."""
    if entries is None:
        return []
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        return ["hooks.PreToolUse must be a list of objects"]
    problems: list[str] = []
    for i, entry in enumerate(entries):
        handlers = entry.get("hooks")
        if not isinstance(handlers, list) or not all(isinstance(h, dict) for h in handlers):
            problems.append(f"hooks.PreToolUse[{i}].hooks must be a list of objects")
            continue
        for j, h in enumerate(handlers):
            if h.get("onFailure") != "block" and not test:
                problems.append(f"hooks.PreToolUse[{i}].hooks[{j}] has no \"onFailure\": \"block\" — a PreToolUse hook "
                                "that fails or times out would let the tool call through (mark test profiles with "
                                "\"fleetdeck\": {\"test_profile\": true})")
    return problems


def _matcher_covers_bash(m) -> bool:
    if m in (None, "", "*"):
        return True
    try:
        return bool(re.fullmatch(str(m), "Bash"))
    except re.error:
        return False


def _is_grant_hook_command(cmd) -> bool:
    try:
        first = shlex.split(str(cmd))[0]
    except (ValueError, IndexError):
        return False
    return os.path.basename(first) == "fleetdeck-grant-hook"


def _rule_may_cover_git_push(rule: str) -> bool:
    """Could this permission rule apply to `git push <remote> <branch>`? Errs on the side of yes."""
    m = _RULE_RE.match(rule.strip())
    if not m:
        return False
    tool, spec = m.group(1), m.group(2)
    if tool == "*" or (tool.endswith("*") and "bash".startswith(tool[:-1].lower())):
        return True
    if tool.lower() != "bash":
        return False
    if spec is None:
        return True
    pat = spec.strip()
    pat = pat[:-2] + " *" if pat.endswith(":*") else pat
    regex = "^" + re.escape(pat).replace(r"\*", ".*") + "$"
    return any(re.match(regex, c) for c in ("git push origin main", "git push", "git push -u origin main"))


def _grant_profile_problems(data: dict, meta: dict) -> list[str]:
    problems = []
    if meta.get("test_profile") is True:
        problems.append("a grant profile can't also be a test profile")
    entries = (data.get("hooks") or {}).get("PreToolUse") if isinstance(data.get("hooks"), dict) else None
    found = False
    for e in entries if isinstance(entries, list) else []:
        if isinstance(e, dict) and _matcher_covers_bash(e.get("matcher")):
            for h in e.get("hooks") if isinstance(e.get("hooks"), list) else []:
                if isinstance(h, dict) and _is_grant_hook_command(h.get("command")) and h.get("onFailure") == "block":
                    found = True
    if not found:
        problems.append("a grant profile needs a PreToolUse hook for Bash that runs fleetdeck-grant-hook "
                        "with \"onFailure\": \"block\"")
    perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
    asks = perms.get("ask") if isinstance(perms.get("ask"), list) else []
    for r in asks:
        if isinstance(r, str) and _rule_may_cover_git_push(r):
            problems.append(f"permissions.ask {r!r} covers git push: an ask rule wins over the grant hook's allow "
                            "(check T5), so grants would never take effect")
    return problems


def _profile_meta(name: str) -> dict:
    """The profile's "fleetdeck" block (removed from what goes to Claude Code); {} if unreadable."""
    try:
        data = json.loads((_settings_profiles_dir() / f"{name}.json").read_text())
    except (OSError, ValueError):
        return {}
    meta = data.get("fleetdeck") if isinstance(data, dict) else None
    return meta if isinstance(meta, dict) else {}


def _grant_profile_refusal(name: str | None) -> str | None:
    """Why a window opened with settings profile `name` can't receive grants; None if it can."""
    if not name:
        return "the window was opened without a settings profile, so it has no grant hook"
    try:
        _load_settings_profile(name)
    except ValueError as e:
        return f"its settings profile can't be used now: {e}"
    if _profile_meta(name).get("grant_hook") is not True:
        return f"its settings profile {name!r} isn't a grant profile (\"fleetdeck\": {{\"grant_hook\": true}})"
    return None


def _settings_profile_problems(data) -> list[str]:
    """Why a settings profile can't be used; empty when it's acceptable."""
    if not isinstance(data, dict):
        return ["the file must hold a JSON object"]
    problems = [f"key {k!r} is not allowed (allowed: {', '.join(sorted(_PROFILE_KEYS))})"
                for k in data if k not in _PROFILE_KEYS]
    meta = data.get("fleetdeck", {})
    if not isinstance(meta, dict):
        problems.append("'fleetdeck' must be an object")
        meta = {}
    problems += [f"fleetdeck.{k} is not allowed (allowed: {', '.join(sorted(_PROFILE_META_KEYS))})"
                 for k in meta if k not in _PROFILE_META_KEYS]
    for k in ("test_profile", "grant_hook"):
        if k in meta and not isinstance(meta[k], bool):
            problems.append(f"fleetdeck.{k} must be true or false")
    if meta.get("grant_hook") is True:
        problems += _grant_profile_problems(data, meta)
    if "mcp_servers" in data:
        problems += _mcp_servers_problems(data["mcp_servers"])
    hooks = data.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        problems.append("'hooks' must be an object")
    elif hooks:
        problems += _pretooluse_problems(hooks.get("PreToolUse"), test=meta.get("test_profile") is True)
    perms = data.get("permissions")
    if perms is None:
        return problems
    if not isinstance(perms, dict):
        return problems + ["'permissions' must be an object"]
    problems += [f"permissions.{k} is not allowed (allowed: {', '.join(sorted(_PROFILE_PERMISSION_KEYS))})"
                 for k in perms if k not in _PROFILE_PERMISSION_KEYS]
    mode = perms.get("defaultMode")
    if mode is not None and mode not in ALLOWED_MODES:
        problems.append(f"permissions.defaultMode {mode!r} is not allowed (allowed: {', '.join(sorted(ALLOWED_MODES))}; "
                        "modes that skip permission checks are never accepted)")
    for k in ("allow", "ask", "deny"):
        v = perms.get(k)
        if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            problems.append(f"permissions.{k} must be a list of strings")
    allow = perms.get("allow")
    if isinstance(allow, list) and all(isinstance(x, str) for x in allow):
        try:
            _check_allowed_tools(allow)  # the same limits as run_task's allowed_tools, with the same env lifts
        except ValueError as e:
            problems += ["permissions.allow: " + line[2:] for line in str(e).splitlines() if line.startswith("- ")]
    return problems


def _str_map(v) -> bool:
    return isinstance(v, dict) and all(isinstance(k, str) and isinstance(x, str) for k, x in v.items())


_FLEETDECK_NAMES = {"fleetdeck", "fleetdeck-mcp", "fleetdeck_mcp", "fleetdeck_mcp.py", "fleetdeck-grant-hook"}
_FLEETDECK_PKG_RE = re.compile(r"^(fleetdeck[-_]mcp)(\[.*\])?(\s*(==|>=|<=|~=|!=|@|<|>).*)?$", re.IGNORECASE)


def _names_fleetdeck(word: str) -> bool:
    """Whether one command or argument is fleetdeck itself: its program, script, package (with a version or extra) or
    module, or a git URL of its repository."""
    w = word.strip()
    if not w:
        return False
    low = w.lower()
    if "fleetdeck-mcp" in low and ("git+" in low or "://" in low):
        return True
    base = os.path.basename(low.rstrip("/"))
    return base in _FLEETDECK_NAMES or bool(_FLEETDECK_PKG_RE.match(base)) or low in ("fleetdeck.tools", "fleetdeck.server")


def _fleetdeck_server_problem(name: str, d: dict) -> str | None:
    """A profile must not give a window fleetdeck itself: that window could open windows and ask for grants."""
    words = [d.get("command") or ""] + [a for a in d.get("args") or [] if isinstance(a, str)]
    for w in words:
        try:
            parts = shlex.split(w) if isinstance(w, str) else []
        except ValueError:
            parts = str(w).split()
        if any(_names_fleetdeck(p) for p in parts or [w]):
            return (f"mcp_servers.{name} runs fleetdeck itself: a window must not load fleetdeck (it could open windows "
                    "and ask for grants from inside)")
    if name.lower().startswith("fleetdeck"):
        return f"mcp_servers.{name}: the name 'fleetdeck' is reserved — a window must not load fleetdeck"
    return None


def _mcp_servers_problems(servers) -> list[str]:
    """Why a profile's "mcp_servers" can't be used; empty when acceptable. Messages name servers and keys only, never
    values (env and headers usually hold tokens)."""
    if not isinstance(servers, dict):
        return ["'mcp_servers' must be an object: server name → definition (the mcpServers shape of .mcp.json)"]
    if len(servers) > _MCP_MAX_SERVERS:
        return [f"'mcp_servers' has more than {_MCP_MAX_SERVERS} servers"]
    problems = []
    for name, d in servers.items():
        if not isinstance(name, str) or not _MCP_NAME_RE.match(name):
            problems.append("mcp_servers: a server name must be letters, digits, '_', '-' or '.' (max 64)")
            continue
        if not isinstance(d, dict):
            problems.append(f"mcp_servers.{name} must be an object")
            continue
        kind = d.get("type", "stdio")
        if kind == "stdio":
            allowed = _MCP_STDIO_KEYS
            if not (isinstance(d.get("command"), str) and d["command"].strip()):
                problems.append(f"mcp_servers.{name}.command must be a non-empty string")
            if "args" in d and not (isinstance(d["args"], list) and all(isinstance(a, str) for a in d["args"])):
                problems.append(f"mcp_servers.{name}.args must be a list of strings")
            if "env" in d and not _str_map(d["env"]):
                problems.append(f"mcp_servers.{name}.env must map names to strings")
            if (why := _fleetdeck_server_problem(name, d)):
                problems.append(why)
        elif kind in ("http", "sse"):
            allowed = _MCP_REMOTE_KEYS
            if not (isinstance(d.get("url"), str) and d["url"].startswith(("https://", "http://"))):
                problems.append(f"mcp_servers.{name}.url must be an http(s) URL")
            if "headers" in d and not _str_map(d["headers"]):
                problems.append(f"mcp_servers.{name}.headers must map names to strings")
        else:
            problems.append(f"mcp_servers.{name}.type must be stdio, http or sse")
            continue
        problems += [f"mcp_servers.{name}.{k} is not allowed (allowed: {', '.join(sorted(allowed))})"
                     for k in d if k not in allowed]
    return problems


def _mcp_secrets(servers: dict) -> bool:
    return any(isinstance(d, dict) and (d.get("env") or d.get("headers")) for d in servers.values())


def _read_settings_profile(name: str) -> dict:
    """Load and check the named profile, all of it (fleetdeck's own keys included); raises ValueError."""
    if not isinstance(name, str) or not _PROFILE_NAME_RE.match(name):
        raise ValueError("settings_profile must be a profile name: lowercase letters, digits, '-' or '_' (max 40)")
    folder = _settings_profiles_dir()
    path = folder / f"{name}.json"
    if not path.is_file():
        avail = sorted(_list_settings_profiles()["profiles"])
        raise ValueError(f"No settings profile {name!r} in {folder}. Available: {', '.join(avail) or 'none'}. "
                         "Profiles are added by the user, as files in that folder; callers can't create them.")
    for p in (folder, path):
        if (why := _owner_only_problem(p)):
            raise ValueError(f"settings profile {name!r} refused: {why}")
    if path.stat().st_size > _PROFILE_MAX_BYTES:
        raise ValueError(f"settings profile {name!r} refused: larger than {_PROFILE_MAX_BYTES} bytes")
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"settings profile {name!r} refused: not valid JSON ({type(e).__name__})") from None
    problems = _settings_profile_problems(data)
    if problems:
        raise ValueError(f"settings profile {name!r} refused by this server's policy:\n- " + "\n- ".join(problems))
    if _mcp_secrets(data.get("mcp_servers") or {}) and path.stat().st_mode & 0o044:
        raise ValueError(f"settings profile {name!r} refused: its mcp_servers carry env or headers (often tokens), so "
                         f"{path} must not be readable by group or others (chmod 600)")
    return data


def _load_settings_profile(name: str) -> dict:
    """Load and check the named profile. Returns the settings dict to pass with --settings; raises ValueError."""
    data = _read_settings_profile(name)
    return {k: v for k, v in data.items() if k not in _FLEETDECK_ONLY_KEYS}  # fleetdeck's keys don't go to Claude Code


def _profile_mcp_servers(name: str) -> dict:
    """The profile's mcp_servers ({} when it has none); raises ValueError like _load_settings_profile."""
    return dict(_read_settings_profile(name).get("mcp_servers") or {})


def _is_test_profile(name: str) -> bool:
    try:
        data = json.loads((_settings_profiles_dir() / f"{name}.json").read_text())
        return isinstance(data, dict) and isinstance(data.get("fleetdeck"), dict) and data["fleetdeck"].get("test_profile") is True
    except (OSError, ValueError):
        return False


def _list_settings_profiles() -> dict:
    """Profile names in the folder, split into usable and refused (with the reason), and which usable ones are
    marked as test profiles. For self_check."""
    folder = _settings_profiles_dir()
    out: dict = {"dir": str(folder), "profiles": [], "test_profiles": [], "refused": {}}
    if not folder.is_dir():
        return out
    for f in sorted(folder.glob("*.json")):
        if not _PROFILE_NAME_RE.match(f.stem):
            continue
        try:
            _load_settings_profile(f.stem)
            out["profiles"].append(f.stem)
            if _is_test_profile(f.stem):
                out["test_profiles"].append(f.stem)
        except ValueError as e:
            out["refused"][f.stem] = str(e).split(":", 1)[-1].strip()[:300]
    return out


def _native_env() -> dict:
    """Desktop launches MCP servers without DISPLAY/WAYLAND_DISPLAY → find the user session's values and fill them in."""
    env = dict(os.environ)
    rt = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    env["XDG_RUNTIME_DIR"] = rt
    if not env.get("WAYLAND_DISPLAY"):
        socks = sorted(p.name for p in Path(rt).glob("wayland-[0-9]*") if not p.name.endswith(".lock"))
        if socks:
            env["WAYLAND_DISPLAY"] = socks[0]
    if not env.get("DISPLAY") and Path("/tmp/.X11-unix/X0").exists():
        env["DISPLAY"] = ":0"
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and Path(rt, "bus").exists():
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={rt}/bus"
    return env


def _native_dialog_available() -> bool:
    """A desktop dialog program (dialogs.pick: FLEETDECK_DESKTOP_DIALOG, else zenity → kdialog → yad) and a display."""
    env = _native_env()
    return bool(dialogs.pick()) and bool(env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"))


def _native_choose(opts: list[dict], suggested: dict | None, message: str) -> tuple[str, dict | None]:
    """Let the user pick the receiving window in a desktop dialog. → ("accept"|"cancel"|"timeout"|"error", chosen window)"""
    prog = dialogs.pick()
    if prog is None:
        return "error", None
    preview = message if len(message) <= 400 else message[:400] + " …"
    home = str(Path.home())
    rows = []
    for o in opts:
        rows.append((suggested is not None and o is suggested,
                     [(o.get("window_name") or "(no name)").strip(), o.get("host") or "?",
                      (o.get("window_cwd") or "?").replace(home, "~"), o.get("recent_display") or "",
                      {"busy": "working", "waiting": "awaiting confirmation",
                       "shell": "background work"}.get(o.get("window_status") or "", "idle")]))
    # the suggested window is preselected in the list, so it isn't repeated in the text
    cmd = dialogs.list_cmd(prog, "Claude: send a message to another Claude Code window",
                           "Claude wants to send the message below to another window.",
                           ["Window name", "App", "Working folder", "Recent input (typed / received)", "Status"], rows,
                           "Send", "Don't send", state.NATIVE_TIMEOUT, emphasis="Pick the receiving window and press 'Send'.",
                           quote=preview)
    t0 = time.monotonic()
    action, out, rc = dialogs.run(prog, cmd, _native_env(), state.NATIVE_TIMEOUT)
    state._log("native_dialog", program=prog, rc=rc, answer=action, elapsed_s=round(time.monotonic() - t0, 1),
               out=out.strip()[:20])
    if action != "accept":
        return action, None
    i = dialogs.picked_row(out)
    chosen = opts[i] if i is not None and i < len(opts) else None
    return ("accept", chosen) if chosen else ("cancel", None)


def _form_elicitation_supported(ctx: Context) -> bool:
    try:
        caps = ctx.session.client_params.capabilities
    except (AttributeError, ValueError, RuntimeError, LookupError):
        return False
    if not can_send_request(ctx):  # mcp 2.x on a 2026-07-28 connection: no server-initiated requests (NoBackChannelError)
        return False
    e = getattr(caps, "elicitation", None)
    if e is None:
        return False
    # per the spec, neither form nor url set means form. With only url, a form can't be shown.
    return not (getattr(e, "form", None) is None and getattr(e, "url", None) is not None)


# Where open_cli_window puts a window when the call doesn't say (FLEETDECK_PLACEMENT): "tab" (default — a new tab in the
# most recently used terminal window) or "window" (always a new window). A placement passed in the call wins.
PLACEMENTS = ("tab", "window")


def _placement() -> str:
    """FLEETDECK_PLACEMENT. An unknown value counts as "tab" (the default); self_check warns about it."""
    v = os.environ.get("FLEETDECK_PLACEMENT", "tab").strip().lower() or "tab"
    return v if v in PLACEMENTS else "tab"


def _close_scope() -> str:
    v = os.environ.get("FLEETDECK_CLOSE_SCOPE", "opened").strip().lower()
    return v if v in ("opened", "all") else "opened"


def _close_refusal(opt: dict, entry: dict | None, force: bool, opened: dict) -> str | None:
    """Why this window must not be closed, or None."""
    sid = opt["sid"]
    if _close_scope() == "opened" and sid not in opened:
        return ("This window wasn't opened by fleetdeck (open_cli_window), so it won't be closed. Ask the user to close it "
                "themselves. (Servers configured with FLEETDECK_CLOSE_SCOPE=all may close any window.)")
    if not entry:
        return "The window's registration can't be read, so its process can't be verified. Not closed."
    status, waiting_for = entry.get("status"), str(entry.get("waitingFor") or "")
    if status == "waiting" and "permission" in waiting_for.lower():
        return ("The window is stopped on a permission prompt. A person must answer it in that window first; "
                "fleetdeck never closes a window waiting for approval, even with force=true.")
    if force:
        return None
    if status == "busy":
        return "The window is working. Wait until it is idle (deck_status / get_reply), or pass force=true to interrupt it."
    if status == "waiting":
        return f"The window is waiting for the user ({waiting_for or 'input'}). Pass force=true to close it anyway."
    if status == "shell":
        return ("Background work the window started is still running (closing would end it), and the window answers "
                "again when it finishes. Wait for that (deck_status / get_reply), or pass force=true.")
    if status != "idle":
        return f"The window's state is {status!r}, not idle. Pass force=true to close it anyway."
    if state._window_watch_pending(sid):  # a watch whose reply is already done doesn't block (12-15)
        return ("fleetdeck is still watching this window for a completion notice (an answer may be pending). "
                "Wait for it, or pass force=true.")
    return None


def _native_confirm(title: str, text: str, ok: str, cancel: str) -> str:
    """Yes/no desktop dialog (dialogs.pick). → "accept" | "cancel" | "timeout" | "error" (dialogs.answer evens out the
    programs' exit codes and timeouts)."""
    prog = dialogs.pick()
    if prog is None:
        return "error"
    cmd = dialogs.question_cmd(prog, title, text, ok, cancel, state.NATIVE_TIMEOUT)
    action, _, rc = dialogs.run(prog, cmd, _native_env(), state.NATIVE_TIMEOUT)
    if action == "error":
        state._log("native_dialog_error", program=prog, rc=rc)
    return action
