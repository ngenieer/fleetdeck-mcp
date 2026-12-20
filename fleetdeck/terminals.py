"""Terminal adapters: turn (working folder, window name, command argv, placement) into the argv that opens a window.
Nothing goes through a shell: the command and the first instruction always stay separate argv items."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path


def _tmux_cleanup(target: str | None) -> str | None:
    """After the window's claude ended: close its tmux window if it is still there with a dead pane (remain-on-exit)."""
    if not target or not shutil.which("tmux"):
        return None
    win = target.split(":", 1)[-1]
    r = subprocess.run(["tmux", "list-panes", "-t", win, "-F", "#{pane_dead}"], capture_output=True, text=True, timeout=5)
    if r.returncode != 0:
        return "closed"  # the window is already gone (it closes when its only process exits)
    if r.stdout.split() and all(x == "1" for x in r.stdout.split()):
        subprocess.run(["tmux", "kill-window", "-t", win], capture_output=True, timeout=5)
        return "closed (removed the dead pane)"
    return "left open (something else is still running in it)"


# ── Terminal adapters ─────────────────────────────────────────────────────────
# Each adapter turns (working folder, window name, command argv, placement) into the argv that opens it. Nothing
# goes through a shell: the command and the first instruction always stay separate argv items.
# FLEETDECK_TERMINAL = auto (default) | one of TERMINAL_ADAPTERS; FLEETDECK_TERMINAL_CMD = custom template.

TERMINAL_ADAPTERS = ("ptyxis", "gnome-terminal", "konsole", "kitty", "wezterm", "alacritty", "foot", "xterm", "tmux")
_TERMINAL_BIN = {"gnome-terminal": "gnome-terminal"}  # adapter → executable (default: same name)
# process that, when running, means a new *tab* can be added to an existing window
_TERMINAL_TAB_PROC = {"ptyxis": "ptyxis", "gnome-terminal": "gnome-terminal-server", "konsole": "konsole",
                      "wezterm": "wezterm-gui"}


def _proc_running(proc: str) -> bool:
    return subprocess.run(["pgrep", "-x", "-u", str(os.getuid()), proc], capture_output=True).returncode == 0


def _tab_host_running(adapter: str) -> bool | None:
    """Whether the process that lets `adapter` add a tab to an existing window runs now; None if it has no tabs."""
    proc = _TERMINAL_TAB_PROC.get(adapter)
    return _proc_running(proc) if proc else None


def _tmux_has_server() -> bool:
    return subprocess.run(["tmux", "list-sessions"], capture_output=True).returncode == 0


def _shell_wrap(cmd: list[str], env=os.environ) -> list[str]:
    """Run cmd through the user's login shell, as if they opened a terminal and typed it, so PATH and other
    settings from their shell config apply (e.g. node from fnm, which SessionStart hooks may need — observed 12-11).
    Arguments are passed as positional parameters ("$@" / $argv), never spliced into the shell string.
    Shell: FLEETDECK_SHELL, else $SHELL, else bash. FLEETDECK_SHELL=none runs cmd directly."""
    choice = (env.get("FLEETDECK_SHELL") or env.get("SHELL") or "bash").strip()
    if choice.lower() == "none":
        return list(cmd)
    name = Path(choice).name
    if name in ("bash", "zsh", "ksh", "mksh", "yash"):
        return [choice, "-lic", 'exec "$@"', "fleetdeck", *cmd]
    if name in ("sh", "dash", "ash", "busybox"):
        return [choice, "-lc", 'exec "$@"', "fleetdeck", *cmd]
    if name == "fish":  # fish reads config.fish for every shell; extra arguments land in $argv
        return [choice, "-l", "-c", "exec $argv", *cmd]
    # shells without a safe "$@" form (csh, tcsh, nu, xonsh, …): use bash's login shell instead
    return [shutil.which("bash") or "/bin/bash", "-lic", 'exec "$@"', "fleetdeck", *cmd]


_TMUX_ID_FMT = "#{session_name}:#{window_id}"  # printed by new-window/new-session -P; recorded to clean up on close


def _tmux_session_name(name: str) -> str:
    return re.sub(r"[.:\s]+", "_", name).strip("_")[:50] or "claude"


def _terminal_argv(adapter: str, wd: str, title: str, cmd: list[str], placement: str,
                   running=_proc_running, tmux_server=_tmux_has_server) -> tuple[list[str], bool]:
    """→ (argv that opens the window, whether it opens as a tab of an existing window). Pure apart from the
    two probes, which tests replace."""
    tab_proc = _TERMINAL_TAB_PROC.get(adapter)
    as_tab = placement == "tab" and bool(tab_proc) and running(tab_proc)
    if adapter == "ptyxis":
        # A new window is opened as "--tab-with-profile= --new-window", not plain "--new-window": Ptyxis 50 makes
        # `--new-window -- CMD` a command window whose tab bar stays hidden even after more tabs are added to it, so
        # later fleetdeck tabs looked like they replaced the earlier one (seen 12-20). The profile option makes it a
        # regular window; an empty profile UUID means the default profile.
        place = ["--tab"] if as_tab else ["--tab-with-profile=", "--new-window"]
        return ["ptyxis", *place, "-d", wd, "-T", title, "--", *cmd], as_tab
    if adapter == "gnome-terminal":
        return (["gnome-terminal", "--tab" if as_tab else "--window", f"--working-directory={wd}",
                 f"--title={title}", "--", *cmd], as_tab)
    if adapter == "konsole":
        return (["konsole", *(["--new-tab"] if as_tab else []), "--workdir", wd, "-p", f"tabtitle={title}",
                 "-e", *cmd], as_tab)
    if adapter == "wezterm":
        if as_tab:
            return ["wezterm", "cli", "spawn", "--cwd", wd, "--", *cmd], True
        return ["wezterm", "start", "--cwd", wd, "--", *cmd], False
    if adapter == "kitty":
        return ["kitty", "--directory", wd, "--title", title, *cmd], False
    if adapter == "alacritty":
        return ["alacritty", "--working-directory", wd, "--title", title, "-e", *cmd], False
    if adapter == "foot":
        return ["foot", f"--working-directory={wd}", f"--title={title}", *cmd], False
    if adapter == "xterm":  # no working-directory flag: the process is started in wd
        return ["xterm", "-T", title, "-e", *cmd], False
    if adapter == "tmux":
        # "tab" = a new window in the running tmux server's current session; otherwise a new detached session
        if placement == "tab" and tmux_server():
            return ["tmux", "new-window", "-P", "-F", _TMUX_ID_FMT, "-n", title, "-c", wd, *cmd], True
        return ["tmux", "new-session", "-d", "-P", "-F", _TMUX_ID_FMT, "-s", _tmux_session_name(title), "-n", title, "-c", wd,
                *cmd], False
    raise ValueError(f"unknown terminal adapter {adapter!r} (known: {', '.join(TERMINAL_ADAPTERS)})")


# ── Launch environment ────────────────────────────────────────────────────────
# The MCP client (e.g. Claude Desktop) starts this server with its own environment: no LANG, XDG_*, input-method or
# SSH agent variables, plus this server's venv and FLEETDECK_* settings. A terminal launched from here — and, for
# Ptyxis/Konsole/WezTerm/tmux, every later window the user opens in that same terminal process — would inherit it
# (seen 12-12: a Ptyxis started by fleetdeck became the user's only Ptyxis, with the venv in PATH and no
# SSH_AUTH_SOCK in every new shell). So terminals get the user session's environment instead.

_SERVER_ONLY_PREFIXES = ("FLEETDECK_", "UV_", "VIRTUAL_ENV")


def _session_env() -> dict | None:
    """The systemd user manager's environment (what apps started from the desktop get), or None when there is no
    reachable user manager (CI, containers, non-systemd systems)."""
    if not shutil.which("systemctl"):
        return None
    try:
        r = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    out = {}
    for line in r.stdout.splitlines():
        k, sep, v = line.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            continue
        if v.startswith("$'") and v.endswith("'"):  # systemd's C-style quoting for values with special characters
            try:
                v = v[2:-1].encode("latin-1", "backslashreplace").decode("unicode_escape")
            except UnicodeDecodeError:
                continue
        out[k] = v
    return out


def _terminal_env(base: dict, session: dict | None) -> dict:
    """Environment for a launched terminal: `base` (this server's, with the display variables filled in), plus any
    variable the user session has that `base` lacks, minus this server's own settings (FLEETDECK_*, UV_*,
    VIRTUAL_ENV*) and minus the server's venv in PATH."""
    env = dict(base)
    for k, v in (session or {}).items():
        env.setdefault(k, v)
    venv_bins = {str(Path(p) / "bin") for p in (base.get("VIRTUAL_ENV"), os.environ.get("VIRTUAL_ENV")) if p}
    for k in [k for k in env if k.startswith(_SERVER_ONLY_PREFIXES)]:
        del env[k]
    if venv_bins and env.get("PATH"):
        env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep) if p.rstrip("/") not in venv_bins)
    return env


def _scope_argv(argv: list[str], sid: str, session: dict | None) -> list[str]:
    """Run the terminal in its own transient systemd user scope, so it isn't part of the MCP client's scope (closing
    or restarting the client would otherwise take every tab of a terminal started from here with it).
    Only when a user manager answered (session is not None); FLEETDECK_TERMINAL_SCOPE=0 turns it off.
    `systemd-run --scope` runs the command in the foreground with the caller's environment."""
    if session is None or os.environ.get("FLEETDECK_TERMINAL_SCOPE", "1") == "0" or not shutil.which("systemd-run"):
        return argv
    return ["systemd-run", "--user", "--scope", "--collect", "--quiet",
            f"--unit=fleetdeck-term-{sid[:8]}-{os.getpid()}", "--", *argv]


# D-Bus name of terminals that run one service process for all their windows. Starting that process through D-Bus
# activation (instead of as a child of this server) is how the desktop starts it: own scope, session environment.
_TERMINAL_DBUS_SERVICE = {"ptyxis": "org.gnome.Ptyxis"}


def _activate_service(name: str, env: dict) -> bool:
    """Ask the session bus to start `name` (StartServiceByName; a no-op if it already runs). True on success."""
    if not shutil.which("gdbus"):
        return False
    try:
        r = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                            "--object-path", "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.StartServiceByName",
                            name, "0"], env=env, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _ptys_held(pid: int | str, proc_root: str = "/proc") -> int | None:
    """How many pseudo-terminal masters (/dev/ptmx, /dev/pts/ptmx) process `pid` holds open, or None if its file
    descriptors can't be read. A terminal holds one per tab, whether or not the tab's program still runs."""
    try:
        fds = os.listdir(f"{proc_root}/{pid}/fd")
    except OSError:
        return None
    n = 0
    for fd in fds:
        try:
            if os.readlink(f"{proc_root}/{pid}/fd/{fd}") in ("/dev/ptmx", "/dev/pts/ptmx"):
                n += 1
        except OSError:
            continue
    return n


def _parent_pid(pid: int | str, proc_root: str = "/proc") -> str | None:
    try:
        stat = Path(f"{proc_root}/{pid}/stat").read_text()
    except OSError:
        return None
    fields = stat.rsplit(")", 1)[-1].split()  # after "(comm)", which may contain spaces
    return fields[1] if len(fields) > 1 else None


def _ptyxis_layout(env: dict) -> dict:
    """Best effort, read-only: how many Ptyxis windows and tabs exist right now, and where new tabs go.
    → {"windows", "agents", "tabs", "tab_ptys", "new_tab_position"}; any of them None when it couldn't be read.
    Tabs are counted two ways that must agree before a tab number is given (_ptyxis_tab_number): the child processes
    of Ptyxis's terminal agent ("tabs"; a tab whose program ended isn't seen) and the pseudo-terminals held by the
    Ptyxis process that owns the agent ("tab_ptys"; one per open tab). Systemd's ptyxis-spawn-*.scope units are not
    used: a scope outlives its tab while anything started in it (e.g. an ssh-agent) keeps running (seen 12-12)."""
    out: dict = {"windows": None, "agents": None, "tabs": None, "tab_ptys": None, "new_tab_position": None}
    try:
        r = subprocess.run(["gdbus", "introspect", "--session", "--dest", "org.gnome.Ptyxis",
                            "--object-path", "/org/gnome/Ptyxis/window"], env=env, capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            out["windows"] = len(re.findall(r"^\s+node \S+ \{", r.stdout, re.M))
        agents = subprocess.run(["pgrep", "-x", "-u", str(os.getuid()), "ptyxis-agent"], capture_output=True,
                                text=True, timeout=5).stdout.split()
        out["agents"] = len(agents)
        if len(agents) == 1:
            kids = subprocess.run(["pgrep", "-P", agents[0]], capture_output=True, text=True, timeout=5).stdout.split()
            out["tabs"] = len(kids)
            owner = _parent_pid(agents[0])
            if owner:
                out["tab_ptys"] = _ptys_held(owner)
        r = subprocess.run(["gsettings", "get", "org.gnome.Ptyxis", "new-tab-position"], env=env,
                           capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            out["new_tab_position"] = r.stdout.strip().strip("'")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return out


def _ptyxis_tab_number(layout: dict | None) -> int | None:
    """The new tab's number, only when it is certain enough: one Ptyxis window, new tabs placed last, one terminal
    agent, and the agent's child processes agree with the pseudo-terminals Ptyxis holds (so no tab is uncounted,
    e.g. one kept open after its program ended, or one in another Ptyxis). Otherwise None — then no number is shown.
    A tab the user dragged elsewhere still makes it wrong, so it is shown as an estimate."""
    if not layout or layout.get("windows") != 1 or layout.get("new_tab_position") != "last":
        return None
    tabs, ptys = layout.get("tabs"), layout.get("tab_ptys")
    if layout.get("agents") != 1 or tabs is None or ptys is None or tabs != ptys:
        return None
    return tabs + 1  # tabs counted before this one was added


_TERMINAL_LABEL = {"ptyxis": "Ptyxis", "gnome-terminal": "GNOME Terminal", "konsole": "Konsole", "wezterm": "WezTerm",
                   "tmux": "tmux"}

# Ctrl+PageUp/PageDown is not listed for Ptyxis: inside a Claude Code tab, Claude Code takes those keys itself.
_TAB_KEYS = {"ptyxis": "Switch tabs with Alt+1…9 (Alt+0 = tab 10), or Ctrl+Shift+O to see all tabs and pick one "
                       "(Ctrl+PageUp/PageDown don't work while a Claude Code tab has focus — it uses those keys).",
             "gnome-terminal": "Switch tabs with Alt+1…9, or by clicking the tab bar (Ctrl+PageUp/PageDown don't work "
                               "while a Claude Code tab has focus — it uses those keys)."}


def _tab_note(adapter: str, layout: dict | None, short: bool = False) -> str:
    """Where a session opened as a tab can be found. A tab number is given only when _ptyxis_tab_number is sure
    enough, and is marked as an estimate. short=True: one sentence, for notifications."""
    if adapter == "tmux":
        if short:
            return "Opened as a new window of the running tmux session."
        return ("Opened as a new window of the running tmux session; earlier sessions are in its other windows "
                "(Ctrl-b n / Ctrl-b p, or Ctrl-b w for a list).")
    label = _TERMINAL_LABEL.get(adapter, adapter)
    n = _ptyxis_tab_number(layout) if adapter == "ptyxis" else None
    where = (f"tab {n} (estimated{', Alt+' + str(n % 10) if n <= 10 else ''})" if n else "a new tab")
    if short:
        hint = " (Alt+number or Ctrl+Shift+O to switch)" if adapter == "ptyxis" and not n else ""
        return f"Opened as {where} of the existing {label} window{hint}; earlier sessions are in the other tabs."
    keys = _TAB_KEYS.get(adapter, "Switch with the tab bar or the terminal's tab shortcuts.")
    return (f"Opened as {where} of the existing {label} window; earlier sessions are in the other tabs. {keys} "
            "If the terminal wasn't in front, the desktop may not raise it (it can show a \"ready\" notice instead): "
            "click that notice or the terminal in the dock.")


def _reap_in_background(proc) -> None:
    """Wait for a launched process in a daemon thread so it doesn't stay a zombie after it exits (e.g. the
    `ptyxis --tab` client, which hands the tab to the running service and exits at once; seen 12-12). Never blocks
    the caller; a terminal that runs as long as its window just keeps one idle thread until it closes."""
    if not hasattr(proc, "wait"):
        return
    import threading
    threading.Thread(target=proc.wait, name=f"fleetdeck-reap-{getattr(proc, 'pid', '?')}", daemon=True).start()


def _custom_terminal_argv(template: str, wd: str, title: str, cmd: list[str]) -> list[str]:
    """FLEETDECK_TERMINAL_CMD, e.g. "kitty --directory {cwd} --title {title} -- {cmd}".
    The template is split like a shell command line (shlex) but never run by a shell. {cmd} must be a token on its
    own and expands to the command's separate arguments; {cwd} and {title} are substituted inside tokens as plain
    text, so nothing in them can become an extra argument or shell syntax."""
    import shlex
    try:
        tokens = shlex.split(template)
    except ValueError as e:
        raise ValueError(f"FLEETDECK_TERMINAL_CMD can't be parsed: {e}") from None
    if tokens.count("{cmd}") != 1 or any("{cmd}" in t for t in tokens if t != "{cmd}"):
        raise ValueError("FLEETDECK_TERMINAL_CMD must contain {cmd} exactly once, as a separate word")
    out: list[str] = []
    for t in tokens:
        if t == "{cmd}":
            out += cmd
        else:
            out.append(t.replace("{cwd}", wd).replace("{title}", title))
    if not out or out[0] == cmd[0]:
        raise ValueError("FLEETDECK_TERMINAL_CMD must start with the terminal program")
    return out


def _pick_terminal(env: dict) -> str:
    """The adapter to use: FLEETDECK_TERMINAL_CMD → "custom"; FLEETDECK_TERMINAL=<name> → that one;
    auto → the first installed graphical terminal when there is a display, else tmux."""
    if os.environ.get("FLEETDECK_TERMINAL_CMD", "").strip():
        return "custom"
    want = os.environ.get("FLEETDECK_TERMINAL", "auto").strip().lower() or "auto"
    if want != "auto":
        if want not in TERMINAL_ADAPTERS:
            raise ValueError(f"FLEETDECK_TERMINAL={want!r} is not a known terminal "
                             f"(use auto or one of: {', '.join(TERMINAL_ADAPTERS)})")
        if not shutil.which(_TERMINAL_BIN.get(want, want)):
            raise ValueError(f"FLEETDECK_TERMINAL={want} but {want} is not installed")
        return want
    display = bool(env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"))
    if display:
        for a in TERMINAL_ADAPTERS[:-1]:
            if shutil.which(_TERMINAL_BIN.get(a, a)):
                return a
    if shutil.which("tmux"):
        return "tmux"
    raise ValueError("No terminal to open a window with: " + (
        f"none of {', '.join(TERMINAL_ADAPTERS)} is installed." if display else
        "there is no graphical display (DISPLAY/WAYLAND_DISPLAY) and tmux is not installed. Install tmux for "
        "headless/SSH use, or set FLEETDECK_TERMINAL_CMD."))


# ── The terminal layer an agent adapter launches through (docs/adapters.md §2, TerminalPort) ───────────────────
class Port:
    """Opens one command in a new terminal tab or window. Built by port(), which picks the terminal and refuses when
    no window can be opened; open() starts the command. What open() returns is the terminal side of the launch:
    the argv actually started (for the log), the terminal's executable, whether it became a tab, the terminal's state
    before the launch, how it was started, the Ptyxis tab layout and the tmux target."""

    def __init__(self, adapter: str, env: dict, placement: str):
        self.adapter, self.env, self.placement = adapter, env, placement

    def open(self, argv: list[str], *, cwd: str, name: str, session_id: str) -> dict:
        adapter, env = self.adapter, self.env
        cl = _shell_wrap(argv)
        session_env = _session_env()
        env = _terminal_env(env, session_env)
        was_running = None if adapter == "custom" else _tab_host_running(adapter)
        launch = "direct"
        service = _TERMINAL_DBUS_SERVICE.get(adapter)
        if service and not was_running and _activate_service(service, env):
            launch = "dbus-activated"  # the desktop's way: the service process gets its own scope and the session env
        layout = None
        if adapter == "custom":
            term, as_tab = _custom_terminal_argv(os.environ["FLEETDECK_TERMINAL_CMD"], cwd, name, cl), False
        else:
            # decided from the state *before* any activation: a freshly activated service has no window to add a tab to
            term, as_tab = _terminal_argv(adapter, cwd, name, cl, self.placement, running=lambda p: bool(was_running))
            if as_tab and adapter == "ptyxis":
                layout = _ptyxis_layout(env)  # counted before the new tab exists
        run_argv = _scope_argv(term, session_id, session_env)
        if run_argv is not term and launch == "direct":
            launch = "scope"
        tmux_target = None
        if adapter == "tmux":  # returns at once; run it to see errors (e.g. a duplicate session name)
            r = subprocess.run(run_argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
            if r.returncode != 0:
                raise ValueError(f"tmux couldn't open the window: {(r.stderr or r.stdout).strip()[:300]}")
            tmux_target = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else None
        else:
            proc = subprocess.Popen(run_argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            _reap_in_background(proc)  # e.g. `ptyxis --tab` exits at once; don't leave it a zombie
        return {"adapter": adapter, "argv": run_argv, "terminal": term[0], "as_tab": as_tab, "was_running": was_running, "launch": launch,
                "layout": layout, "tmux_target": tmux_target}


def port(env: dict, placement: str) -> Port:
    """The terminal to launch in, for env (the user's session environment). Raises ValueError when no window can be
    opened (no display and not tmux / a custom command)."""
    adapter = _pick_terminal(env)
    if adapter not in ("tmux", "custom") and not (env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")):
        raise ValueError("Couldn't find display connection info, so no window can be opened "
                         "(for headless/SSH use, set FLEETDECK_TERMINAL=tmux)")
    return Port(adapter, env, placement)
