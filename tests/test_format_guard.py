"""Format-detection regression test — swaps in fake folders and never touches the real ~/.claude.

    .venv/bin/python tests/test_format_guard.py

Does not start a helper session (claude -p) (the fallback path is disabled with CLAUDE_CLI_MCP_NO_FALLBACK).
"""
import json
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-test-"))
(TMP / "projects/p").mkdir(parents=True)
(TMP / "reg_bad").mkdir()
(TMP / "state").mkdir()
os.environ.update(
    CLAUDE_CLI_MCP_PROJECTS_DIR=str(TMP / "projects"),
    CLAUDE_CLI_MCP_REGISTRY_DIR=str(TMP / "reg_bad"),
    CLAUDE_CLI_MCP_STATE=str(TMP / "state"),
    CLAUDE_CLI_MCP_NO_FALLBACK="1",
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules.pop("server", None)  # each test file gets its own server module (paths are read at import)
import server  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run

TS = "2026-12-10T12:00:00.000Z"
GOOD = [{"type": "user", "message": {"content": "hello"}, "timestamp": TS, "cwd": "/x"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}, "timestamp": TS}] * 15
PEER = {"type": "user", "isMeta": True, "timestamp": TS, "message": {"content": "wrapped"},
        "origin": {"kind": "peer", "name": "other", "body": "message from another session"}}


def write(sid, recs, raw=()):
    with open(TMP / f"projects/p/{sid}.jsonl", "w") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        for x in raw:
            f.write(x + "\n")


write("11111111-1111-1111-1111-111111111111", GOOD + [PEER])
write("22222222-2222-2222-2222-222222222222",
      [{"type": "human_turn", "msg": {"body": "x"}, "timestamp": TS}] * 30)
write("33333333-3333-3333-3333-333333333333",
      GOOD[:20] + [{"type": "assistant", "message": {"content": "plain text"}, "timestamp": TS}] * 10, ["{broken"] * 3)
json.dump({"process": 1}, open(TMP / "reg_bad/1.json", "w"))



def check(label, cond):
    assert cond, label


# --- format guard ---
def test_format_guard():
    r = server.read_cli_session("11111111")
    check("a normal transcript reads without a warning", "format_warning" not in r)
    check("peer messages show up as role=peer", any(i["role"] == "peer" for i in r["items"]))

    try:
        server.read_cli_session("22222222")
        check("a transcript with renamed record types is refused", False)
    except ValueError as e:
        check("a transcript with renamed record types is refused", "Could not recognize the transcript format" in str(e))

    r = server.read_cli_session("33333333")
    check("a partly changed transcript reads with a warning", "format_warning" in r)
    check("plain-text content still reads (no crash)", r["items"][-1]["text"] == "plain text")

    h = server._registry_health()
    check("registrations missing required fields are degraded/broken", h["status"] in ("degraded", "broken"))

    for bad in ("af3", "a title string", "00000000-0000-0000-0000-000000000000"):
        try:
            server._resolve_session(bad)
            check(f"invalid session ID refused: {bad}", False)
        except ValueError:
            check(f"invalid session ID refused: {bad}", True)

    sc = server.self_check()
    check("self_check reports the broken sample as broken", sc["transcripts"]["status"] == "broken")


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
