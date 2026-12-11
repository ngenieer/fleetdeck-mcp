"""Terminal adapter tests: argv assembly for every adapter, the login-shell wrapper, custom templates, and choosing
the adapter. Nothing is opened: only the argv is checked.

    .venv/bin/python tests/test_terminals.py
"""
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-term-")).resolve()
os.environ.update(CLAUDE_CLI_MCP_ALLOWED_ROOTS=str(TMP), CLAUDE_CLI_MCP_STATE=str(TMP / "state"), CLAUDE_CLI_MCP_PROJECTS_DIR=str(TMP / "p"),
                  CLAUDE_CLI_MCP_REGISTRY_DIR=str(TMP / "r"), CLAUDE_CLI_MCP_NO_FALLBACK="1")
for k in ("CLAUDE_CLI_MCP_TERMINAL", "CLAUDE_CLI_MCP_TERMINAL_CMD", "CLAUDE_CLI_MCP_SHELL"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules.pop("server", None)  # each test file gets its own server module (paths are read at import)
import server  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run



def check(label, cond):
    assert cond, label


def raises(fn, *a, contains=""):
    try:
        fn(*a)
    except ValueError as e:
        return contains in str(e)
    return False


EVIL = 'fix it"; rm -rf ~ ; echo $(id) `whoami` \'quoted\'\nnext line'
CMD = ["/usr/bin/claude", "--session-id", "S", "--name", "N", "--", EVIL]
WD, TITLE = "/home/u/my project", "my window; $(x)"

# --- login shell wrapper ----------------------------------------------------------------------------------------
def test_login_shell_wrapper():
    w = server._shell_wrap(CMD, {"SHELL": "/bin/bash"})
    check("bash: -lic with \"$@\", command kept as separate arguments",
          w[:4] == ["/bin/bash", "-lic", 'exec "$@"', "claude-cli-mcp"] and w[4:] == CMD)
    check("zsh works the same way", server._shell_wrap(CMD, {"SHELL": "/usr/bin/zsh"})[:3] == ["/usr/bin/zsh", "-lic", 'exec "$@"'])
    check("fish passes arguments through $argv", server._shell_wrap(CMD, {"SHELL": "/usr/bin/fish"})[:4] == ["/usr/bin/fish", "-l", "-c", "exec $argv"])
    check("sh/dash: login, no -i", server._shell_wrap(CMD, {"SHELL": "/bin/dash"})[:3] == ["/bin/dash", "-lc", 'exec "$@"'])
    check("csh/tcsh/nu fall back to bash", Path(server._shell_wrap(CMD, {"SHELL": "/bin/tcsh"})[0]).name == "bash")
    check("CLAUDE_CLI_MCP_SHELL overrides $SHELL",
          server._shell_wrap(CMD, {"SHELL": "/bin/bash", "CLAUDE_CLI_MCP_SHELL": "/usr/bin/zsh"})[0] == "/usr/bin/zsh")
    check("CLAUDE_CLI_MCP_SHELL=none runs the command directly", server._shell_wrap(CMD, {"CLAUDE_CLI_MCP_SHELL": "none"}) == CMD)
    check("no $SHELL → bash", server._shell_wrap(CMD, {})[0] == "bash")


# --- every adapter ------------------------------------------------------------------------------------------------
def test_every_adapter():
    yes, no = (lambda *p: True), (lambda *p: False)
    for adapter in server.TERMINAL_ADAPTERS:
        for place, run in (("tab", yes), ("window", yes), ("tab", no)):
            argv, as_tab = server._terminal_argv(adapter, WD, TITLE, CMD, place, running=run, tmux_server=run)
            check(f"{adapter}/{place}/{'running' if run is yes else 'not running'}: command is the argv tail, prompt one argument",
                  argv[-len(CMD):] == CMD and argv.count(EVIL) == 1 and argv[0] == (adapter if adapter != "gnome-terminal" else "gnome-terminal"))
            if place == "window" or run is no:
                check(f"{adapter}/{place}: not a tab", as_tab is False)

    A = server._terminal_argv
    check("ptyxis tab", A("ptyxis", WD, TITLE, CMD, "tab", running=yes)[0][:6] == ["ptyxis", "--tab", "-d", WD, "-T", TITLE])
    check("ptyxis window", A("ptyxis", WD, TITLE, CMD, "tab", running=no)[0][1] == "--new-window")
    check("gnome-terminal tab", A("gnome-terminal", WD, TITLE, CMD, "tab", running=yes)[0][:4]
          == ["gnome-terminal", "--tab", f"--working-directory={WD}", f"--title={TITLE}"])
    check("konsole tab / window", A("konsole", WD, TITLE, CMD, "tab", running=yes)[0][:2] == ["konsole", "--new-tab"]
          and "--new-tab" not in A("konsole", WD, TITLE, CMD, "window", running=yes)[0])
    check("konsole -e before the command", A("konsole", WD, TITLE, CMD, "window")[0][-len(CMD) - 1] == "-e")
    check("wezterm tab = cli spawn, window = start",
          A("wezterm", WD, TITLE, CMD, "tab", running=yes)[0][:3] == ["wezterm", "cli", "spawn"]
          and A("wezterm", WD, TITLE, CMD, "tab", running=no)[0][:2] == ["wezterm", "start"])
    check("kitty", A("kitty", WD, TITLE, CMD, "tab", running=yes)[0][:5] == ["kitty", "--directory", WD, "--title", TITLE])
    check("alacritty -e", A("alacritty", WD, TITLE, CMD, "tab")[0][:6] == ["alacritty", "--working-directory", WD, "--title", TITLE, "-e"])
    check("foot", A("foot", WD, TITLE, CMD, "tab")[0][:3] == ["foot", f"--working-directory={WD}", f"--title={TITLE}"])
    check("xterm", A("xterm", WD, TITLE, CMD, "tab")[0][:4] == ["xterm", "-T", TITLE, "-e"])
    argv, as_tab = A("tmux", WD, TITLE, CMD, "tab", tmux_server=yes)
    check("tmux with a server, tab → new-window named after the window", argv[:6] == ["tmux", "new-window", "-n", TITLE, "-c", WD] and as_tab)
    argv, as_tab = A("tmux", WD, TITLE, CMD, "tab", tmux_server=no)
    check("tmux without a server → detached new-session",
          argv[:5] == ["tmux", "new-session", "-d", "-s", "my_window;_$(x)"] and not as_tab)
    check("tmux window placement → always a new session", A("tmux", WD, TITLE, CMD, "window", tmux_server=yes)[0][1] == "new-session")
    check("tmux session names drop '.', ':' and spaces", server._tmux_session_name("a.b: c") == "a_b_c" and server._tmux_session_name("..") == "claude")
    check("unknown adapter refused", raises(lambda: A("nope", WD, TITLE, CMD, "tab"), contains="unknown terminal"))


# --- custom template ------------------------------------------------------------------------------------------------
def test_custom_template():
    C = server._custom_terminal_argv
    argv = C("kitty --directory {cwd} --title {title} -- {cmd}", WD, TITLE, CMD)
    check("custom: {cmd} expands to separate arguments, {cwd}/{title} stay single arguments",
          argv == ["kitty", "--directory", WD, "--title", TITLE, "--", *CMD])
    argv = C("myterm --title=\"[{title}]\" -e {cmd}", WD, "a b", CMD)
    check("custom: placeholders inside a quoted token", argv[:3] == ["myterm", "--title=[a b]", "-e"])
    check("custom: {cmd} missing → refused", raises(lambda: C("kitty --directory {cwd}", WD, TITLE, CMD), contains="{cmd}"))
    check("custom: {cmd} twice → refused", raises(lambda: C("t {cmd} {cmd}", WD, TITLE, CMD), contains="{cmd}"))
    check("custom: {cmd} glued to other text → refused", raises(lambda: C("t -e={cmd}", WD, TITLE, CMD), contains="{cmd}"))
    check("custom: starting with {cmd} → refused", raises(lambda: C("{cmd}", WD, TITLE, CMD), contains="terminal program"))
    check("custom: unbalanced quotes → refused", raises(lambda: C('t "x {cmd}', WD, TITLE, CMD), contains="parsed"))


# --- choosing the adapter --------------------------------------------------------------------------------------------
def test_choosing_the_adapter():
    real_which = server.shutil.which
    installed = set()
    server.shutil.which = lambda b: f"/usr/bin/{b}" if b in installed else None
    GUI, HEADLESS = {"WAYLAND_DISPLAY": "wayland-0"}, {}
    installed.update({"ptyxis", "gnome-terminal", "tmux"})
    check("auto with a display: first installed in order (ptyxis)", server._pick_terminal(GUI) == "ptyxis")
    installed.discard("ptyxis")
    check("auto: next one (gnome-terminal)", server._pick_terminal(GUI) == "gnome-terminal")
    check("auto without a display → tmux", server._pick_terminal(HEADLESS) == "tmux")
    installed.clear()
    installed.add("tmux")
    check("auto with a display but only tmux → tmux", server._pick_terminal(GUI) == "tmux")
    installed.clear()
    check("nothing installed, headless → refused, mentions tmux", raises(lambda: server._pick_terminal(HEADLESS), contains="tmux"))
    installed.add("kitty")
    os.environ["CLAUDE_CLI_MCP_TERMINAL"] = "kitty"
    check("CLAUDE_CLI_MCP_TERMINAL picks an adapter", server._pick_terminal(GUI) == "kitty")
    os.environ["CLAUDE_CLI_MCP_TERMINAL"] = "konsole"
    check("CLAUDE_CLI_MCP_TERMINAL not installed → refused", raises(lambda: server._pick_terminal(GUI), contains="not installed"))
    os.environ["CLAUDE_CLI_MCP_TERMINAL"] = "cmd.exe"
    check("CLAUDE_CLI_MCP_TERMINAL unknown → refused", raises(lambda: server._pick_terminal(GUI), contains="not a known terminal"))
    os.environ["CLAUDE_CLI_MCP_TERMINAL_CMD"] = "kitty -- {cmd}"
    check("CLAUDE_CLI_MCP_TERMINAL_CMD wins → custom", server._pick_terminal(GUI) == "custom")
    del os.environ["CLAUDE_CLI_MCP_TERMINAL"], os.environ["CLAUDE_CLI_MCP_TERMINAL_CMD"]
    server.shutil.which = real_which

    check("tmux and foot hosts are recognized", server._HOST_NAMES.get("tmux: server") == "tmux" and server._HOST_NAMES.get("foot") == "foot")


# --- Remote Control ----------------------------------------------------------------------------------------------------
def test_remote_control():
    os.environ.pop("CLAUDE_CLI_MCP_REMOTE_CONTROL", None)
    check("remote control off by default", server._remote_control_wanted(None) is False)
    os.environ["CLAUDE_CLI_MCP_REMOTE_CONTROL"] = "1"
    check("CLAUDE_CLI_MCP_REMOTE_CONTROL=1 turns it on by default", server._remote_control_wanted(None) is True)
    check("explicit remote_control=False wins over the env default", server._remote_control_wanted(False) is False)
    os.environ["CLAUDE_CLI_MCP_REMOTE_CONTROL"] = "yes"
    check("only exactly 1 enables it", server._remote_control_wanted(None) is False)
    check("explicit remote_control=True", server._remote_control_wanted(True) is True)
    del os.environ["CLAUDE_CLI_MCP_REMOTE_CONTROL"]

    # open_cli_window end to end with the launch stubbed: argv carries --remote-control=<name> before "--", result keys
    launched = []
    stubs = {"_pick_terminal": lambda env: "ptyxis", "_proc_running": lambda p: False,
             "_open_sessions_registry": lambda: {}, "_opened_save": lambda *a: None, "_start_watch": lambda *a: None,
             "_native_env": lambda: {"WAYLAND_DISPLAY": "wayland-0"}}
    saved = {k: getattr(server, k) for k in stubs}
    real_popen = server.subprocess.Popen
    for k, v in stubs.items():
        setattr(server, k, v)
    server.subprocess.Popen = lambda argv, **kw: launched.append(argv)
    server._terminal_argv.__defaults__ = (stubs["_proc_running"], lambda: False)
    try:
        r = server.open_cli_window("hi -- --remote-control=evil", cwd=str(TMP), name="rc win", wait_seconds=0,
                                   wait_reply_seconds=0, notify=False, remote_control=True)
        argv = launched[-1]
        dd = argv.index("--", argv.index("--session-id"))
        check("remote_control=True → --remote-control=<window name> before the prompt separator",
              "--remote-control=rc win" in argv[:dd] and argv[dd + 1:] == ["hi -- --remote-control=evil"])
        check("result: remote_control true, note, terminal_adapter", r["remote_control"] is True and "remote_control_note" in r
              and r["terminal_adapter"] == "ptyxis")
        r = server.open_cli_window("hi", cwd=str(TMP), name="plain win", wait_seconds=0, wait_reply_seconds=0, notify=False)
        check("default: no --remote-control, remote_control false",
              not any(a.startswith("--remote-control") for a in launched[-1]) and r["remote_control"] is False
              and "remote_control_note" not in r)
        check("run_task has no remote_control argument", "remote_control" not in server.run_task.__code__.co_varnames)
    finally:
        for k, v in saved.items():
            setattr(server, k, v)
        server.subprocess.Popen = real_popen
        server._terminal_argv.__defaults__ = (server._proc_running, server._tmux_has_server)


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
