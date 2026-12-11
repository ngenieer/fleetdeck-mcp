"""Live tests: open a real window with the real Claude Code and terminal, then message it through the inbox socket.
Skipped unless FLEETDECK_LIVE_TESTS=1 (never in CI). They cost a few haiku turns and open a window on your screen
(or a tmux window), which is closed at the end. Messages go only to the window these tests opened.

    FLEETDECK_LIVE_TESTS=1 uv run pytest -m live
"""
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("FLEETDECK_LIVE_TESTS") != "1", reason="set FLEETDECK_LIVE_TESTS=1 to run live tests"),
    pytest.mark.skipif(not shutil.which("claude"), reason="claude is not installed"),
]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import policy, state, terminals, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)


@pytest.fixture(scope="module")
def window():
    r = tools.open_cli_window("Reply with exactly one word: PONG", cwd=str(ROOT), name=f"ccm-live-test {os.getpid()}",
                               model="haiku", placement="window", wait_seconds=40, wait_reply_seconds=50, notify=False)
    try:
        yield r
    finally:
        entry = claude._registry_entry(r["session_id"])
        if entry:  # close only the window this test opened
            os.kill(entry["pid"], 15)
            for _ in range(20):
                if not claude._registry_entry(r["session_id"]):
                    break
                time.sleep(0.5)


def test_open_window_answers(window):
    assert window["opened"] is True, window
    assert window["terminal_adapter"] in terminals.TERMINAL_ADAPTERS + ("custom",)
    assert window["reply_status"] == "done" and "PONG" in window["reply"], window


def test_socket_delivery_to_own_window(window):
    if claude._delivery_mode() == "helper":
        pytest.skip("FLEETDECK_DELIVERY=helper")
    opt = next(o for o in claude._window_options() if o["sid"] == window["session_id"])
    msg = "Reply with exactly one word: PONG-2"
    t0 = time.time()
    r = claude._deliver(opt, msg, 20)
    assert r["delivered"] and r["via"] == "socket", r
    assert time.time() - t0 < 5
    reply = claude._wait_reply(window["session_id"], msg, t0 - 1, 50)
    assert reply.get("reply_status") == "done" and "PONG-2" in reply.get("reply", ""), reply


def test_close_window_opened_by_fleetdeck(monkeypatch):
    """Open a disposable window, then close it the normal way through close_cli_window."""
    import asyncio

    r = tools.open_cli_window("Reply with exactly one word: BYE", cwd=str(ROOT), name=f"ccm-close-test {os.getpid()}",
                               model="haiku", placement="window", wait_seconds=40, wait_reply_seconds=50, notify=False)
    sid = r["session_id"]
    entry = claude._registry_entry(sid)
    try:
        assert r["opened"] is True and r["reply_status"] == "done", r
        for _ in range(20):  # wait until the window reports idle
            if (claude._registry_entry(sid) or {}).get("status") == "idle":
                break
            time.sleep(0.5)
        transcript = claude._resolve_session(sid)
        monkeypatch.setattr(state, "CONFIRM_MODE", "client-approval")
        monkeypatch.setattr(policy, "_form_elicitation_supported", lambda ctx: False)

        class Ctx:
            session = None

        opt = next(o for o in claude._window_options() if o["sid"] == sid)
        out = asyncio.run(tools.close_cli_window(Ctx(), target=sid, target_label=opt["label"]))
        assert out["closed"] is True and out["method"] == "SIGTERM" and out["transcript_kept"] is True, out
        assert not claude._pid_alive(entry["pid"], str(entry["procStart"]))
        assert transcript.exists() and sid not in claude._open_sessions_registry()
        assert out["resume"].endswith(f"claude --resume {sid}")
        print("close result:", {k: out.get(k) for k in ("method", "exit_ms", "registry", "terminal", "terminal_note")})
    finally:
        e = claude._registry_entry(sid)
        if e and claude._pid_alive(e["pid"], str(e["procStart"])):
            os.kill(e["pid"], 15)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-m", "live"]))
