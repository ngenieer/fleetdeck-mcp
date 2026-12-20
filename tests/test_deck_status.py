"""deck_status: overview of open windows and running tasks (fake registry and transcripts; nothing is sent).

    uv run pytest tests/test_deck_status.py
"""
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="ccm-deck-")).resolve()
for d in ("projects/p", "reg", "state/tasks", "home/Projects"):
    (TMP / d).mkdir(parents=True)
for k in [k for k in os.environ if k.startswith(("FLEETDECK_", "CLAUDE_" "CLI_MCP_"))]:
    del os.environ[k]
os.environ["FLEETDECK_APPROVAL_DESKTOP"] = "off"  # never a real approval dialog during tests
os.environ.update(HOME=str(TMP / "home"), FLEETDECK_PROJECTS_DIR=str(TMP / "projects"), FLEETDECK_REGISTRY_DIR=str(TMP / "reg"),
                  FLEETDECK_STATE=str(TMP / "state"), FLEETDECK_NO_FALLBACK="1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _m in [m for m in sys.modules if m in ("fleetdeck", "fleetdeck_mcp") or m.startswith("fleetdeck.")]:
    del sys.modules[_m]  # each test file gets fresh server modules (paths are read at import)
from fleetdeck import state, tools  # noqa: E402
from fleetdeck.agents import claude  # noqa: E402

ENV = dict(os.environ)
REG: dict[str, dict] = {}
ENTRY: dict[str, dict] = {}


def iso(ago):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - ago)) + ".000Z"


def transcript(sid, recs, title=None, cwd="/w/app"):
    head = [{"type": "custom-title", "customTitle": title}] if title else []
    with open(TMP / f"projects/p/{sid}.jsonl", "w") as f:
        for r in head + [{"type": "permission-mode", "permissionMode": "default", "cwd": cwd}] + recs:
            f.write(json.dumps(r) + "\n")


def typed(text, ago):
    return {"type": "user", "message": {"role": "user", "content": text}, "timestamp": iso(ago), "cwd": "/w/app"}


def peer(body, name, ago):
    return {"type": "user", "isMeta": True, "message": {"content": "x"}, "timestamp": iso(ago),
            "origin": {"kind": "peer", "name": name, "body": body}}


def answer(text, ago, tool_output=None):
    recs = []
    if tool_output:
        recs += [{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "cat secret"}}]},
                  "timestamp": iso(ago)},
                 {"type": "user", "message": {"content": [{"type": "tool_result", "content": tool_output}]}, "timestamp": iso(ago)}]
    return recs + [{"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}, "timestamp": iso(ago)}]


def done(ago):
    return {"type": "system", "subtype": "turn_duration", "timestamp": iso(ago)}


def window(name, status="idle", waiting_for=None, cwd="/w/app", rc=False):
    sid = str(uuid.uuid4())
    REG[sid] = {"pid": 1, "host": "Ptyxis terminal", "window_name": name, "window_status": status,
                "window_waiting_for": waiting_for, "window_cwd": cwd}
    ENTRY[sid] = {"sessionId": sid, **({"bridgeSessionId": "session_x"} if rc else {})}
    return sid


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    REG.clear()
    ENTRY.clear()
    for f in (TMP / "projects/p").glob("*.jsonl"):
        f.unlink()
    import shutil
    for d in (TMP / "state/tasks").iterdir():
        shutil.rmtree(d)
    monkeypatch.setattr(claude, "_open_sessions_registry", lambda: dict(REG))
    monkeypatch.setattr(claude, "_registry_entry", lambda sid: ENTRY.get(sid))


def test_states_sources_and_order():
    a = window("idle one")
    transcript(a, [typed("fix the tests", 300)] + answer("All tests pass now.\nDetails…", 290) + [done(290)])
    b = window("approval", status="waiting", waiting_for="permission prompt")
    transcript(b, [peer("deploy it" + claude.REPLY_NOTE, "fleetdeck", 100)])
    c = window("long work", status="busy", rc=True)
    transcript(c, [peer("refactor", "other-session", 900)])
    d = window("short work", status="busy")
    transcript(d, [peer("old name sender", "claude-cli-mcp", 50)])
    e = window("question", status="waiting", waiting_for="input")
    transcript(e, [typed("which db?", 10)])
    r = tools.deck_status()
    names = [w["window_name"] for w in r["windows"]]
    assert names == ["approval", "question", "long work", "short work", "idle one"], names
    w = {x["window_name"]: x for x in r["windows"]}
    assert w["approval"]["state"] == "waiting_for_approval" and w["approval"]["waiting_for"] == "permission prompt"
    assert w["approval"]["instruction_from"] == "fleetdeck" and w["approval"]["last_instruction"] == "deploy it"  # note stripped
    assert w["question"]["state"] == "waiting_for_user"
    assert w["long work"]["instruction_from"] == "other_session" and w["long work"]["from_session"] == "other-session"
    assert w["long work"]["remote_control"] is True and w["idle one"]["remote_control"] is False
    assert w["short work"]["instruction_from"] == "fleetdeck"  # pre-rename sender name
    assert w["idle one"]["instruction_from"] == "user" and w["idle one"]["reply_first_line"] == "All tests pass now."
    assert 295 <= w["idle one"]["since_instruction_s"] <= 310
    assert r["needs_attention"] == ["approval", "question"]
    assert r["counts"] == {"waiting_for_approval": 1, "waiting_for_user": 1, "working": 2, "idle": 1}


def test_approval_hint_says_where_to_approve():
    a = window("needs ok", status="waiting", waiting_for="permission prompt", cwd="/w/app")
    transcript(a, [typed("deploy", 30)])
    b = window("needs ok rc", status="waiting", waiting_for="permission prompt", rc=True)
    transcript(b, [typed("deploy", 30)])
    q = window("asks", status="waiting", waiting_for="input")
    transcript(q, [typed("which db?", 10)])
    busy = window("busy", status="busy")
    transcript(busy, [typed("go", 10)])
    w = {x["window_name"]: x for x in tools.deck_status()["windows"]}
    h = w["needs ok"]["approve_in_window"]
    assert h["host"] == "Ptyxis terminal" and h["window_name"] == "needs ok" and h["cwd"] == "/w/app"
    assert h["remote_control"] is False and "Ctrl+Shift+O" in h["find_tab"]
    assert '"needs ok"' in h["note"] and "in the terminal window" in h["note"] and "Code tab" not in h["note"]
    assert "never sends the approval" in h["note"]
    hr = w["needs ok rc"]["approve_in_window"]
    assert hr["remote_control"] is True and "Code tab" in hr["note"]
    hq = w["asks"]["approve_in_window"]
    assert hq["window_name"] == "asks" and "answer it in" in hq["note"] and "permission prompt" not in hq["note"]
    assert "never answers on the user's behalf" in hq["note"] and "Code tab" not in hq["note"]
    assert "approve_in_window" not in w["busy"]


def test_no_tool_output_and_short_reply():
    a = window("w")
    transcript(a, [typed("x" * 500, 5)] + answer("y" * 300, 4, tool_output="TOKEN=SECRET-VALUE") + [done(4)])
    r = tools.deck_status()
    row = r["windows"][0]
    assert len(row["last_instruction"]) == 120 and len(row["reply_first_line"]) == 120
    dump = json.dumps(r)
    assert "SECRET-VALUE" not in dump and "cat secret" not in dump


def test_instruction_far_back_is_found():
    a = window("big")
    filler = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "z" * 2000}]}, "timestamp": iso(1)}] * 300
    transcript(a, [typed("the real instruction", 60)] + filler)
    assert (TMP / f"projects/p/{a}.jsonl").stat().st_size > claude._DECK_FIRST_SCAN
    assert tools.deck_status()["windows"][0]["last_instruction"] == "the real instruction"


def test_new_window_without_transcript():
    window("fresh", status="busy")
    row = tools.deck_status()["windows"][0]
    assert row["window_name"] == "fresh" and row["last_instruction"] is None and row["state"] == "working"


def test_cwd_filter_and_recent_closed():
    a = window("in repo", cwd="/w/repo-one")
    transcript(a, [typed("a", 5)])
    b = window("elsewhere", cwd="/w/other")
    transcript(b, [typed("b", 5)])
    closed = str(uuid.uuid4())
    transcript(closed, [typed("old work", 4000)], title="gone window", cwd="/w/repo-one")
    r = tools.deck_status(cwd_contains="repo-one", include_recent_closed=5)
    assert [(w["window_name"], w["state"]) for w in r["windows"]] == [("in repo", "idle"), ("gone window", "closed")]
    assert "closed" not in [w["state"] for w in tools.deck_status()["windows"]]


def test_watch_flag_and_running_tasks(monkeypatch):
    a = window("watched")
    transcript(a, [typed("go", 5)])
    monkeypatch.setitem(state._watches, f"open:{a}", {"source": "open_cli_window", "started": time.time()})
    for tid, prompt in (("1211-100000-aaaaaa", "Summarize the repo"), ("1211-100001-bbbbbb", claude._SEND_PROMPT[:200])):
        d = TMP / "state/tasks" / tid
        d.mkdir()
        (d / "meta.json").write_text(json.dumps({"started_at": "2026-12-11 10:00:00", "cwd": "/w", "prompt": prompt, "pid": os.getpid(),
                                                "started_ts": time.time()}))
    monkeypatch.setattr(claude, "_is_running", lambda tid, meta: True)
    r = tools.deck_status()
    assert r["windows"][0]["fleetdeck_watch"] is True
    assert [t["task_id"] for t in r["running_tasks"]] == ["1211-100000-aaaaaa"]  # helper relay tasks are left out
    assert r["running_tasks"][0]["prompt"] == "Summarize the repo"


def test_speed_ten_windows():
    for i in range(10):
        sid = window(f"w{i}", status="busy" if i % 2 else "idle")
        transcript(sid, [typed(f"task {i}", 100 + i)] + answer("ok", 50) * 200 + [done(40)])
    t = time.time()
    r = tools.deck_status()
    assert len(r["windows"]) == 10 and time.time() - t < 1.0, r["elapsed_ms"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
