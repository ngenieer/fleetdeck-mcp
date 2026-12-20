"""Run by a person in a terminal (stdin is a TTY), `fleetdeck-mcp` prints how to register it and exits 0 instead of
waiting for MCP input; run by a client (stdin is a pipe) it serves as before. --stdio forces serving, --version
prints the version. The server is always a subprocess; no window is opened."""
import json
import os
import pty
import signal
import subprocess

from test_clean_exit import ROOT, _cmd, _env, _finish, _start


def _run_on_tty(tmp_path, *args: str) -> subprocess.CompletedProcess:
    master, slave = pty.openpty()
    try:
        return subprocess.run(_cmd(*args), cwd=ROOT, env=_env(tmp_path), stdin=slave, capture_output=True,
                              text=True, timeout=60)
    finally:
        os.close(slave)
        os.close(master)


def test_tty_prints_hint_and_exits_without_serving(tmp_path):
    r = _run_on_tty(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "is an MCP server" in r.stdout
    assert "claude mcp add fleetdeck -- uvx fleetdeck-mcp" in r.stdout
    assert "claude_desktop_config.json" in r.stdout
    assert r.stdout.index("Claude Desktop:") < r.stdout.index("Claude Code:")  # Desktop listed first
    assert "one server per session" in r.stdout
    assert "Self-check: " in r.stdout and "Claude Code" in r.stdout
    assert "--stdio" in r.stdout
    assert "startup_self_check" not in r.stderr  # the server's background startup never ran
    assert "Traceback" not in r.stderr


def test_pipe_serves_mcp_as_before(tmp_path):
    p = _start(tmp_path)
    req = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
           "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    p.stdin.write((json.dumps(req) + "\n").encode())
    p.stdin.flush()
    line = p.stdout.readline()
    resp = json.loads(line)
    assert resp["id"] == 1 and resp["result"]["serverInfo"]["name"]
    p.stdin.close()
    rc, err = _finish(p)
    assert rc == 0 and "Traceback" not in err, err


def test_stdio_flag_serves_even_on_a_tty(tmp_path):
    master, slave = pty.openpty()
    try:
        p = _start(tmp_path, "--stdio", stdin=slave)  # _start waits until the server's startup check has logged
        p.send_signal(signal.SIGTERM)
        rc, err = _finish(p)
    finally:
        os.close(slave)
        os.close(master)
    assert rc == -signal.SIGTERM and "Traceback" not in err, err
    assert "is an MCP server" not in err


def test_version(tmp_path):
    r = subprocess.run(_cmd("--version"), cwd=ROOT, env=_env(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0
    assert r.stdout.startswith("fleetdeck-mcp ") and r.stdout.split()[1][0].isdigit()


def test_help(tmp_path):
    r = subprocess.run(_cmd("--help"), cwd=ROOT, env=_env(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "--stdio" in r.stdout and "--version" in r.stdout
