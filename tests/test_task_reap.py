"""A finished run_task process is reaped even if nobody asks for its status (it used to stay a zombie of the server
until get_task/list_tasks/deck_status polled it), and its result is still reported afterwards.

    uv run pytest tests/test_task_reap.py
"""
import os
import sys
import tempfile
import threading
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
    # The /proc entry goes when the reaper's waitpid returns, a moment before that thread sets p.returncode — reading
    # it right away was flaky (about 1 in 7 when run alone). Wait for the reaper thread to finish, not for /proc.
    reaper = next((t for t in threading.enumerate() if t.name == f"fleetdeck-reap-{p.pid}"), None)
    if reaper is not None:
        reaper.join(5)
    assert p.returncode == 0
    st = claude._status(task_id)  # the result is still there after the reap
    assert st["status"] == "done" and st["result"] == "PONG" and st["session_id"] == "s-1", st
    assert claude._procs[task_id] is p, "the Popen object stays, so pid reuse can't make it look running"


# ── cancel_task must never signal a process that merely reuses the task's pid ─────────────────────────────────────
SLOW = TMP / "slow-claude"
SLOW.write_text("#!/bin/sh\nexec sleep 30\n")
SLOW.chmod(0o755)


def _decoy():
    """An unrelated process in its own process group whose command line contains "claude" — what a reused pid can
    look like after a server restart (the older check only looked for "claude" in the command line)."""
    import subprocess
    return subprocess.Popen(["claude-decoy", "30"], executable="/bin/sleep", start_new_session=True)


def _task_as_if_after_restart(pid: int, proc_start: str | None) -> str:
    """A task record pointing at `pid`, with no Popen object in this server (as after a restart)."""
    import json
    task_id = time.strftime("%m%d-%H%M%S-") + os.urandom(3).hex()
    d = claude._task_dir(task_id)
    d.mkdir(parents=True)
    meta = {"pid": pid, "cwd": str(TMP), "prompt": "old task", "started_at": "2026-12-16T00:00:00",
            "started_ts": time.time() - 60}
    if proc_start is not None:
        meta["proc_start"] = proc_start
    (d / "meta.json").write_text(json.dumps(meta))
    (d / "stdout.json").write_text("")
    return task_id


def test_start_records_the_process_start_time(monkeypatch):
    import json
    monkeypatch.setenv("FLEETDECK_CLAUDE_BIN", str(SLOW))
    task_id = claude._start("hello", str(TMP), None, None, None, None)
    p = claude._procs[task_id]
    try:
        meta = json.loads((claude._task_dir(task_id) / "meta.json").read_text())
        assert meta["proc_start"] and meta["proc_start"] == claude._proc_start(p.pid)
        st = claude._cancel(task_id)  # the real task: same pid, same start time → still cancelled
        assert st["status"] == "cancelled", st
    finally:
        if p.poll() is None:
            p.kill()


def test_cancel_does_not_signal_a_reused_pid():
    decoy = _decoy()
    try:
        assert claude._proc_start(decoy.pid)
        task_id = _task_as_if_after_restart(decoy.pid, "1")  # the original task started at another time
        assert claude._status(task_id)["status"] != "running", "a reused pid must not look like the running task"
        claude._cancel(task_id)
        time.sleep(0.3)
        assert decoy.poll() is None, "cancel_task signalled an unrelated process that reused the task's pid"
        assert not (claude._task_dir(task_id) / "cancelled").exists()
    finally:
        decoy.kill()
        decoy.wait()


def test_old_task_records_without_a_start_time_keep_the_old_checks():
    decoy = _decoy()
    try:
        task_id = _task_as_if_after_restart(decoy.pid, None)
        assert claude._status(task_id)["status"] == "running"  # unchanged behavior for records made before the fix
    finally:
        decoy.kill()
        decoy.wait()
