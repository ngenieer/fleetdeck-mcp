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
        return ["ptyxis", "--tab" if as_tab else "--new-window", "-d", wd, "-T", title, "--", *cmd], as_tab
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
