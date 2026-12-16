"""Default working folder (falls back to home when ~/Projects / FLEETDECK_CWD is missing).

    uv run pytest tests/test_defaults.py
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-defaults-")).resolve()
for d in ("projects/p", "reg", "state", "home"):
    (TMP / d).mkdir(parents=True)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"),
                  FLEETDECK_NO_FALLBACK="1")
for k in ("FLEETDECK_CWD", "FLEETDECK_ALLOWED_ROOTS", "FLEETDECK_CLAUDE_BIN", "FLEETDECK_NOTIFY"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import policy, state, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)
HOME = TMP / "home"


@pytest.fixture
def projects():
    p = HOME / "Projects"
    p.mkdir(exist_ok=True)
    yield p
    p.rmdir()


def test_default_is_projects_when_it_exists(projects):
    assert state.DEFAULT_CWD == str(projects)
    assert state._default_cwd() == str(projects)
    assert state._default_cwd_info() == {"configured": str(projects), "used": str(projects), "fallback": False}
    assert policy._check_cwd(None) == projects


def test_falls_back_to_home_when_missing():
    assert not (HOME / "Projects").exists()
    info = state._default_cwd_info()
    assert info["used"] == str(HOME) and info["fallback"] is True and "doesn't exist" in info["note"]
    assert policy._check_cwd(None) == HOME
    assert tools.suggest_window_setup("x")["default_cwd_note"] == info["note"]
    assert tools.self_check()["default_cwd"]["fallback"] is True


def test_run_task_reports_the_fallback(monkeypatch):
    monkeypatch.setattr(claude, "_start", lambda prompt, cwd, *a: started.append(cwd) or "t1")
    monkeypatch.setattr(claude, "_wait", lambda task_id, w: {"task_id": task_id, "status": "done"})
    started = []
    r = tools.run_task("hi", wait_seconds=0, notify=False)
    assert started == [str(HOME)] and "cwd_note" in r
    r = tools.run_task("hi", cwd=str(HOME), wait_seconds=0, notify=False)
    assert "cwd_note" not in r


def test_no_note_with_projects(projects, monkeypatch):
    monkeypatch.setattr(claude, "_start", lambda *a: "t1")
    monkeypatch.setattr(claude, "_wait", lambda task_id, w: {"status": "done"})
    assert "cwd_note" not in tools.run_task("hi", wait_seconds=0, notify=False)
    assert "default_cwd_note" not in tools.suggest_window_setup("x")


def test_claude_bin_env(monkeypatch, tmp_path):
    fake = tmp_path / "my-claude"
    fake.write_text("#!/bin/sh\necho '9.8.7 (Claude Code)'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("FLEETDECK_CLAUDE_BIN", str(fake))
    assert claude._claude_bin() == str(fake)
    assert claude._cli_version() == "9.8.7"  # not a versions/<x.y.z> path → asks the binary
    sc = tools.self_check()
    assert sc["claude_binary"] is True and sc["claude_binary_path"] == {"path": str(fake), "from": "FLEETDECK_CLAUDE_BIN"}
    argv = []
    monkeypatch.setattr(terminals.subprocess, "Popen", lambda a, **kw: argv.append(a) or (_ for _ in ()).throw(OSError("stop")))
    with pytest.raises(OSError):
        claude._start("hi", str(HOME), None, None, None, None)
    assert argv[0][0] == str(fake)


def test_claude_bin_env_missing_file(monkeypatch):
    monkeypatch.setenv("FLEETDECK_CLAUDE_BIN", "~/nope/claude")
    assert claude._claude_bin() == str(HOME / "nope/claude")
    sc = tools.self_check()
    assert sc["claude_binary"] is False and sc["status"] != "ok"


def test_claude_bin_default_without_env(monkeypatch):
    monkeypatch.delenv("FLEETDECK_CLAUDE_BIN", raising=False)
    monkeypatch.setattr(terminals.shutil, "which", lambda b: None)
    assert claude._claude_bin_source() == (str(HOME / ".local/bin/claude"), "default")


def test_server_code_up_to_date():
    sc = tools.self_check()["server_code"]
    assert sc["up_to_date"] is True and sc["loaded_file_sha256"] == sc["current_file_sha256"] and "note" not in sc


def test_server_code_stale(monkeypatch):
    monkeypatch.setitem(state._LOADED_CODE, "file_sha256", "000000000000")
    monkeypatch.setitem(state._LOADED_CODE, "commit", "abc1234")
    sc = tools.self_check()["server_code"]
    assert sc["up_to_date"] is False and "Restart the MCP client" in sc["note"] and "fleetdeck package" in sc["note"] and sc["loaded_commit"] == "abc1234"


def test_legacy_env_names():
    old = "CLAUDE_" "CLI_MCP_"
    env = {old + "CWD": "/a", old + "CONFIRM": "auto", "FLEETDECK_CONFIRM": "client-approval", "OTHER": "x"}
    r = state._apply_legacy_env(env)
    assert env["FLEETDECK_CWD"] == "/a"  # copied to the new name
    assert env["FLEETDECK_CONFIRM"] == "client-approval"  # the new name wins
    assert r == {"used": [old + "CWD"], "ignored": [old + "CONFIRM"]}


def test_legacy_env_warning_in_self_check(monkeypatch):
    monkeypatch.setattr(state, "_LEGACY_ENV", {"used": ["CLAUDE_" "CLI_MCP_CONFIRM"], "ignored": []})
    w = tools.self_check()["legacy_env_warning"]
    assert w["used"] == ["CLAUDE_" "CLI_MCP_CONFIRM"] and "FLEETDECK_" in w["note"]
    monkeypatch.setattr(state, "_LEGACY_ENV", {"used": [], "ignored": []})
    assert "legacy_env_warning" not in tools.self_check()


def test_state_dir_keeps_pre_rename_folder():
    root = HOME / ".local/state"
    assert state._default_state_root() == root / "fleetdeck"
    (root / "claude-cli-mcp").mkdir(parents=True)
    assert state._default_state_root() == root / "claude-cli-mcp"  # only the old one exists → keep using it
    (root / "fleetdeck").mkdir()
    assert state._default_state_root() == root / "fleetdeck"
    (root / "fleetdeck").rmdir()
    (root / "claude-cli-mcp").rmdir()


def test_compat_shim_exports_main():
    import importlib.util
    spec = importlib.util.spec_from_file_location("shim", Path(__file__).resolve().parents[1] / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main.__module__ == "fleetdeck.tools" and mod.main.__code__.co_filename == tools.main.__code__.co_filename


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
