"""Live tests: open a real window with the real Claude Code and terminal, then message it through the inbox socket.
Skipped unless CLAUDE_CLI_MCP_LIVE_TESTS=1 (never in CI). They cost a few haiku turns and open a window on your screen
(or a tmux window), which is closed at the end. Messages go only to the window these tests opened.

    CLAUDE_CLI_MCP_LIVE_TESTS=1 uv run pytest -m live
"""
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("CLAUDE_CLI_MCP_LIVE_TESTS") != "1", reason="set CLAUDE_CLI_MCP_LIVE_TESTS=1 to run live tests"),
    pytest.mark.skipif(not shutil.which("claude"), reason="claude is not installed"),
]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.modules.pop("server", None)
import server  # noqa: E402

ENV = dict(os.environ)


@pytest.fixture(scope="module")
def window():
    r = server.open_cli_window("Reply with exactly one word: PONG", cwd=str(ROOT), name=f"ccm-live-test {os.getpid()}",
                               model="haiku", placement="window", wait_seconds=40, wait_reply_seconds=50, notify=False)
    try:
        yield r
    finally:
        entry = server._registry_entry(r["session_id"])
        if entry:  # close only the window this test opened
            os.kill(entry["pid"], 15)
            for _ in range(20):
                if not server._registry_entry(r["session_id"]):
                    break
                time.sleep(0.5)


def test_open_window_answers(window):
    assert window["opened"] is True, window
    assert window["terminal_adapter"] in server.TERMINAL_ADAPTERS + ("custom",)
    assert window["reply_status"] == "done" and "PONG" in window["reply"], window


def test_socket_delivery_to_own_window(window):
    if server._delivery_mode() == "helper":
        pytest.skip("CLAUDE_CLI_MCP_DELIVERY=helper")
    opt = next(o for o in server._window_options() if o["sid"] == window["session_id"])
    msg = "Reply with exactly one word: PONG-2"
    t0 = time.time()
    r = server._deliver(opt, msg, 20)
    assert r["delivered"] and r["via"] == "socket", r
    assert time.time() - t0 < 5
    reply = server._wait_reply(window["session_id"], msg, t0 - 1, 50)
    assert reply.get("reply_status") == "done" and "PONG-2" in reply.get("reply", ""), reply


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-m", "live"]))
