"""get_reply answers the last message fleetdeck sent, but tells when the window has moved on since (ROADMAP §5):
newer instructions — typed by the user or sent by another conversation — come back as newer_turns with the latest
answer's start, and reply_note says the reply_status is for the older message. Modeled on 12-16: a fleetdeck task, then
the user typed "반복 실행 결과 나오면 커밋하고 보고해 주세요" and "진행 상황 알려 줘" in the window, and get_reply still
returned the older answer as done. No real claude, no real window: transcripts are fakes.

    uv run pytest tests/test_get_reply_newer.py
"""
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ccm-newer-")).resolve()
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
from fleetdeck import tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)  # restored by conftest while this file's tests run


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def peer(body, t, name="fleetdeck"):
    return {"type": "user", "isMeta": True, "timestamp": iso(t), "cwd": str(TMP), "message": {"content": "wrapped"},
            "origin": {"kind": "peer", "name": name, "body": body}}


def answer(text, t):
    return [{"type": "assistant", "timestamp": iso(t), "message": {"content": [{"type": "text", "text": text}]}},
            {"type": "system", "subtype": "turn_duration", "timestamp": iso(t + 1)}]


def write(sid, recs):
    (TMP / f"projects/p/{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    return TMP / f"projects/p/{sid}.jsonl"


def body(msg, sender=None, client=None):
    return msg + claude._sender_line(sender, client) + claude.REPLY_NOTE



def typed(text, t):
    return {"type": "user", "timestamp": iso(t), "cwd": str(TMP), "message": {"role": "user", "content": text}}


def notice(t):  # a background task's completion notice: injected, not typed — not an instruction
    return {"type": "user", "timestamp": iso(t), "message": {"role": "user", "content":
            "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n</task-notification>"}}


TASK = "다음 작업: 간헐적 테스트를 찾아 고쳐 주세요."


def case_12_16(now):
    return [peer(body(TASK, "project chat", "local-agent-mode-fleetdeck"), now - 600),
            *answer("Branch made; the repeat runs are going.", now - 590),
            typed("반복 실행 결과 나오면 커밋하고 보고해 주세요", now - 300),
            *answer("네, 12회 반복이 끝나면 커밋하고 보고하겠습니다.", now - 295),
            typed("진행 상황 알려 줘", now - 120),
            *answer("12회 중 8회까지 끝났고 모두 568개 통과입니다.", now - 115),
            notice(now - 60),
            *answer("Committed 028cd1f.", now - 55)]


def test_get_reply_flags_newer_turns_typed_in_the_window():
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, case_12_16(now))
    r = tools.get_reply(sid, wait_seconds=0)
    assert r["reply_status"] == "done" and r["reply"] == "Branch made; the repeat runs are going."  # default kept
    nt = r["newer_turns"]
    assert nt["count"] == 2, "two typed instructions; the task notice is not one"
    assert nt["latest_from"] == "user" and nt["latest_instruction"] == "진행 상황 알려 줘"
    assert nt["latest_reply"].startswith("12회 중 8회") and "Committed 028cd1f." in nt["latest_reply"]
    assert nt["latest_done"] is True and nt["latest_at"] and nt["latest_reply_at"]
    assert "newer instruction" in r["reply_note"] and "newer_turns" in r["reply_note"]


def test_newer_message_from_another_conversation_and_one_still_running():
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, [peer(body(TASK), now - 600), *answer("old", now - 590),
                peer("hello from a real session", now - 30, name="other-window"),
                {"type": "assistant", "timestamp": iso(now - 20),
                 "message": {"content": [{"type": "text", "text": "x" * 500}]}}])
    r = claude._wait_reply(sid, None, 0.0, 0)
    # the newest peer message is now the anchor (get_reply answers the last message) — it is still being answered
    assert r["reply_status"] == "still_working" and "newer_turns" not in r


def test_user_typed_next_cut_off_the_answer():
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, [peer(body(TASK, "chat", "c"), now - 600),
                {"type": "assistant", "timestamp": iso(now - 590), "message": {"content": [{"type": "text", "text": "half"}]}},
                typed("stop, do Y instead", now - 30),
                {"type": "assistant", "timestamp": iso(now - 20), "message": {"content": [{"type": "text", "text": "y" * 400}]}}])
    r = claude._wait_reply(sid, None, 0.0, 0)
    assert r["reply"] == "half" and "cut off" in r["reply_note"] and "newer instruction" in r["reply_note"]
    nt = r["newer_turns"]
    assert nt["count"] == 1 and nt["latest_from"] == "user" and nt["latest_done"] is False
    assert nt["latest_reply"] == "y" * claude.NEWER_REPLY_MAX + "…"


def test_nothing_newer_leaves_the_result_as_before():
    sid, now = str(uuid.uuid4()), time.time()
    write(sid, [peer(body(TASK), now - 60), *answer("done here", now - 50), notice(now - 10), *answer("bg done", now - 5)])
    r = claude._wait_reply(sid, None, 0.0, 0)
    assert r["reply_status"] == "done" and "newer_turns" not in r and "reply_note" not in r


def test_first_instruction_of_an_opened_window_then_the_user_typed():
    sid, now = str(uuid.uuid4()), time.time()
    first = "Implement X." + claude._first_prompt_envelope("planner", "claude-ai")
    write(sid, [typed(first, now - 600), *answer("X done.", now - 590),
                typed("now Y", now - 30), *answer("Y done.", now - 20)])
    r = claude._wait_reply(sid, None, 0.0, 0, typed="Implement X.")
    assert r["reply"] == "X done." and r["newer_turns"]["latest_instruction"] == "now Y"
    assert r["newer_turns"]["latest_reply"] == "Y done."
