"""Settings profiles for open_cli_window (docs/delegation-and-permissions.md): a caller picks a profile by name, the
server loads it from the user's profile folder, refuses anything that widens permissions, and passes it to the
window with --settings as one argument. Nothing is opened: the terminal launch is stubbed.

    uv run pytest tests/test_settings_profiles.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-profiles-")).resolve()
PROFILES = TMP / "profiles"
os.environ.update(FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_PROJECTS_DIR=str(TMP / "p"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "r"), FLEETDECK_NO_FALLBACK="1", FLEETDECK_SHELL="none",
                  FLEETDECK_SETTINGS_PROFILES=str(PROFILES))
for k in ("FLEETDECK_TERMINAL", "FLEETDECK_TERMINAL_CMD", "FLEETDECK_TERMINAL_SCOPE", "FLEETDECK_REMOTE_CONTROL",
          "FLEETDECK_NOTIFY", "FLEETDECK_ALLOW_UNRESTRICTED_BASH", "FLEETDECK_ALLOW_BROAD_WRITE"):
    os.environ.pop(k, None)
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets its own server module (paths are read at import)
from fleetdeck import notify, policy, state, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run
PROMPT = "first instruction"
HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/x/hook.sh", "onFailure": "block"}]}]}
OPEN_HOOKS = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/x/hook.sh"}]}]}


@pytest.fixture(autouse=True)
def profiles():
    shutil.rmtree(PROFILES, ignore_errors=True)
    PROFILES.mkdir(mode=0o700)
    yield PROFILES


def _write(name: str, data, mode=0o600) -> Path:
    p = PROFILES / f"{name}.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data))
    p.chmod(mode)
    return p


# --- choosing and loading ------------------------------------------------------------------------------------------
def test_good_profile_loads_unchanged():
    data = {"hooks": HOOKS, "permissions": {"ask": ["Bash(git push *)"], "deny": ["Bash(rm -rf *)"],
                                            "allow": ["Bash(git log:*)"], "defaultMode": "acceptEdits"}}
    _write("good", data)
    assert policy._load_settings_profile("good") == data


@pytest.mark.parametrize("name, test", [("hooktest", True), ("hooktest2", True), ("hooktest3", False)])
def test_example_profiles_are_accepted(name, test):
    shutil.copy(REPO / f"examples/settings-profiles/{name}.json", PROFILES / f"{name}.json")
    (PROFILES / f"{name}.json").chmod(0o600)
    data = policy._load_settings_profile(name)
    assert data["hooks"]["PreToolUse"][0]["matcher"] == "Bash" and "fleetdeck" not in data
    assert (name in policy._list_settings_profiles()["test_profiles"]) is test
    assert (REPO / f"examples/settings-profiles/{name}-hook.sh").stat().st_mode & 0o111, "the hook script is executable"


@pytest.mark.parametrize("name", ["../x", "a/b", "UPPER", "", "-lead", "x" * 41, "has space", "dot.name"])
def test_bad_names_are_refused(name):
    with pytest.raises(ValueError, match="profile name"):
        policy._load_settings_profile(name)


def test_missing_profile_lists_the_available_ones():
    _write("one", {"hooks": HOOKS})
    with pytest.raises(ValueError, match=r"No settings profile 'two'.*Available: one"):
        policy._load_settings_profile("two")


# --- refusal rules -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("data, why", [
    ({"permissions": {"defaultMode": "bypassPermissions"}}, "defaultMode 'bypassPermissions' is not allowed"),
    ({"permissions": {"defaultMode": "yolo"}}, "defaultMode 'yolo' is not allowed"),
    ({"skipDangerousModePermissionPrompt": True}, "key 'skipDangerousModePermissionPrompt' is not allowed"),
    ({"env": {"X": "1"}}, "key 'env' is not allowed"),
    ({"apiKeyHelper": "/x"}, "key 'apiKeyHelper' is not allowed"),
    ({"permissions": {"additionalDirectories": ["/"]}}, "permissions.additionalDirectories is not allowed"),
    ({"permissions": {"allow": ["Bash(*)"]}}, "only wildcards"),
    ({"permissions": {"allow": ["Bash"]}}, "no command pattern"),
    ({"permissions": {"allow": ["*"]}}, "wildcard tool name"),
    ({"permissions": {"allow": ["Read,Bash"]}}, "no command pattern"),
    ({"permissions": {"allow": ["Bash(sudo:*)"]}}, "runs whatever command follows"),
    ({"permissions": {"allow": ["Write(~/**)"]}}, "anywhere in the home folder"),
    ({"permissions": {"allow": "Bash(git log:*)"}}, "must be a list of strings"),
    ({"permissions": []}, "'permissions' must be an object"),
    ({"hooks": []}, "'hooks' must be an object"),
    ([1, 2], "JSON object"),
])
def test_widening_settings_are_refused(data, why):
    _write("bad", data)
    with pytest.raises(ValueError) as e:
        policy._load_settings_profile("bad")
    assert why in str(e.value) and "refused" in str(e.value)


# --- PreToolUse hooks must fail closed ------------------------------------------------------------------------------
def test_pretooluse_hook_without_on_failure_block_is_refused():
    _write("open", {"hooks": OPEN_HOOKS})
    with pytest.raises(ValueError, match=r'hooks\.PreToolUse\[0\]\.hooks\[0\] has no "onFailure": "block"'):
        policy._load_settings_profile("open")
    _write("cont", {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"command": "/x", "onFailure": "continue"}]}]}})
    with pytest.raises(ValueError, match="onFailure"):
        policy._load_settings_profile("cont")


def test_every_pretooluse_handler_is_checked():
    hooks = {"PreToolUse": [HOOKS["PreToolUse"][0],
                            {"matcher": "Edit", "hooks": [{"command": "/a", "onFailure": "block"}, {"command": "/b"}]}]}
    _write("mixed", {"hooks": hooks})
    with pytest.raises(ValueError, match=r"PreToolUse\[1\]\.hooks\[1\]"):
        policy._load_settings_profile("mixed")


def test_other_hook_events_are_not_checked():
    _write("post", {"hooks": {"PostToolUse": OPEN_HOOKS["PreToolUse"]}})
    assert policy._load_settings_profile("post")["hooks"]["PostToolUse"]


@pytest.mark.parametrize("bad", [{"PreToolUse": {}}, {"PreToolUse": [1]}, {"PreToolUse": [{"hooks": "x"}]}])
def test_malformed_pretooluse_is_refused(bad):
    _write("bad", {"hooks": bad})
    with pytest.raises(ValueError, match="must be a list of objects"):
        policy._load_settings_profile("bad")


def test_test_profile_marker_allows_open_hooks_and_is_removed():
    _write("t", {"fleetdeck": {"test_profile": True}, "hooks": OPEN_HOOKS})
    data = policy._load_settings_profile("t")
    assert data == {"hooks": OPEN_HOOKS}, "the marker isn't passed to Claude Code"
    assert policy._list_settings_profiles()["test_profiles"] == ["t"]


@pytest.mark.parametrize("meta, why", [({"test_profile": "yes"}, "must be true or false"),
                                       ({"other": 1}, "fleetdeck.other is not allowed"),
                                       ([], "'fleetdeck' must be an object")])
def test_bad_marker_is_refused(meta, why):
    _write("m", {"fleetdeck": meta, "hooks": HOOKS})
    with pytest.raises(ValueError, match=why):
        policy._load_settings_profile("m")


def test_false_marker_keeps_the_rule():
    _write("f", {"fleetdeck": {"test_profile": False}, "hooks": OPEN_HOOKS})
    with pytest.raises(ValueError, match="onFailure"):
        policy._load_settings_profile("f")


def test_lift_variable_applies_to_profiles_too(monkeypatch):
    _write("broad", {"permissions": {"allow": ["Bash(*)"]}})
    monkeypatch.setenv("FLEETDECK_ALLOW_UNRESTRICTED_BASH", "1")
    assert policy._load_settings_profile("broad")["permissions"]["allow"] == ["Bash(*)"]


def test_files_others_can_write_are_refused():
    _write("open", {"hooks": HOOKS}, mode=0o666)
    with pytest.raises(ValueError, match="writable by group or others"):
        policy._load_settings_profile("open")
    (PROFILES / "open.json").chmod(0o600)
    PROFILES.chmod(0o777)
    try:
        with pytest.raises(ValueError, match="writable by group or others"):
            policy._load_settings_profile("open")
    finally:
        PROFILES.chmod(0o700)


def test_invalid_json_and_oversize_are_refused():
    _write("broken", "{not json")
    with pytest.raises(ValueError, match="not valid JSON"):
        policy._load_settings_profile("broken")
    _write("big", {"hooks": {"PreToolUse": [{"matcher": "x" * 70000, "hooks": []}]}})
    with pytest.raises(ValueError, match="larger than"):
        policy._load_settings_profile("big")


def test_listing_for_self_check():
    _write("ok", {"hooks": HOOKS})
    _write("bad", {"permissions": {"defaultMode": "bypassPermissions"}})
    (PROFILES / "notes.txt").write_text("ignored")
    got = policy._list_settings_profiles()
    assert got["dir"] == str(PROFILES) and got["profiles"] == ["ok"]
    assert list(got["refused"]) == ["bad"] and "bypassPermissions" in got["refused"]["bad"]
    shutil.rmtree(PROFILES)
    assert policy._list_settings_profiles() == {"dir": str(PROFILES), "profiles": [], "test_profiles": [], "refused": {}}
    PROFILES.mkdir(mode=0o700)


def test_self_check_config_shows_profiles():
    _write("ok", {"hooks": HOOKS})
    cfg = tools._config_report()["settings_profiles"]
    assert cfg["from"] == "FLEETDECK_SETTINGS_PROFILES" and cfg["value"]["profiles"] == ["ok"]


# --- argv assembly (launch stubbed) --------------------------------------------------------------------------------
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
    return tools.open_cli_window(PROMPT, cwd=str(TMP), name="win", wait_seconds=0, wait_reply_seconds=0,
                                 notify=False, **kw)


def test_profile_is_passed_inline_as_one_argument(launch):
    data = {"hooks": HOOKS, "permissions": {"ask": ["Bash(git push *)"]}}
    _write("hooktest", data)
    r = _open(settings_profile="hooktest")
    argv = launch["popen"][-1]
    i = argv.index("--settings")
    assert json.loads(argv[i + 1]) == data, "the profile is one argv element holding the JSON"
    assert argv.index("--") > i + 1 and argv[argv.index("--") + 1].startswith(PROMPT + "\n\n(fleetdeck sender:"), \
        "settings come before the prompt"
    assert r["settings_profile"] == "hooktest"
    log = next(kw for e, kw in launch["log"] if e == "open_window")
    assert log["settings_profile"] == "hooktest" and "<settings:hooktest>" in log["argv"]
    assert argv[i + 1] not in log["argv"], "the settings JSON isn't logged, only the profile name"


def test_no_profile_means_no_settings_argument(launch):
    r = _open()
    assert "--settings" not in launch["popen"][-1] and "settings_profile" not in r
    assert next(kw for e, kw in launch["log"] if e == "open_window")["settings_profile"] is None


def test_refused_profile_opens_nothing(launch):
    _write("bad", {"permissions": {"defaultMode": "bypassPermissions"}})
    with pytest.raises(ValueError, match="bypassPermissions"):
        _open(settings_profile="bad")
    with pytest.raises(ValueError, match="No settings profile"):
        _open(settings_profile="absent")
    assert launch["popen"] == [] and not [e for e, _ in launch["log"] if e == "open_window"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
