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


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
