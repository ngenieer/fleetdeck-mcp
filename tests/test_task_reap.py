"""A finished run_task process is reaped even if nobody asks for its status (it used to stay a zombie of the server
until get_task/list_tasks/deck_status polled it), and its result is still reported afterwards.

    uv run pytest tests/test_task_reap.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-reap-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
FAKE = TMP / "fake-claude"
FAKE.write_text('#!/bin/sh\n'
                'printf \'{"result": "PONG", "is_error": false, "session_id": "s-1", "num_turns": 1, '
                '"duration_ms": 10, "total_cost_usd": 0}\'\n')
FAKE.chmod(0o755)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"),
                  FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"),
                  FLEETDECK_NO_FALLBACK="1", FLEETDECK_CLAUDE_BIN=str(FAKE))
os.environ.pop("FLEETDECK_NOTIFY", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck.agents import claude  # noqa: E402


def _proc_state(pid: int) -> str | None:
    """The process state letter from /proc (Z = zombie), or None once it is reaped."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return None


def test_finished_task_is_reaped_without_polling(monkeypatch):
    # set again here: other test files change os.environ when pytest imports them, and the real claude must never run
    monkeypatch.setenv("FLEETDECK_CLAUDE_BIN", str(FAKE))
    assert claude._claude_bin() == str(FAKE)
    task_id = claude._start("hello", str(TMP), None, None, None, None)
    p = claude._procs[task_id]
    deadline = time.time() + 10
    while _proc_state(p.pid) is not None and time.time() < deadline:
        time.sleep(0.05)  # don't call poll()/_status: only the background reaper may wait for it
    assert _proc_state(p.pid) is None, "finished task left as a zombie"
    assert p.returncode == 0
    st = claude._status(task_id)  # the result is still there after the reap
    assert st["status"] == "done" and st["result"] == "PONG" and st["session_id"] == "s-1", st
    assert claude._procs[task_id] is p, "the Popen object stays, so pid reuse can't make it look running"
