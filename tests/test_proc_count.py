"""self_check's count of running Claude Code processes, against a fake /proc tree (no real processes are read).
Checks: only Claude Code's own executable counts (native binary or the JS runtime of an npm/bun install) — a script
that is merely named claude doesn't; -p and mcp serve don't; processes with no live registry entry are listed as
unregistered_claude_procs with pid, start time, folder, host and kind, and without argument values."""
import json
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="fdproc-"))
for k in [k for k in os.environ if k.startswith(("FLEETDECK_", "CLAUDE_" "CLI_MCP_"))]:
    del os.environ[k]
os.environ["FLEETDECK_APPROVAL_DESKTOP"] = "off"  # never a real approval dialog during tests
os.environ["FLEETDECK_STATE"] = str(TMP / "state")
os.environ["FLEETDECK_REGISTRY_DIR"] = str(TMP / "sessions")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
import pytest  # noqa: E402

from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run


@pytest.fixture(autouse=True, scope="module")
def _cleanup():
    yield
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
PROC = TMP / "proc"
BTIME = 1_800_000_000
HZ = os.sysconf("SC_CLK_TCK")
SECRET = "do-not-leak-this-prompt"


def _proc(pid: int, comm: str, exe: str, argv: list[str], start_s: int = 100, cwd: str | None = None) -> None:
    d = PROC / str(pid)
    d.mkdir(parents=True)
    (d / "comm").write_text(comm + "\n")
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (d / "exe").symlink_to(exe)
    fields = ["S", "1"] + ["0"] * 17 + [str(start_s * HZ)] + ["0"] * 10  # field 22 (starttime) is index 19 after ")"
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")
    if cwd:
        (d / "cwd").symlink_to(cwd)


def _setup(monkeypatch, registered: set[int], hosts: dict[int, str] | None = None):
    PROC.mkdir(parents=True, exist_ok=True)
    (PROC / "stat").write_text(f"cpu 1 2 3\nbtime {BTIME}\n")
    home = str(Path.home())
    _proc(101, "claude", "/opt/claude/versions/2.1.345", ["claude", "--session-id", "x"], cwd=home + "/Projects/a")
    _proc(102, "claude", "/usr/bin/python3.12", ["/usr/bin/python3", "/tmp/x/bin/claude", "--name", SECRET])
    _proc(103, "claude", "/opt/claude/versions/2.1.345", ["claude", "-p", SECRET])
    _proc(104, "claude", "/usr/bin/node", ["claude", "--output-format=stream-json", "--input-format", "stream-json",
                                           "--model", SECRET], start_s=250, cwd="/srv/app")
    _proc(105, "claude", "/opt/claude/versions/2.1.340 (deleted)", ["claude", "--resume", SECRET], start_s=400)
    _proc(106, "bash", "/usr/bin/bash", ["bash"])
    _proc(107, "claude", "/opt/claude/claude", ["claude", "mcp", "serve"])
    _proc(108, "claude", "/opt/claude/claude", ["claude", "--settings", SECRET], cwd=home + "/Projects/b")
    monkeypatch.setattr(claude, "_PROC", PROC)
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: {f"s{p}": {"pid": p} for p in registered})
    monkeypatch.setattr(claude, "_host_app", lambda pid: (hosts or {}).get(pid))


def _teardown():
    import shutil
    shutil.rmtree(PROC, ignore_errors=True)


def test_only_claude_code_itself_counts(monkeypatch):
    _setup(monkeypatch, registered={101})
    try:
        # 101 native, 104 node (npm), 105 native replaced by an update, 108 native named claude
        assert sorted(claude._interactive_claude_pids()) == [101, 104, 105, 108]
        assert not claude._is_claude_exe(PROC / "102")  # python script named claude
        assert not claude._is_claude_exe(PROC / "999")  # gone
    finally:
        _teardown()


def test_unregistered_listed_with_kind_and_no_argument_values(monkeypatch):
    _setup(monkeypatch, registered={101}, hosts={105: "Claude Desktop", 108: "Ptyxis terminal"})
    try:
        rows = claude._unregistered_claude_procs(claude._interactive_claude_pids())
        assert [r["pid"] for r in rows] == [104, 105, 108]
        by = {r["pid"]: r for r in rows}
        assert by[104]["kind"] == "sdk" and by[104]["cwd"] == "/srv/app"
        assert by[105]["kind"] == "desktop_internal" and by[105]["host"] == "Claude Desktop" and by[105]["cwd"] is None
        assert by[108]["kind"] == "interactive" and by[108]["cwd"] == "~/Projects/b"
        from datetime import datetime
        assert by[104]["started_at"] == datetime.fromtimestamp(BTIME + 250).isoformat(timespec="seconds")
        assert all(set(r) == {"pid", "started_at", "cwd", "host", "kind", "note"} for r in rows)
        assert SECRET not in json.dumps(rows)
    finally:
        _teardown()


def test_registry_health_keeps_keys_and_adds_unregistered(monkeypatch):
    regdir = TMP / "sessions"
    regdir.mkdir(exist_ok=True)
    (regdir / "101.json").write_text(json.dumps({"pid": 101, "sessionId": "s101", "procStart": "1"}))
    _setup(monkeypatch, registered={101, 104, 105, 108})
    try:
        h = claude._registry_health()
        assert {"status", "issues", "registry_files", "valid", "interactive_claude_procs"} <= set(h)
        assert h["interactive_claude_procs"] == 4 and h["unregistered_claude_procs"] == [] and h["status"] == "ok"
    finally:
        _teardown()
        (regdir / "101.json").unlink()
