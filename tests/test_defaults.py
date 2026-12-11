"""Default working folder (falls back to home when ~/Projects / CLAUDE_CLI_MCP_CWD is missing).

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
os.environ.update(HOME=str(TMP / "home"), CLAUDE_CLI_MCP_PROJECTS_DIR=str(TMP / "projects"),
                  CLAUDE_CLI_MCP_REGISTRY_DIR=str(TMP / "reg"), CLAUDE_CLI_MCP_STATE=str(TMP / "state"),
                  CLAUDE_CLI_MCP_NO_FALLBACK="1")
for k in ("CLAUDE_CLI_MCP_CWD", "CLAUDE_CLI_MCP_ALLOWED_ROOTS", "CLAUDE_CLI_MCP_CLAUDE_BIN", "CLAUDE_CLI_MCP_NOTIFY"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules.pop("server", None)
import server  # noqa: E402

ENV = dict(os.environ)
HOME = TMP / "home"


@pytest.fixture
def projects():
    p = HOME / "Projects"
    p.mkdir(exist_ok=True)
    yield p
    p.rmdir()


def test_default_is_projects_when_it_exists(projects):
    assert server.DEFAULT_CWD == str(projects)
    assert server._default_cwd() == str(projects)
    assert server._default_cwd_info() == {"configured": str(projects), "used": str(projects), "fallback": False}
    assert server._check_cwd(None) == projects


def test_falls_back_to_home_when_missing():
    assert not (HOME / "Projects").exists()
    info = server._default_cwd_info()
    assert info["used"] == str(HOME) and info["fallback"] is True and "doesn't exist" in info["note"]
    assert server._check_cwd(None) == HOME
    assert server.suggest_window_setup("x")["default_cwd_note"] == info["note"]
    assert server.self_check()["default_cwd"]["fallback"] is True


def test_run_task_reports_the_fallback(monkeypatch):
    monkeypatch.setattr(server, "_start", lambda prompt, cwd, *a: started.append(cwd) or "t1")
    monkeypatch.setattr(server, "_wait", lambda task_id, w: {"task_id": task_id, "status": "done"})
    started = []
    r = server.run_task("hi", wait_seconds=0, notify=False)
    assert started == [str(HOME)] and "cwd_note" in r
    r = server.run_task("hi", cwd=str(HOME), wait_seconds=0, notify=False)
    assert "cwd_note" not in r


def test_no_note_with_projects(projects, monkeypatch):
    monkeypatch.setattr(server, "_start", lambda *a: "t1")
    monkeypatch.setattr(server, "_wait", lambda task_id, w: {"status": "done"})
    assert "cwd_note" not in server.run_task("hi", wait_seconds=0, notify=False)
    assert "default_cwd_note" not in server.suggest_window_setup("x")


def test_claude_bin_env(monkeypatch, tmp_path):
    fake = tmp_path / "my-claude"
    fake.write_text("#!/bin/sh\necho '9.8.7 (Claude Code)'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CLI_MCP_CLAUDE_BIN", str(fake))
    assert server._claude_bin() == str(fake)
    assert server._cli_version() == "9.8.7"  # not a versions/<x.y.z> path → asks the binary
    sc = server.self_check()
    assert sc["claude_binary"] is True and sc["claude_binary_path"] == {"path": str(fake), "from": "CLAUDE_CLI_MCP_CLAUDE_BIN"}
    argv = []
    monkeypatch.setattr(server.subprocess, "Popen", lambda a, **kw: argv.append(a) or (_ for _ in ()).throw(OSError("stop")))
    with pytest.raises(OSError):
        server._start("hi", str(HOME), None, None, None, None)
    assert argv[0][0] == str(fake)


def test_claude_bin_env_missing_file(monkeypatch):
    monkeypatch.setenv("CLAUDE_CLI_MCP_CLAUDE_BIN", "~/nope/claude")
    assert server._claude_bin() == str(HOME / "nope/claude")
    sc = server.self_check()
    assert sc["claude_binary"] is False and sc["status"] != "ok"


def test_claude_bin_default_without_env(monkeypatch):
    monkeypatch.delenv("CLAUDE_CLI_MCP_CLAUDE_BIN", raising=False)
    monkeypatch.setattr(server.shutil, "which", lambda b: None)
    assert server._claude_bin_source() == (str(HOME / ".local/bin/claude"), "default")


def test_server_code_up_to_date():
    sc = server.self_check()["server_code"]
    assert sc["up_to_date"] is True and sc["loaded_file_sha256"] == sc["current_file_sha256"] and "note" not in sc


def test_server_code_stale(monkeypatch):
    monkeypatch.setitem(server._LOADED_CODE, "file_sha256", "000000000000")
    monkeypatch.setitem(server._LOADED_CODE, "commit", "abc1234")
    sc = server.self_check()["server_code"]
    assert sc["up_to_date"] is False and "Restart the MCP client" in sc["note"] and sc["loaded_commit"] == "abc1234"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
