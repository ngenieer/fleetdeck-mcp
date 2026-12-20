"""Stopping the server started by hand (`uvx fleetdeck-mcp` in a terminal): one Ctrl+C or SIGTERM, or the client
closing stdin, ends it quickly and without a traceback. The MCP SDK reads stdin in a non-daemon AnyIO worker thread
that stays blocked in readline(), so before the fix a Ctrl+C needed pressing again and printed two tracebacks."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _env(tmp_path: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env.update({
        "FLEETDECK_STATE": str(tmp_path / "state"),
        "FLEETDECK_CWD": str(tmp_path),
        "FLEETDECK_NOTIFY": "off",
        "HOME": str(tmp_path / "home"),  # no real config, registry or windows
        "PYTHONUNBUFFERED": "1",
    })
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


def _cmd(*args: str) -> list[str]:
    return [sys.executable, "-c", "from fleetdeck.tools import main; main()", *args]


def _start(tmp_path: Path, *args: str, stdin=subprocess.PIPE) -> subprocess.Popen:
    p = subprocess.Popen(_cmd(*args), cwd=ROOT, env=_env(tmp_path),
                         stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    # wait until it is serving: the background startup check logs to stderr soon after mcp.run() starts
    deadline = time.time() + 20
    os.set_blocking(p.stderr.fileno(), False)
    buf = b""
    while time.time() < deadline and b"startup_self_check" not in buf:
        try:
            buf += p.stderr.read() or b""
        except BlockingIOError:
            pass
        assert p.poll() is None, buf.decode(errors="replace")
        time.sleep(0.05)
    os.set_blocking(p.stderr.fileno(), True)
    time.sleep(0.3)
    p._early_stderr = buf  # type: ignore[attr-defined]
    return p


def _finish(p: subprocess.Popen) -> tuple[int, str]:
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        err = p._early_stderr + p.stderr.read()
        pytest.fail(f"server did not exit within 5 s; stderr:\n{err.decode(errors='replace')}")
    err = p._early_stderr + p.stderr.read()
    for f in (p.stdin, p.stdout, p.stderr):
        if f is not None and not f.closed:
            f.close()
    return p.returncode, err.decode(errors="replace")


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_one_signal_exits_quietly(tmp_path, sig):
    p = _start(tmp_path)
    p.send_signal(sig)
    rc, err = _finish(p)
    assert "Traceback" not in err and "KeyboardInterrupt" not in err, err
    assert rc == -sig  # killed by that signal: a shell shows 130 / 143


def test_stdin_eof_exits_quietly(tmp_path):
    p = _start(tmp_path)
    p.stdin.close()
    rc, err = _finish(p)
    assert "Traceback" not in err, err
    assert rc == 0
