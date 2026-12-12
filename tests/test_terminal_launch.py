"""How open_cli_window launches a terminal (bug seen 12-12): the terminal gets the user session's environment without
this server's own settings, runs in its own systemd scope, Ptyxis is started through D-Bus activation when it isn't
running, a tab's result and notice say where to find it, and the open_window log records the launch without the
prompt. Nothing is opened: every probe and the launch itself are stubbed.

    uv run pytest tests/test_terminal_launch.py
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-launch-")).resolve()
os.environ.update(FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_SHELL="none")
for k in ("FLEETDECK_TERMINAL", "FLEETDECK_TERMINAL_CMD", "FLEETDECK_TERMINAL_SCOPE", "FLEETDECK_REMOTE_CONTROL",
          "FLEETDECK_NOTIFY"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import notify, policy, state, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
PROMPT = "secret-ish first instruction"


# --- environment --------------------------------------------------------------------------------------------------
def test_terminal_env_fills_session_vars_and_drops_server_settings():
    base = {"PATH": "/venv/bin:/home/u/.local/bin:/usr/bin", "VIRTUAL_ENV": "/venv", "VIRTUAL_ENV_PROMPT": "x",
            "UV_RUN_RECURSION_DEPTH": "1", "FLEETDECK_NOTIFY": "desktop", "LC_CTYPE": "C.UTF-8", "HOME": "/home/u"}
    session = {"LANG": "ko_KR.UTF-8", "SSH_AUTH_SOCK": "/run/user/1000/gcr/ssh", "XMODIFIERS": "@im=ibus",
               "HOME": "/elsewhere", "PATH": "/usr/bin"}
    env = terminals._terminal_env(base, session)
    assert env["LANG"] == "ko_KR.UTF-8" and env["SSH_AUTH_SOCK"] and env["XMODIFIERS"] == "@im=ibus"
    assert env["HOME"] == "/home/u" and env["LC_CTYPE"] == "C.UTF-8", "variables the server has are kept"
    assert not [k for k in env if k.startswith(("FLEETDECK_", "UV_", "VIRTUAL_ENV"))]
    assert env["PATH"] == "/home/u/.local/bin:/usr/bin", "the server's venv is taken out of PATH"
    assert base["VIRTUAL_ENV"] == "/venv", "the input is not changed"
    assert terminals._terminal_env({"A": "1"}, None) == {"A": "1"}


def test_session_env_parsing(monkeypatch):
    out = "LANG=en_US.UTF-8\nDEBUGINFOD_URLS=$'https://d.example \\nx'\nbad line\n1X=no\nEMPTY=\n"
    monkeypatch.setattr(terminals.shutil, "which", lambda b: "/usr/bin/" + b)
    monkeypatch.setattr(terminals.subprocess, "run",
                        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=out, stderr=""))
    env = terminals._session_env()
    assert env == {"LANG": "en_US.UTF-8", "DEBUGINFOD_URLS": "https://d.example \nx", "EMPTY": ""}
    monkeypatch.setattr(terminals.subprocess, "run",
                        lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, stdout="", stderr="no bus"))
    assert terminals._session_env() is None, "no user manager → None (and so no scope)"


def test_scope_argv(monkeypatch):
    monkeypatch.setattr(terminals.shutil, "which", lambda b: "/usr/bin/" + b)
    argv = ["ptyxis", "--tab", "--", "claude"]
    wrapped = terminals._scope_argv(argv, "abcdef12-3456", {"LANG": "C"})
    assert wrapped[:5] == ["systemd-run", "--user", "--scope", "--collect", "--quiet"]
    assert wrapped[5].startswith("--unit=fleetdeck-term-abcdef12-") and wrapped[6:] == ["--", *argv]
    assert terminals._scope_argv(argv, "abcdef12", None) is argv, "no user manager → unchanged"
    monkeypatch.setenv("FLEETDECK_TERMINAL_SCOPE", "0")
    assert terminals._scope_argv(argv, "abcdef12", {"LANG": "C"}) is argv, "FLEETDECK_TERMINAL_SCOPE=0 → unchanged"


# --- where the tab is ------------------------------------------------------------------------------------------------
def test_tab_note():
    one = {"windows": 1, "tabs": 2, "new_tab_position": "last"}
    n = terminals._tab_note("ptyxis", one)
    assert "tab 3 (estimated, Alt+3)" in n and "earlier sessions are in the other tabs" in n and "Ctrl+Shift+O" in n
    assert terminals._tab_note("ptyxis", one, short=True) == \
        "Opened as tab 3 (estimated, Alt+3) of the existing Ptyxis window; earlier sessions are in the other tabs."
    assert "tab 10 (estimated, Alt+0)" in terminals._tab_note("ptyxis", {**one, "tabs": 9})
    assert "tab 12 (estimated)" in terminals._tab_note("ptyxis", {**one, "tabs": 11})
    for layout in ({**one, "windows": 2}, {**one, "new_tab_position": "next"}, {**one, "tabs": None}, None):
        assert "Opened as a new tab of the existing Ptyxis window" in terminals._tab_note("ptyxis", layout), layout
    assert "GNOME Terminal" in terminals._tab_note("gnome-terminal", None)
    assert "tmux" in terminals._tab_note("tmux", None) and "Ctrl-b" not in terminals._tab_note("tmux", None, short=True)


def test_notice_shows_where():
    ev = {"state": "done", "window": "w", "instruction": "i", "answer": "a", "elapsed_s": 3, "where": "Opened as tab 2."}
    assert "Opened as tab 2." in notify._format_event(ev, True)[1]
    assert "Opened as" not in notify._format_event({**ev, "state": "window_closed"}, True)[1]
    assert "Opened as" not in notify._format_event({k: v for k, v in ev.items() if k != "where"}, True)[1]


# --- open_cli_window end to end, launch stubbed --------------------------------------------------------------------
@pytest.fixture
def launch(monkeypatch):
    rec = {"popen": [], "log": [], "activated": [], "running": False, "activate_ok": True}
    monkeypatch.setattr(terminals, "_pick_terminal", lambda env: "ptyxis")
    monkeypatch.setattr(policy, "_native_env", lambda: {"WAYLAND_DISPLAY": "wayland-0", "VIRTUAL_ENV": "/v",
                                                        "PATH": "/v/bin:/usr/bin", "FLEETDECK_X": "1"})
    monkeypatch.setattr(terminals, "_session_env", lambda: {"LANG": "ko_KR.UTF-8"})
    monkeypatch.setattr(terminals, "_tab_host_running", lambda adapter: rec["running"])
    monkeypatch.setattr(terminals, "_activate_service",
                        lambda name, env: rec["activated"].append((name, env)) or rec["activate_ok"])
    monkeypatch.setattr(terminals, "_ptyxis_layout", lambda env: {"windows": 1, "tabs": 3, "new_tab_position": "last"})
    monkeypatch.setattr(terminals.shutil, "which", lambda b: "/usr/bin/" + b)
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {})
    monkeypatch.setattr(state, "_opened_save", lambda *a, **kw: None)
    monkeypatch.setattr(notify, "_start_watch", lambda *a: None)
    monkeypatch.setattr(state, "_log", lambda event, **kw: rec["log"].append((event, kw)))
    monkeypatch.setattr(tools.subprocess, "Popen", lambda argv, **kw: rec["popen"].append((argv, kw)))
    return rec


def _open(placement="tab"):
    return tools.open_cli_window(PROMPT, cwd=str(TMP), name="win", placement=placement, wait_seconds=0,
                                 wait_reply_seconds=0, notify=False)


def test_ptyxis_not_running_is_started_through_dbus(launch):
    r = _open()
    assert launch["activated"] and launch["activated"][0][0] == "org.gnome.Ptyxis"
    argv, kw = launch["popen"][-1]
    assert argv[:3] == ["systemd-run", "--user", "--scope"] and argv[argv.index("ptyxis") + 1] == "--new-window", \
        "a freshly activated service has no window: open a window, not a tab"
    assert r["opened_as"] == "window" and r["terminal"] == "ptyxis" and "tab_note" not in r
    env = kw["env"]
    assert env["LANG"] == "ko_KR.UTF-8" and "VIRTUAL_ENV" not in env and "FLEETDECK_X" not in env and env["PATH"] == "/usr/bin"
    ev, log = next(x for x in launch["log"] if x[0] == "open_window")
    assert log["launch"] == "dbus-activated" and log["terminal_was_running"] is False and log["as_tab"] is False
    assert log["at"] and PROMPT not in str(log) and "<prompt>" in log["argv"], "no prompt in the log"


def test_activation_fails_falls_back_to_a_scoped_launch(launch):
    launch["activate_ok"] = False
    _open()
    argv, _ = launch["popen"][-1]
    assert argv[0] == "systemd-run" and "--new-window" in argv
    assert next(kw for e, kw in launch["log"] if e == "open_window")["launch"] == "scope"


def test_ptyxis_running_opens_a_tab_and_says_where(launch):
    launch["running"] = True
    r = _open()
    assert not launch["activated"], "no activation when Ptyxis already runs"
    argv, _ = launch["popen"][-1]
    assert "--tab" in argv and r["opened_as"] == "tab"
    assert "tab 4 (estimated, Alt+4)" in r["tab_note"]
    log = next(kw for e, kw in launch["log"] if e == "open_window")
    assert log["as_tab"] is True and log["terminal_was_running"] is True and log["layout"]["tabs"] == 3


def test_window_placement_has_no_tab_note(launch):
    launch["running"] = True
    r = _open("window")
    assert "--new-window" in launch["popen"][-1][0] and "tab_note" not in r


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
