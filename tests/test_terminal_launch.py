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
import time
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-launch-")).resolve()
os.environ.update(FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_SHELL="none")
for k in ("FLEETDECK_TERMINAL", "FLEETDECK_TERMINAL_CMD", "FLEETDECK_TERMINAL_SCOPE", "FLEETDECK_REMOTE_CONTROL",
          "FLEETDECK_NOTIFY", "FLEETDECK_PLACEMENT"):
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
ONE = {"windows": 1, "agents": 1, "tabs": 2, "tab_ptys": 2, "new_tab_position": "last"}


def test_tab_note():
    n = terminals._tab_note("ptyxis", ONE)
    assert "tab 3 (estimated, Alt+3)" in n and "earlier sessions are in the other tabs" in n
    assert "Alt+1…9" in n and "Ctrl+Shift+O" in n
    assert "Switch with Ctrl+PageUp" not in n and "don't work while a Claude Code tab has focus" in n, \
        "Claude Code takes Ctrl+PageUp/PageDown, so they aren't offered as the way to switch"
    assert terminals._tab_note("ptyxis", ONE, short=True) == \
        "Opened as tab 3 (estimated, Alt+3) of the existing Ptyxis window; earlier sessions are in the other tabs."
    assert "tab 10 (estimated, Alt+0)" in terminals._tab_note("ptyxis", {**ONE, "tabs": 9, "tab_ptys": 9})
    assert "tab 12 (estimated)" in terminals._tab_note("ptyxis", {**ONE, "tabs": 11, "tab_ptys": 11})
    for layout in ({**ONE, "windows": 2}, {**ONE, "tab_ptys": 5}, None):
        n = terminals._tab_note("ptyxis", layout)
        assert "Opened as a new tab of the existing Ptyxis window" in n and "estimated" not in n, layout
        assert "Alt+1…9" in n and "Ctrl+Shift+O" in n, "without a number, the keys to find it are still given"
        short = terminals._tab_note("ptyxis", layout, short=True)
        assert "Alt+number or Ctrl+Shift+O" in short and "tab " not in short.split("existing")[0].replace("new tab", ""), short
    assert "GNOME Terminal" in terminals._tab_note("gnome-terminal", None)
    assert "estimated" not in terminals._tab_note("gnome-terminal", ONE), "numbers are only worked out for Ptyxis"
    assert "tmux" in terminals._tab_note("tmux", None) and "Ctrl-b" not in terminals._tab_note("tmux", None, short=True)


def test_tab_number_only_when_the_counts_agree():
    assert terminals._ptyxis_tab_number(ONE) == 3
    # the 12-12 case: tabs Ptyxis holds that the agent's children don't show → no number rather than a wrong one
    for bad in ({**ONE, "tab_ptys": 5}, {**ONE, "tab_ptys": None}, {**ONE, "tabs": None}, {**ONE, "agents": 2},
                {**ONE, "agents": None}, {**ONE, "windows": 2}, {**ONE, "windows": None},
                {**ONE, "new_tab_position": "next"}, {}, None):
        assert terminals._ptyxis_tab_number(bad) is None, bad


def test_ptys_held_and_parent_pid():
    root = Path(tempfile.mkdtemp(prefix="ccm-proc-", dir=TMP))
    fd = root / "42" / "fd"
    fd.mkdir(parents=True)
    for i, target in enumerate(["/dev/ptmx", "/dev/pts/ptmx", "/dev/pts/3", "/dev/null", "/dev/ptmx"]):
        (fd / str(i)).symlink_to(target)
    assert terminals._ptys_held(42, str(root)) == 3, "only pseudo-terminal masters count, not the pts slaves"
    assert terminals._ptys_held(43, str(root)) is None, "unreadable → None, not 0"
    (root / "42" / "stat").write_text("42 (ptyxis agent) x) S 4100 42 42 0 -1 4194560\n")
    assert terminals._parent_pid(42, str(root)) == "4100", "comm may contain spaces and ')'"
    assert terminals._parent_pid(43, str(root)) is None
    assert terminals._ptys_held(os.getpid()) is not None and terminals._parent_pid(os.getpid()) == str(os.getppid())


def test_ptyxis_layout_probe(monkeypatch):
    outputs = {"gdbus": "node /org/gnome/Ptyxis/window {\n  node 1 {\n  };\n};\n", "ptyxis-agent": "500\n",
               "-P": "601\n602\n", "gsettings": "'last'\n"}

    def run(argv, **kw):
        key = next(k for k in outputs if k in argv or argv[0] == k)
        return subprocess.CompletedProcess(argv, 0, stdout=outputs[key], stderr="")
    monkeypatch.setattr(terminals.subprocess, "run", run)
    monkeypatch.setattr(terminals, "_parent_pid", lambda pid: "400" if pid == "500" else None)
    monkeypatch.setattr(terminals, "_ptys_held", lambda pid: 5 if pid == "400" else None)
    lay = terminals._ptyxis_layout({})
    assert lay == {"windows": 1, "agents": 1, "tabs": 2, "tab_ptys": 5, "new_tab_position": "last"}
    assert terminals._ptyxis_tab_number(lay) is None, "3 tabs without a running agent child → don't guess"
    monkeypatch.setattr(terminals, "_ptys_held", lambda pid: 2)
    assert terminals._ptyxis_tab_number(terminals._ptyxis_layout({})) == 3


def test_reap_in_background_leaves_no_zombie():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    terminals._reap_in_background(p)
    deadline = time.time() + 10
    while p.returncode is None and time.time() < deadline:
        time.sleep(0.05)
    assert p.returncode == 0, "the background thread waited for it"
    assert not Path(f"/proc/{p.pid}").exists() or "Z" not in Path(f"/proc/{p.pid}/stat").read_text().rsplit(")", 1)[-1].split()[:1]
    terminals._reap_in_background(None)  # a stubbed Popen that returns nothing is ignored


def test_reap_does_not_block():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        t0 = time.time()
        terminals._reap_in_background(p)
        assert time.time() - t0 < 1, "returns at once while the process keeps running"
        assert p.poll() is None
    finally:
        p.kill()
        deadline = time.time() + 10
        while p.returncode is None and time.time() < deadline:
            time.sleep(0.05)
    assert p.returncode is not None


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
    monkeypatch.setattr(terminals, "_ptyxis_layout",
                        lambda env: {"windows": 1, "agents": 1, "tabs": 3, "tab_ptys": 3, "new_tab_position": "last"})
    monkeypatch.setattr(terminals.shutil, "which", lambda b: "/usr/bin/" + b)
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {})
    monkeypatch.setattr(state, "_opened_save", lambda *a, **kw: None)
    monkeypatch.setattr(notify, "_start_watch", lambda *a: None)
    monkeypatch.setattr(state, "_log", lambda event, **kw: rec["log"].append((event, kw)))
    rec["waited"] = []

    class FakeProc:
        def __init__(self, argv, **kw):
            rec["popen"].append((argv, kw))
            self.pid = 4242

        def wait(self):
            rec["waited"].append(self.pid)
            return 0
    monkeypatch.setattr(terminals.subprocess, "Popen", FakeProc)
    return rec


def _open(placement="tab"):
    return tools.open_cli_window(PROMPT, cwd=str(TMP), name="win", placement=placement, wait_seconds=0,
                                 wait_reply_seconds=0, notify=False)


def test_ptyxis_not_running_is_started_through_dbus(launch):
    r = _open()
    assert launch["activated"] and launch["activated"][0][0] == "org.gnome.Ptyxis"
    argv, kw = launch["popen"][-1]
    i = argv.index("ptyxis")
    assert argv[:3] == ["systemd-run", "--user", "--scope"] and argv[i + 1:i + 3] == ["--tab-with-profile=", "--new-window"], \
        "a freshly activated service has no window: open a (regular, tab-bar-showing) window, not a tab"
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


def test_launched_process_is_reaped(launch):
    launch["running"] = True
    _open()
    deadline = time.time() + 5
    while not launch["waited"] and time.time() < deadline:
        time.sleep(0.02)
    assert launch["waited"] == [4242], "the short-lived ptyxis client is waited for, so it can't stay a zombie"


def test_window_placement_has_no_tab_note(launch):
    launch["running"] = True
    r = _open("window")
    assert "--new-window" in launch["popen"][-1][0] and "tab_note" not in r


# --- FLEETDECK_PLACEMENT (the server's default placement; a placement given in the call wins) ---------------------
def _open_default():
    return tools.open_cli_window(PROMPT, cwd=str(TMP), name="win", wait_seconds=0, wait_reply_seconds=0, notify=False)


@pytest.mark.parametrize("env, opened_as", [(None, "tab"), ("tab", "tab"), ("window", "window"), (" Window ", "window"),
                                            ("windwo", "tab"), ("", "tab")])
def test_placement_setting_when_the_call_omits_it(launch, monkeypatch, env, opened_as):
    launch["running"] = True
    if env is None:
        monkeypatch.delenv("FLEETDECK_PLACEMENT", raising=False)
    else:
        monkeypatch.setenv("FLEETDECK_PLACEMENT", env)
    r = _open_default()
    assert r["opened_as"] == opened_as
    assert ("--new-window" in launch["popen"][-1][0]) == (opened_as == "window")


@pytest.mark.parametrize("env, given", [("window", "tab"), ("tab", "window"), ("windwo", "window")])
def test_placement_given_in_the_call_wins(launch, monkeypatch, env, given):
    launch["running"] = True
    monkeypatch.setenv("FLEETDECK_PLACEMENT", env)
    assert _open(given)["opened_as"] == given


def test_placement_in_self_check(monkeypatch):
    monkeypatch.delenv("FLEETDECK_PLACEMENT", raising=False)
    sc = tools.self_check()
    assert sc["config"]["placement"] == {"value": "tab", "from": "default"} and "config_warning" not in sc
    monkeypatch.setenv("FLEETDECK_PLACEMENT", "window")
    sc = tools.self_check()
    assert sc["config"]["placement"] == {"value": "window", "from": "FLEETDECK_PLACEMENT"} and "config_warning" not in sc
    monkeypatch.setenv("FLEETDECK_PLACEMENT", "windwo")
    sc = tools.self_check()
    assert sc["config"]["placement"]["value"] == "tab" and "unknown value" in sc["config"]["placement"]["note"]
    assert "treated as tab" in sc["config_warning"]["FLEETDECK_PLACEMENT"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
