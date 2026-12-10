"""형식 감지 회귀 시험 — 실제 ~/.claude 는 건드리지 않고 가짜 폴더로 바꿔치기한다.

    .venv/bin/python tests/test_format_guard.py

보조 세션(claude -p)을 띄우지 않는다(대체 경로는 CLAUDE_CLI_MCP_NO_FALLBACK 으로 끔).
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
import server  # noqa: E402

TS = "2026-12-10T12:00:00.000Z"
GOOD = [{"type": "user", "message": {"content": "안녕"}, "timestamp": TS, "cwd": "/x"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "네"}]}, "timestamp": TS}] * 15
PEER = {"type": "user", "isMeta": True, "timestamp": TS, "message": {"content": "wrapped"},
        "origin": {"kind": "peer", "name": "other", "body": "다른 세션 메시지"}}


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
      GOOD[:20] + [{"type": "assistant", "message": {"content": "평문"}, "timestamp": TS}] * 10, ["{깨짐"] * 3)
json.dump({"process": 1}, open(TMP / "reg_bad/1.json", "w"))

fails = 0


def check(label, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + label)
    fails += not cond


r = server.read_cli_session("11111111")
check("정상 기록은 경고 없이 읽힌다", "format_warning" not in r)
check("peer 메시지가 role=peer 로 보인다", any(i["role"] == "peer" for i in r["items"]))

try:
    server.read_cli_session("22222222")
    check("type 이름이 바뀐 기록은 거부된다", False)
except ValueError as e:
    check("type 이름이 바뀐 기록은 거부된다", "형식을 인식하지 못했다" in str(e))

r = server.read_cli_session("33333333")
check("일부만 바뀐 기록은 경고와 함께 읽힌다", "format_warning" in r)
check("평문 content 도 읽힌다(크래시 없음)", r["items"][-1]["text"] == "평문")

h = server._registry_health()
check("필수 항목 없는 등록은 degraded/broken", h["status"] in ("degraded", "broken"))

for bad in ("af3", "제목 문자열", "00000000-0000-0000-0000-000000000000"):
    try:
        server._resolve_session(bad)
        check(f"잘못된 세션 ID 거부: {bad}", False)
    except ValueError:
        check(f"잘못된 세션 ID 거부: {bad}", True)

sc = server.self_check()
check("self_check 가 깨진 표본을 broken 으로 보고", sc["transcripts"]["status"] == "broken")

print(f"\n{'전부 통과' if not fails else f'{fails}건 실패'}")
sys.exit(1 if fails else 0)
