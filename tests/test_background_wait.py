"""A window that ends its turn while background work it started is still running (ROADMAP §5): get_reply says
waiting_for_background instead of done, deck_status shows waiting_for_background (registry status "shell"), and the
completion watch keeps going (up to 60 minutes) until the answer that follows the background work's end.
Modeled on this repo's 12-16 window (02:03–02:27): a command run in the background whose completion notice opened a new
turn (02:18 → 02:26), one whose notice arrived mid-turn as a queued command (02:03 → 02:14), and one ended with TaskStop
(02:07). No real claude, no real window: transcripts are fakes.

    uv run pytest tests/test_background_wait.py
"""
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-bgwait-")).resolve()
for d in ("projects/p", "reg", "state", "home/Projects"):
    (TMP / d).mkdir(parents=True)
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_CWD=str(TMP / "home/Projects"),
                  FLEETDECK_ALLOWED_ROOTS=str(TMP), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"),
                  FLEETDECK_REGISTRY_DIR=str(TMP / "reg"), FLEETDECK_STATE=str(TMP / "state"),
                  FLEETDECK_NO_FALLBACK="1", FLEETDECK_CONFIRM="client-approval")
for k in ("FLEETDECK_NOTIFY", "FLEETDECK_CLAUDE_BIN"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import notify, policy, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def peer(body, t, name="fleetdeck"):
    return {"type": "user", "isMeta": True, "timestamp": iso(t), "cwd": str(TMP), "message": {"content": "wrapped"},
            "origin": {"kind": "peer", "name": name, "body": body}}


def answer(text, t, end=True):
    recs = [{"type": "assistant", "timestamp": iso(t), "message": {"content": [{"type": "text", "text": text}]}}]
    return recs + ([{"type": "system", "subtype": "turn_duration", "timestamp": iso(t + 1)}] if end else [])


def write(sid, recs):
    f = TMP / f"projects/p/{sid}.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in recs))
    return f


def append(sid, recs):
    with open(TMP / f"projects/p/{sid}.jsonl", "a") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in recs))


def bash_bg(task_id, t, use_id, timed_out=False):
    """A Bash call whose command went to the background (run_in_background, or moved there on a timeout)."""
    tur = {"stdout": "", "stderr": "", "interrupted": False, "isImage": False, "noOutputExpected": False,
           "backgroundTaskId": task_id, "backgroundOutputPath": f"/tmp/x/tasks/{task_id}.output",
           **({"timedOutAfterMs": 120000} if timed_out else {})}
    return [{"type": "assistant", "timestamp": iso(t), "message": {"content": [
                {"type": "tool_use", "id": use_id, "name": "Bash",
                 "input": {"command": "for i in 1 2 3; do pytest; done", "run_in_background": not timed_out}}]}},
            {"type": "user", "timestamp": iso(t + 1), "toolUseResult": tur, "message": {"content": [
                {"type": "tool_result", "tool_use_id": use_id, "content": f"Command running in background with ID: {task_id}."}]}}]


def note_text(task_id, status="completed"):
    return (f"<task-notification>\n<task-id>{task_id}</task-id>\n<tool-use-id>toolu_x</tool-use-id>\n"
            f"<output-file>/tmp/x/tasks/{task_id}.output</output-file>\n<status>{status}</status>\n"
            "<summary>Background command completed (exit code 0)</summary>\n</task-notification>")


def notice_turn(task_id, t):
    """The completion notice when the window was idle: a user record that opens a new turn."""
    return {"type": "user", "timestamp": iso(t), "origin": {"kind": "task-notification", "producer": "session-task"},
            "message": {"role": "user", "content": note_text(task_id)}}


def notice_queued(task_id, t):
    """The completion notice when the window was busy: injected into the running turn as a queued command."""
    return {"type": "attachment", "timestamp": iso(t), "attachment": {
        "type": "queued_command", "commandMode": "task-notification", "prompt": note_text(task_id)}}


def task_stop(task_id, t):
    return {"type": "assistant", "timestamp": iso(t), "message": {"content": [
        {"type": "tool_use", "id": "toolu_stop", "name": "TaskStop", "input": {"task_id": task_id}}]}}


TASK = "다음 작업: 간헐적 테스트를 찾아 고쳐 주세요."


def started_02_18(now):  # 02:18 the repeat runs go to the background, 02:18:29 the turn ends
    return [peer(TASK, now - 600), *bash_bg("bx047f3my", now - 590, "toolu_KmNSDz"),
            *answer("worktree에서 전체 pytest 12회 반복이 돌고 있습니다.", now - 580)]


def test_get_reply_waits_for_background_work_instead_of_done():
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, started_02_18(now))
    r = tools.get_reply(sid, wait_seconds=0)
    assert r["reply_status"] == "waiting_for_background", r
    assert r["background_tasks"] == 1 and "background work" in r["reply_note"]
    assert r["reply"].startswith("worktree에서")
    # 02:26 the notice opens a new turn and the window finishes the job
    append(sid, [notice_turn("bx047f3my", now - 60), *answer("커밋 028cd1f, 12회 모두 통과.", now - 50)])
    r = tools.get_reply(sid, wait_seconds=0)
    assert r["reply_status"] == "done" and "background_tasks" not in r
    assert "커밋 028cd1f" in r["reply"] and r["reply"].startswith("worktree에서"), "the reply runs on past the wait"


def test_notice_arriving_mid_turn_ends_the_wait():  # 02:03 started, 02:14 notice queued into a busy turn
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, [peer(TASK, now - 600), *bash_bg("b237q3wpm", now - 590, "toolu_1ZCfq2"),
                *answer("CI 로그를 보는 중입니다.", now - 400, end=False), notice_queued("b237q3wpm", now - 300),
                *answer("원인을 찾았습니다.", now - 200)])
    assert claude._wait_reply(sid, None, 0.0, 0)["reply_status"] == "done"


def test_task_stop_ends_the_wait():  # 02:07 a command moved to the background on timeout, then stopped with TaskStop
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, [peer(TASK, now - 600), *bash_bg("bf2v816dm", now - 590, "toolu_B2NEkY", timed_out=True),
                task_stop("bf2v816dm", now - 580), *answer("멈춘 테스트를 중지했습니다.", now - 570)])
    assert claude._wait_reply(sid, None, 0.0, 0)["reply_status"] == "done"


def test_unfamiliar_format_turns_the_feature_off_and_self_check_says_so():
    sid, now = str(uuid.uuid4()), time.time()
    recs = started_02_18(now)
    del recs[2]["toolUseResult"]["backgroundTaskId"]  # the id moved somewhere else
    f = write(sid, recs)
    assert claude._wait_reply(sid, None, 0.0, 0)["reply_status"] == "done", "as before"
    chk = claude._transcript_check(claude._read_tail(f, 1 << 20))
    assert chk["status"] == "degraded" and any("background work" in i for i in chk["issues"])
    recs = started_02_18(now) + [notice_turn("bx047f3my", now - 60)]
    recs[-1]["message"]["content"] = "<task-notification><id>bx047f3my</id></task-notification>"
    assert any("task-notification" in i for i in claude._transcript_check(recs)["issues"])
    assert claude._transcript_check(started_02_18(now))["status"] == "ok"


def test_deck_status_and_close_know_the_shell_status():
    assert tools._deck_state({"window_status": "shell"}) == "waiting_for_background"
    why = policy._close_refusal({"sid": "x"}, {"status": "shell"}, False, {"x": {}})
    assert why and "Background work" in why


def test_completion_watch_waits_past_its_deadline_for_the_answer_after_the_background_work():
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, started_02_18(now))
    events = notify._watch_window(sid, "send_to_session", "w", TASK, None, 0.0, None, time.time() + 0.3, poll=0.05)
    later = threading.Timer(0.8, lambda: append(sid, [notice_turn("bx047f3my", time.time()),
                                                      *answer("커밋 028cd1f, 12회 모두 통과.", time.time())]))
    later.start()
    try:
        ev = next(events)
    finally:
        later.cancel()
    assert ev["state"] == "done" and "커밋 028cd1f" in ev["answer"], ev
