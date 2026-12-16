"""Moving `launch` behind the agent adapter (docs/adapters.md §7, ROADMAP "Move launch behind the adapter interface"):
open_cli_window, suggest_window_setup and the settings report keep exactly what they do. Three kinds of checks:

- golden: for a set of inputs, the terminal command fleetdeck starts (argv, folder), the open_window log entry and the
  tool's result are compared with tests/snapshots/launch.json, recorded before the move (session id, temporary
  folders and the MCP config file name replaced by placeholders). Re-record only on purpose:
  FLEETDECK_RECORD_LAUNCH=1 uv run pytest tests/test_adapter_launch.py
- order and refusals: what the terminal layer probes happens before the launch (the terminal's state before any
  activation, a Ptyxis tab count before the new tab exists); a refused call starts nothing and logs nothing.
- reach: a stub that raises in place of a Claude or terminal function must surface from the tool, so tests that
  patch those names keep working.

Nothing is opened and no real claude runs: the launch and every probe are stubbed. Patch only the modules imported
at the top of this file (other test files import fresh copies).

    uv run pytest tests/test_adapter_launch.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-adlaunch-")).resolve()
for d in ("work", "state", "p", "r", "profiles", "home/Projects"):
    (TMP / d).mkdir(parents=True)
(TMP / "profiles").chmod(0o700)
FAKE = TMP / "fake-claude"
FAKE.write_text("#!/bin/sh\nexit 0\n")
FAKE.chmod(0o755)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"), FLEETDECK_ALLOWED_ROOTS=str(TMP),
                  FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_SHELL="none",
                  FLEETDECK_CLAUDE_BIN=str(FAKE), FLEETDECK_SETTINGS_PROFILES=str(TMP / "profiles"))
for k in ("FLEETDECK_TERMINAL", "FLEETDECK_TERMINAL_CMD", "FLEETDECK_TERMINAL_SCOPE", "FLEETDECK_REMOTE_CONTROL",
          "FLEETDECK_NOTIFY", "FLEETDECK_WINDOW_MCP"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server modules (paths are read at import)
from fleetdeck import notify, policy, state, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
GOLDEN = Path(__file__).resolve().parent / "snapshots" / "launch.json"
PROMPT = "Check alpha lint\nthen report"
PROFILE = {"permissions": {"ask": ["Bash(git push *)"]},
           "mcp_servers": {"docs": {"type": "stdio", "command": "/usr/bin/true", "args": []}}}


class Boom(Exception):
    pass


def boom(*a, **kw):
    raise Boom("stub reached")


@pytest.fixture
def launch(monkeypatch):
    """Stub every probe and the launch; rec records what happened, in order."""
    rec = {"popen": [], "run": [], "log": [], "saved": [], "watch": [], "order": [], "registered": False,
           "terminal": "xterm", "running": False, "activate_ok": True, "layout": None}
    (TMP / "profiles" / "ops.json").write_text(json.dumps(PROFILE))
    (TMP / "profiles" / "ops.json").chmod(0o600)

    def pick(env):
        rec["order"].append("pick")
        return rec["terminal"]

    def host_running(adapter):
        rec["order"].append("was_running")
        return rec["running"]

    def activate(service, env):
        rec["order"].append("activate")
        return rec["activate_ok"]

    def layout(env):
        rec["order"].append("layout")
        return rec["layout"]

    class FakeProc:
        def __init__(self, argv, **kw):
            rec["order"].append("popen")
            rec["popen"].append((list(argv), kw.get("cwd")))
            self.pid = 4242

        def wait(self):
            return 0

    def run(argv, **kw):
        if list(argv)[:2] == ["tmux", "list-sessions"]:
            return subprocess.CompletedProcess(argv, 0 if rec["running"] else 1, stdout="", stderr="")
        rec["order"].append("run")
        rec["run"].append((list(argv), kw.get("cwd")))
        return subprocess.CompletedProcess(argv, 0, stdout="fleetdeck-win:1.0\n", stderr="")

    def registry():
        if rec["registered"] and rec["popen"] + rec["run"]:
            argv = (rec["popen"] + rec["run"])[-1][0]
            return {argv[argv.index("--session-id") + 1]: {}}
        return {}

    monkeypatch.setattr(policy, "_native_env", lambda: {"DISPLAY": ":0", "PATH": "/usr/bin"})
    monkeypatch.setattr(terminals, "_pick_terminal", pick)
    monkeypatch.setattr(terminals, "_session_env", lambda: None)
    monkeypatch.setattr(terminals, "_tab_host_running", host_running)
    monkeypatch.setattr(terminals, "_activate_service", activate)
    monkeypatch.setattr(terminals, "_ptyxis_layout", layout)
    monkeypatch.setattr(terminals, "_reap_in_background", lambda proc: None)
    monkeypatch.setattr(terminals.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(terminals.subprocess, "run", run)
    monkeypatch.setattr(claude, "_open_sessions_registry", registry)
    monkeypatch.setattr(state, "_log", lambda event, **kw: rec["log"].append((event, kw)))
    monkeypatch.setattr(state, "_opened_save", lambda sid, prompt, **kw: rec["saved"].append(kw))
    monkeypatch.setattr(notify, "_start_watch", lambda key, tool, fn, on: rec["watch"].append((key, tool, on)) or None)
    return rec


def _open(**kw):
    args = {"cwd": str(TMP / "work"), "name": "win", "wait_seconds": 0, "wait_reply_seconds": 0, "notify": False}
    return tools.open_cli_window(PROMPT, **{**args, **kw})


def _norm(obj, sid: str):
    """Placeholders for what differs between runs: the session id, the temporary folder."""
    s = json.dumps(obj, ensure_ascii=False, sort_keys=False, default=str)
    s = s.replace(sid, "<sid>").replace(str(TMP), "<tmp>")
    return json.loads(s)


def _record(rec, result) -> dict:
    sid = result["session_id"]
    launches = rec["popen"] + rec["run"]
    logs = [{k: v for k, v in kw.items() if k != "at"} for e, kw in rec["log"] if e == "open_window"]
    return _norm({"argv": launches[-1][0], "cwd": launches[-1][1], "log": logs, "saved": rec["saved"],
                  "watch": rec["watch"], "result": result, "result_keys": list(result)}, sid)


CASES = {
    "plain": ({}, {}),
    "rc_model_mode_sender": ({"remote_control": True, "model": "sonnet", "permission_mode": "acceptEdits",
                              "sender": "peer chat", "notify": True}, {}),
    "settings_profile_mcp": ({"settings_profile": "ops"}, {}),
    "shell_wrapped": ({}, {"env": {"FLEETDECK_SHELL": "/bin/bash"}}),
    "custom_terminal": ({}, {"terminal": "custom",
                             "env": {"FLEETDECK_TERMINAL_CMD": "myterm --cd {cwd} --title {title} -- {cmd}"}}),
    "tmux_tab": ({}, {"terminal": "tmux", "running": True}),
    "tmux_window": ({"placement": "window"}, {"terminal": "tmux"}),
    "ptyxis_tab": ({}, {"terminal": "ptyxis", "running": True,
                        "layout": {"windows": 1, "agents": 1, "tabs": 3, "tab_ptys": 3, "new_tab_position": "last"}}),
    "ptyxis_activated": ({}, {"terminal": "ptyxis"}),
    "ptyxis_activation_failed": ({}, {"terminal": "ptyxis", "activate_ok": False}),
    "registered_reply_not_found": ({"wait_reply_seconds": 5, "remote_control": True, "wait_seconds": 3},
                                   {"registered": True, "reply": {"reply_status": "message_not_found"}}),
    "registered_reply_done": ({"wait_reply_seconds": 5, "wait_seconds": 3},
                              {"registered": True, "reply": {"reply_status": "done", "reply": "ok"}}),
    "unregistered_startup_prompt": ({"wait_seconds": 1},
                                    {"startup": {"state": "waiting_for_startup_prompt", "kind": "trust",
                                                 "note": "Stopped on the folder trust question."}}),
}


def _run_case(name, launch, monkeypatch):
    kw, setup = CASES[name]
    for k in ("terminal", "running", "activate_ok", "layout", "registered"):
        if k in setup:
            launch[k] = setup[k]
    for k, v in setup.get("env", {}).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(claude, "_rc_registered", lambda sid, wait=8.0: True)
    monkeypatch.setattr(claude, "_wait_reply", lambda sid, body, since, wait, typed=None:
                        dict(setup.get("reply") or {"reply_status": "still_working"}))
    monkeypatch.setattr(claude, "_startup_prompt_view", lambda sid, opened, now=None:
                        dict(setup["startup"]) if setup.get("startup") else None)
    monkeypatch.setattr(tools, "_window_options", lambda: [
        {"sid": s, "label": "win · work", "host": "xterm"} for s in claude._open_sessions_registry()])
    return _record(launch, _open(**kw))


@pytest.mark.parametrize("name", sorted(CASES))
def test_launch_golden(name, launch, monkeypatch):
    got = _run_case(name, launch, monkeypatch)
    data = json.loads(GOLDEN.read_text()) if GOLDEN.exists() else {}
    if os.environ.get("FLEETDECK_RECORD_LAUNCH") == "1":
        data[name] = got
        GOLDEN.write_text(json.dumps(dict(sorted(data.items())), ensure_ascii=False, indent=1) + "\n")
    assert name in data, f"no golden for {name}: record it with FLEETDECK_RECORD_LAUNCH=1"
    assert got == data[name]


def test_log_keeps_prompt_and_settings_out(launch):
    r = _open(settings_profile="ops", sender="peer")
    log = json.dumps([kw for e, kw in launch["log"] if e == "open_window"])
    assert "alpha lint" not in log and "Bash(git push" not in log and "/usr/bin/true" not in log
    assert r["session_id"] in log


def test_terminal_probes_happen_before_the_launch(launch):
    launch.update(terminal="ptyxis", running=True,
                  layout={"windows": 1, "agents": 1, "tabs": 1, "tab_ptys": 1, "new_tab_position": "last"})
    _open()
    assert launch["order"] == ["pick", "was_running", "layout", "popen"]
    launch["order"].clear()
    launch.update(running=False)
    _open()
    assert launch["order"] == ["pick", "was_running", "activate", "popen"], \
        "the terminal's state is read before activation; a freshly activated terminal gets a window, no tab count"


@pytest.mark.parametrize("kw, text", [
    ({"prompt": " "}, "prompt is empty"),
    ({"prompt": "x" * 4001}, "4000 characters"),
    ({"prompt": "hi (fleetdeck sender: me)"}, "server adds those itself"),
    ({"cwd": ""}, "cwd (working folder) is missing"),
    ({"permission_mode": "bypassPermissions"}, "permission_mode must be one of"),
    ({"model": "bad model!"}, "invalid model name"),
    ({"cwd": "/etc"}, ""),
    ({"settings_profile": "nope"}, ""),
    ({"placement": "floating"}, 'placement must be "tab" or "window"'),
])
def test_refused_calls_start_nothing(launch, kw, text):
    args = {"prompt": PROMPT, "cwd": str(TMP / "work"), "name": "win", "wait_seconds": 0, "wait_reply_seconds": 0,
            "notify": False, **kw}
    with pytest.raises(ValueError, match=None) as e:
        tools.open_cli_window(**args)
    assert text in str(e.value)
    assert not launch["popen"] and not launch["run"] and not launch["saved"] and not launch["log"]


def test_no_display_starts_nothing(launch, monkeypatch):
    monkeypatch.setattr(policy, "_native_env", lambda: {"PATH": "/usr/bin"})
    with pytest.raises(ValueError, match="display connection"):
        _open()
    assert not launch["popen"] and not launch["log"]


def test_tmux_error_is_reported(launch, monkeypatch):
    launch["terminal"] = "tmux"
    monkeypatch.setattr(terminals.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, stdout="", stderr="duplicate session: win"))
    with pytest.raises(ValueError, match="tmux couldn't open the window: duplicate session: win"):
        _open(placement="window")
    assert not launch["saved"]


@pytest.mark.parametrize("mod, name", [
    (claude, "_claude_bin"), (claude, "_remote_control_wanted"), (claude, "_window_mcp_args"),
    (claude, "_window_mcp_mode"), (claude, "_first_prompt_envelope"), (claude, "_clean_label"),
    (claude, "_open_window_names"), (claude, "_open_sessions_registry"),
    (terminals, "_pick_terminal"), (terminals, "_shell_wrap"), (terminals, "_terminal_argv"),
    (terminals, "_scope_argv"), (terminals, "_terminal_env"), (terminals, "_session_env"),
])
def test_open_reaches_patched_functions(launch, monkeypatch, mod, name):
    monkeypatch.setattr(mod, name, boom)
    with pytest.raises(Boom):
        _open(wait_seconds=1)


@pytest.mark.parametrize("name", ["_rc_registered", "_wait_reply"])
def test_open_after_registration_reaches_patched_functions(launch, monkeypatch, name):
    launch["registered"] = True
    monkeypatch.setattr(tools, "_window_options", lambda: [
        {"sid": s, "label": "win · work", "host": "xterm"} for s in claude._open_sessions_registry()])
    monkeypatch.setattr(claude, "_rc_registered", lambda sid, wait=8.0: True)
    monkeypatch.setattr(claude, "_wait_reply", lambda *a, **kw: {"reply_status": "done"})
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        _open(wait_seconds=3, wait_reply_seconds=5, remote_control=True)


def test_open_unregistered_reaches_patched_startup_prompt(launch, monkeypatch):
    monkeypatch.setattr(claude, "_startup_prompt_view", boom)
    with pytest.raises(Boom):
        _open(wait_seconds=1)


@pytest.mark.parametrize("name", ["_recent_cwds", "_open_window_names"])
def test_suggest_reaches_patched_functions(monkeypatch, name):
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        tools.suggest_window_setup("work on alpha")


def test_suggest_keeps_its_keys(monkeypatch):
    monkeypatch.setattr(claude, "_open_window_names", lambda: {"win", ""})
    r = tools.suggest_window_setup("work on alpha")
    assert list(r) == ["next_step", "ask_user", "folders", "suggested_name", "open_window_names"]
    assert r["open_window_names"] == ["win"] and r["suggested_name"] == "work on alpha"


@pytest.mark.parametrize("name", ["_claude_bin_source", "_remote_control_wanted", "_window_mcp_mode"])
def test_config_report_reaches_patched_functions(monkeypatch, name):
    monkeypatch.setattr(claude, name, boom)
    with pytest.raises(Boom):
        tools._config_report()


def test_config_report_keeps_its_keys(monkeypatch):
    monkeypatch.setattr(terminals, "_pick_terminal", lambda env: "xterm")
    r = tools._config_report()
    assert list(r)[:3] == ["remote_control_default", "window_mcp", "delivery"]
    assert r["claude_bin"] == {"value": str(FAKE), "from": "FLEETDECK_CLAUDE_BIN"}
    assert r["remote_control_default"]["value"] is False and r["window_mcp"]["value"] == "strict"


def test_tools_call_no_claude_function_directly():
    """Every tool reaches the Claude code through the adapter (registry.get / for_session); tools.py doesn't import
    the Claude module at all."""
    import ast
    tree = ast.parse(Path(tools.__file__).read_text())
    imported = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            and n.value.id == "claude"}
    assert "claude" not in imported and not used, sorted(used)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
