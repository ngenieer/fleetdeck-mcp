"""MCP servers in windows opened by open_cli_window, and windows stuck on a Claude Code startup question
(docs/delegation-and-permissions.md "MCP servers in fleetdeck windows").

By default a window starts with --strict-mcp-config, so .mcp.json files at or above its folder (and the folder
trust question their pre-approval brings) don't stop it. A settings profile's mcp_servers reach the window through a
0600 --mcp-config file, never through --settings, argv values or the log. A window that never registers is reported as
waiting_for_startup_prompt by open_cli_window, get_reply and deck_status. Nothing is opened: the launch is stubbed.

    uv run pytest tests/test_window_mcp.py
"""
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-winmcp-")).resolve()
PROFILES = TMP / "profiles"
for d in ("p", "r", "state"):
    (TMP / d).mkdir(parents=True, exist_ok=True)
os.environ.update(FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_SHELL="none",
                  FLEETDECK_SETTINGS_PROFILES=str(PROFILES))
for k in ("FLEETDECK_TERMINAL", "FLEETDECK_TERMINAL_CMD", "FLEETDECK_TERMINAL_SCOPE", "FLEETDECK_REMOTE_CONTROL",
          "FLEETDECK_NOTIFY", "FLEETDECK_WINDOW_MCP"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import notify, policy, state, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
_REAL_OPENED_SAVE = state._opened_save
PROMPT = "first instruction"
SECRET = "tok-very-secret-123"
SERVERS = {"example-ops": {"command": "/opt/ops/server", "args": ["--stdio"], "env": {"OPS_TOKEN": SECRET}},
           "docs": {"type": "http", "url": "https://example.invalid/mcp", "headers": {"Authorization": "Bearer " + SECRET}}}


@pytest.fixture(autouse=True)
def profiles():
    shutil.rmtree(PROFILES, ignore_errors=True)
    PROFILES.mkdir(mode=0o700)
    shutil.rmtree(claude.MCP_CONFIG_DIR, ignore_errors=True)
    state.OPENED_FILE.unlink(missing_ok=True)
    yield PROFILES


def _write(name: str, data, mode=0o600) -> Path:
    p = PROFILES / f"{name}.json"
    p.write_text(json.dumps(data))
    p.chmod(mode)
    return p


# --- profile validation ----------------------------------------------------------------------------------------------
def test_mcp_servers_is_fleetdecks_key_not_a_setting():
    _write("ops", {"permissions": {"ask": ["Bash(git push *)"]}, "mcp_servers": SERVERS})
    assert policy._load_settings_profile("ops") == {"permissions": {"ask": ["Bash(git push *)"]}}, "never sent with --settings"
    assert policy._profile_mcp_servers("ops") == SERVERS


def test_profile_without_mcp_servers_has_none():
    _write("plain", {"permissions": {"ask": ["Bash(git push *)"]}})
    assert policy._profile_mcp_servers("plain") == {}


@pytest.mark.parametrize("servers, why", [
    (["example-ops"], "must be an object"),
    ({"bad name!": {"command": "x"}}, "server name"),
    ({"a": "x"}, "mcp_servers.a must be an object"),
    ({"a": {"args": []}}, "command must be a non-empty string"),
    ({"a": {"command": "x", "args": "--stdio"}}, "args must be a list"),
    ({"a": {"command": "x", "env": {"K": 1}}}, "env must map"),
    ({"a": {"command": "x", "cwd": "/"}}, "mcp_servers.a.cwd is not allowed"),
    ({"a": {"type": "http", "url": "file:///etc/passwd"}}, "url must be an http"),
    ({"a": {"type": "ws", "url": "https://x"}}, "type must be stdio, http or sse"),
    ({f"s{i}": {"command": "x"} for i in range(21)}, "more than 20"),
])
def test_bad_mcp_servers_are_refused(servers, why):
    _write("bad", {"mcp_servers": servers})
    with pytest.raises(ValueError, match="refused") as e:
        policy._load_settings_profile("bad")
    assert why in str(e.value)


def test_refusals_never_quote_secret_values():
    _write("bad", {"mcp_servers": {"a": {"command": "x", "env": {"K": SECRET}, "cwd": SECRET}}})
    with pytest.raises(ValueError) as e:
        policy._load_settings_profile("bad")
    assert SECRET not in str(e.value)


def test_secrets_need_a_profile_others_cannot_read():
    _write("ops", {"mcp_servers": SERVERS}, mode=0o644)
    with pytest.raises(ValueError, match="chmod 600"):
        policy._profile_mcp_servers("ops")
    _write("nosecret", {"mcp_servers": {"a": {"command": "x"}}}, mode=0o644)
    assert policy._profile_mcp_servers("nosecret") == {"a": {"command": "x"}}, "no env/headers: the usual rules only"


def test_usual_file_rules_apply():
    _write("ops", {"mcp_servers": SERVERS}, mode=0o620)
    with pytest.raises(ValueError, match="writable by group or others"):
        policy._profile_mcp_servers("ops")


# --- argv assembly (launch stubbed) ----------------------------------------------------------------------------------
@pytest.fixture
def launch(monkeypatch):
    rec = {"popen": [], "log": []}
    monkeypatch.setattr(terminals, "_pick_terminal", lambda env: "xterm")
    monkeypatch.setattr(policy, "_native_env", lambda: {"DISPLAY": ":0", "PATH": "/usr/bin"})
    monkeypatch.setattr(terminals, "_session_env", lambda: None)
    monkeypatch.setattr(terminals, "_tab_host_running", lambda adapter: False)
    monkeypatch.setattr(terminals.shutil, "which", lambda b: "/usr/bin/" + b)
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {})
    monkeypatch.setattr(state, "_opened_save", lambda *a, **kw: None)
    monkeypatch.setattr(notify, "_start_watch", lambda *a: None)
    monkeypatch.setattr(state, "_log", lambda event, **kw: rec["log"].append((event, kw)))

    class FakeProc:
        def __init__(self, argv, **kw):
            rec["popen"].append(argv)
            self.pid = 4242

        def wait(self):
            return 0
    monkeypatch.setattr(terminals.subprocess, "Popen", FakeProc)
    return rec


def _open(**kw):
    return tools.open_cli_window(PROMPT, cwd=str(TMP), name="win", wait_seconds=0, wait_reply_seconds=0, notify=False, **kw)


def _claude_part(argv):
    return argv[argv.index("--session-id"):]


def test_default_window_is_strict_without_mcp_config(launch):
    r = _open()
    argv = _claude_part(launch["popen"][-1])
    assert "--strict-mcp-config" in argv and "--mcp-config" not in argv
    assert argv.index("--strict-mcp-config") < argv.index("--"), "flags come before the prompt"
    assert r["mcp"] == {"mode": "strict", "servers": []}


def test_inherit_mode_leaves_the_users_mcp_alone(launch, monkeypatch):
    monkeypatch.setenv("FLEETDECK_WINDOW_MCP", "inherit")
    r = _open()
    assert "--strict-mcp-config" not in launch["popen"][-1] and r["mcp"]["mode"] == "inherit"


def test_unknown_mode_falls_back_to_strict(monkeypatch):
    monkeypatch.setenv("FLEETDECK_WINDOW_MCP", "whatever")
    assert claude._window_mcp_mode() == "strict"


def test_profile_servers_go_through_a_private_file(launch):
    _write("ops", {"permissions": {"ask": ["Bash(git push *)"]}, "mcp_servers": SERVERS})
    r = _open(settings_profile="ops")
    argv = _claude_part(launch["popen"][-1])
    i = argv.index("--mcp-config")
    path = Path(argv[i + 1])
    assert "--strict-mcp-config" in argv and i < argv.index("--")
    assert json.loads(path.read_text()) == {"mcpServers": SERVERS}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert "mcp_servers" not in json.loads(argv[argv.index("--settings") + 1]), "not passed as a Claude Code setting"
    assert not any(SECRET in a for a in argv), "no secret in argv"
    assert r["mcp"] == {"mode": "strict", "servers": ["docs", "example-ops"]}
    log = next(kw for e, kw in launch["log"] if e == "open_window")
    assert log["mcp_servers"] == ["docs", "example-ops"] and "<mcp-config:docs,example-ops>" in log["argv"]
    assert SECRET not in json.dumps(log) and str(path) not in log["argv"]


def test_old_config_files_are_cleaned_up():
    old = claude._write_mcp_config("old", {"a": {"command": "x"}})
    past = time.time() - 2 * 86400
    os.utime(old, (past, past))
    new = claude._write_mcp_config("new", {"a": {"command": "x"}})
    assert not old.exists() and new.exists()


# --- startup questions ------------------------------------------------------------------------------------------------
SID = str(uuid.uuid4())


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {})
    monkeypatch.setattr(claude, "_window_proc_alive", lambda sid: True)
    state._opened_save(SID, PROMPT, terminal="ptyxis", name="startup-test", cwd=str(TMP))
    return SID


def test_unregistered_window_may_be_on_a_startup_question(opened):
    sp = claude._startup_prompt_view(SID, state._opened_load()[SID])
    assert sp["state"] == "waiting_for_startup_prompt" and sp["certainty"] == "possible"
    assert "folder trust" in sp["note"] and "MCP" in sp["note"] and "Remote Control" in sp["note"]


def test_not_reported_once_registered_or_transcript_exists(opened, monkeypatch):
    op = state._opened_load()[SID]
    (TMP / f"p/x/{SID}.jsonl").parent.mkdir(exist_ok=True)
    (TMP / f"p/x/{SID}.jsonl").write_text("")
    try:
        assert claude._startup_prompt_view(SID, op) is None
    finally:
        (TMP / f"p/x/{SID}.jsonl").unlink()
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {SID: {}})
    assert claude._startup_prompt_view(SID, op) is None


def test_not_reported_when_closed_or_old(opened, monkeypatch):
    op = state._opened_load()[SID]
    monkeypatch.setattr(claude, "_window_proc_alive", lambda sid: False)
    assert claude._startup_prompt_view(SID, op) is None, "No, exit on the trust question ends claude"
    monkeypatch.setattr(claude, "_window_proc_alive", lambda sid: None)
    assert claude._startup_prompt_view(SID, op) is not None, "can't tell → still a possibility"
    later = datetime.fromisoformat(op["at"]).timestamp() + claude.STARTUP_PROMPT_WINDOW_S + 1
    assert claude._startup_prompt_view(SID, op, now=later) is None


@pytest.mark.parametrize("screen, kind", [
    ("Do you trust the files in this folder?\n⚠ This folder pre-approves MCP servers.", "folder_trust"),
    ("Quick safety check: Is this a project you created or one you trust?", "folder_trust"),
    ("New MCP server found in .mcp.json: example-ops", "mcp_servers"),
    ("> hello\n✻ Working…", None),
])
def test_screen_text_names_the_question(screen, kind):
    assert claude._classify_startup_screen(screen) == kind


def test_tmux_screen_is_read_when_available(opened, monkeypatch):
    state._opened_save(SID, PROMPT, terminal="tmux", tmux_target="fd:3")
    monkeypatch.setattr(claude, "_screen_text", lambda op: "Do you trust the files in this folder?\n"
                        "⚠ This folder pre-approves MCP servers." if op.get("tmux_target") == "fd:3" else None)
    sp = claude._startup_prompt_view(SID, state._opened_load()[SID])
    assert sp["certainty"] == "seen" and sp["question"] == "folder_trust" and sp["mcp_preapproved_folder"] is True


def test_get_reply_shows_the_state_instead_of_no_transcript(opened):
    r = tools.get_reply(SID[:8], wait_seconds=0)
    assert r["reply_status"] == "waiting_for_startup_prompt" and r["cli_session_id"] == SID
    assert "folder trust" in r["startup_prompt"]["note"]


def test_get_reply_unknown_session_still_errors(opened):
    with pytest.raises(ValueError, match="No transcript"):
        tools.get_reply(str(uuid.uuid4()), wait_seconds=0)


def test_deck_status_lists_the_window_as_needing_attention(opened):
    d = tools.deck_status()
    row = next(r for r in d["windows"] if r["session_id"] == SID)
    assert row["state"] == "waiting_for_startup_prompt" and row["window_name"] == "startup-test"
    assert row["last_instruction"] == PROMPT and row["instruction_from"] == "fleetdeck"
    assert "startup-test" in d["needs_attention"] and d["counts"]["waiting_for_startup_prompt"] == 1


def test_open_cli_window_reports_the_state_after_waiting(launch, monkeypatch):
    monkeypatch.setattr(state, "_opened_save", _REAL_OPENED_SAVE)
    monkeypatch.setattr(claude, "_window_proc_alive", lambda sid: True)
    r = tools.open_cli_window(PROMPT, cwd=str(TMP), name="win", wait_seconds=1, wait_reply_seconds=0, notify=False)
    assert r["opened"] == "unknown" and r["state"] == "waiting_for_startup_prompt"
    assert r["startup_prompt"]["certainty"] == "possible" and "folder trust" in r["note"]


# --- notification -------------------------------------------------------------------------------------------------
def test_watch_sends_one_startup_notice(opened, monkeypatch):
    monkeypatch.setattr(notify, "STARTUP_NOTICE_AFTER_S", 0)
    clock = [time.time()]
    monkeypatch.setattr(notify.time, "time", lambda: clock[0])

    def tick(_):
        clock[0] += 1
    monkeypatch.setattr(notify.time, "sleep", tick)
    evs = list(notify._watch_window(SID, "open_cli_window", "startup-test", PROMPT, None, clock[0], PROMPT, clock[0] + 5, poll=1))
    assert [e["state"] for e in evs] == ["waiting_for_startup_prompt", "timeout"], "one notice, then the watch goes on"
    title, body = notify._format_event(evs[0], include_text=False)
    assert "startup question" in title and "folder trust" in body
    assert notify._urgent("waiting_for_startup_prompt")


@pytest.mark.parametrize("server", [
    {"command": "uvx", "args": ["fleetdeck-mcp"]},
    {"command": "uvx", "args": ["fleetdeck-mcp==0.1.2"]},
    {"command": "uvx", "args": ["--from", "git+https://github.com/ngenieer/fleetdeck-mcp", "fleetdeck-mcp"]},
    {"command": "/home/u/.local/bin/fleetdeck-mcp"},
    {"command": "uv", "args": ["run", "--directory", "/src/repo", "fleetdeck-mcp"]},
    {"command": "python3", "args": ["/src/repo/fleetdeck_mcp.py"]},
    {"command": "python3", "args": ["-m", "fleetdeck.tools"]},
    {"command": "sh", "args": ["-c", "exec uvx fleetdeck-mcp --stdio"]},
])
def test_profile_that_loads_fleetdeck_is_refused(server):
    _write("loop", {"mcp_servers": {"helper": server}})
    with pytest.raises(ValueError, match="runs fleetdeck itself"):
        policy._profile_mcp_servers("loop")
    got = policy._list_settings_profiles()
    assert "loop" not in got["profiles"] and "runs fleetdeck itself" in got["refused"]["loop"]


def test_server_named_fleetdeck_is_refused_and_lookalikes_are_not():
    _write("named", {"mcp_servers": {"fleetdeck": {"command": "x"}}})
    with pytest.raises(ValueError, match="reserved"):
        policy._profile_mcp_servers("named")
    ok = {"docs": {"command": "uvx", "args": ["fleetdeck-mcp-docs-viewer"]}, "other": {"command": "npx", "args": ["fleet"]}}
    _write("ok", {"mcp_servers": ok})
    assert policy._profile_mcp_servers("ok") == ok
