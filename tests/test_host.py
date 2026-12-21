"""fleetdeck/host.py: telling whether this server runs inside a Claude Code session, from the environment and the
ancestor processes. Uses a fake /proc tree and registry folder in a temporary directory — no real process is read.

    uv run pytest tests/test_host.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]
from fleetdeck import host  # noqa: E402

SID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@pytest.fixture
def tree():
    root = Path(tempfile.mkdtemp(prefix="fdhost-"))
    proc, reg, bins = root / "proc", root / "reg", root / "bin"
    for d in (proc, reg, bins):
        d.mkdir()

    def add(pid, ppid, exe, comm="x", cmdline=()):
        d = proc / str(pid)
        d.mkdir()
        (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 1234 0 0")
        target = bins / exe
        target.touch()
        os.symlink(target, d / "exe")
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in cmdline))
    return proc, reg, add


def test_desktop_chain_is_not_claude_code(tree):
    proc, reg, add = tree
    add(100, 1, "claude-desktop")
    add(200, 100, "disclaimer")
    add(300, 200, "uv")
    add(400, 300, "python3")
    assert host.detect(env={}, proc=proc, registry=reg, pid=400) is None


def test_env_alone_is_enough_and_names_only(tree):
    proc, reg, add = tree
    add(400, 1, "python3")
    got = host.detect(env={"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SID.upper()}, proc=proc, registry=reg, pid=400)
    assert got == {"session_id": SID, "signs": ["CLAUDECODE", "CLAUDE_CODE_SESSION_ID"]}


def test_registered_ancestor_gives_the_session(tree):
    proc, reg, add = tree
    add(100, 1, "2.1.353")
    add(300, 100, "uv")
    add(400, 300, "python3")
    (reg / "100.json").write_text(json.dumps({"pid": 100, "sessionId": SID, "procStart": "1234"}))
    assert host.detect(env={}, proc=proc, registry=reg, pid=400) == {"session_id": SID, "signs": ["ancestor:registered"]}


@pytest.mark.parametrize("exe, cmdline, inside", [
    ("claude", (), True), ("2.1.353", (), True),
    ("node", ("node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"), True),
    ("node", ("node", "/usr/bin/some-other-client"), False), ("code", (), False),
])
def test_unregistered_ancestor_by_executable(tree, exe, cmdline, inside):
    proc, reg, add = tree
    add(100, 1, exe, cmdline=cmdline)
    add(400, 100, "python3")
    got = host.detect(env={}, proc=proc, registry=reg, pid=400)
    assert (got == {"session_id": None, "signs": ["ancestor:claude"]}) if inside else got is None


def test_unreadable_proc_is_not_claude_code(tree):
    proc, reg, _ = tree
    assert host.detect(env={}, proc=proc, registry=reg, pid=999) is None
