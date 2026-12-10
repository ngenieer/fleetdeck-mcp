# claude-cli-mcp

Claude Desktop 같은 MCP 클라이언트가 이 기계의 Claude Code 에 작업을 맡기고 **최종 답을 돌려받는** 서버.
내부는 `claude -p <prompt> --output-format json` 이다(Max 구독 CLI, API 키 안 씀).

## 도구

| 도구 | 하는 일 |
|---|---|
| `run_task(prompt, cwd?, permission_mode?, allowed_tools?, resume_session_id?, model?, wait_seconds=45)` | 작업 시작. 시간 안에 끝나면 결과, 아니면 `status=running` + `task_id` |
| `get_task(task_id, wait_seconds=0)` | 상태·결과 조회(최대 50초 대기) |
| `list_tasks(limit=10)` | 최근 작업 |
| `cancel_task(task_id)` | 프로세스 그룹 SIGTERM |
| `list_cli_sessions(limit=10, cwd_contains?, open_only=false)` | 이 기계의 Claude Code 세션(터미널·IDE·run_task). 열린 창(`open`) 먼저, 그다음 최근 활동 순. 제목·cwd·첫/마지막 지시·창 이름·`host`(VS Code·Ptyxis 터미널·Claude Desktop 등, 조상 프로세스로 판정)·`window_status`(idle/busy) |
| `cli_session_tools(cli_session_id, include_tool_names=false)` | 그 세션에 연결된 MCP 서버별 도구 수(또는 이름)·내장 도구·연결 실패 서버. 세션 기록의 `api-request-shape` + `deferred_tools_delta` 누적으로 재구성(`recorded_at` 이후 변화는 모름) |
| `send_to_session(message, target?, expect_cwd?, wait_seconds=45)` | **열린 창**에 메시지 전송. **받을 창은 사람이 직접 고른다**: 대화 화면 선택 양식(elicitation)이 있으면 그것, 없으면 **서버가 바탕화면 확인 창(zenity)** 을 띄운다(창 이름·앱·폴더·그 창에 마지막으로 친 지시, 제안 창 미리 선택 — 세션 ID 는 사람에게 안 보이는 숨은 칸으로만 짚는다). '보내기' 를 눌러야 보내고, 안 보내면 `outcome` 으로 구분: `declined_by_user`(거절 — 다시 보내지 말 것) / `no_response`(55초 무응답 — 사용자에게 먼저 물을 것) / `dialog_failed`. 둘 다 안 되면 보내지 않음. 받는 창 기록과 본문 대조로 `delivered` 확인 |
| `get_reply(cli_session_id, wait_seconds=45)` | `send_to_session` 으로 보낸 마지막 메시지에 그 창이 적은 답. 턴 끝(`system/turn_duration`)까지 기다림 |
| `suggest_window_setup(prompt)` | 새 창을 열기 전 작업 폴더 후보(지시에 나온 폴더 → 최근 세션 폴더 → ~/Projects git 레포, 최근 세션 이름 붙임)와 창 이름 제안. 클라이언트가 선택 모달로 사용자에게 확정받는다 |
| `open_cli_window(prompt, cwd?, name?, permission_mode?, model?)` | **사용자 화면에 새 터미널 탭**(기본 `placement="tab"`: 가장 최근에 쓴 Ptyxis 창에 붙음, 터미널 창이 없으면 새 창 / `"window"`: 항상 새 창; ptyxis 없으면 gnome-terminal)을 열어 대화형 `claude` 를 첫 지시와 함께 시작. 세션 ID 는 `--session-id` 로 미리 정해 창 등록을 확인한 뒤 `session_id`·`target_label` 을 돌려준다(→ `send_to_session`). 셸을 거치지 않음, 폴더는 홈 안만, 권한 검사 전부 건너뛰기 모드 거부. `run_task` 는 화면 없이 뒤에서 도는 쪽 |
| `self_check()` | 이 서버가 기대는 Claude Code 내부 형식(세션 기록·창 등록)이 지금도 맞는지 점검. ok / degraded / broken 과 그 영향 |
| `read_cli_session(cli_session_id, last_n=30, include_tool_output=false)` | 세션 최근 흐름(지시·답·도구 요약) + `state_hint`(working / waiting_for_user / idle) |

- 작업은 분리 프로세스로 돌고 결과는 `~/.local/state/claude-cli-mcp/tasks/<id>/` 에 남는다 → Desktop 타임아웃·재시작 뒤에도 `get_task` 로 받는다.
- 비대화 모드라 승인 프롬프트가 없다. 허용 안 된 도구는 거부되니 `permission_mode`·`allowed_tools` 로 연다. `bypassPermissions` 는 일부러 막았다.
- `cost_usd` 는 CLI 가 내는 API 환산치다. Max 구독이면 실제 청구가 아니라 사용량 한도를 쓴다.
- Desktop 에는 자체 Code 세션용 내장 `list_sessions`·`get_session` 이 있다. 이름 충돌을 피하려고 `_cli_` 를 붙였다. `read_cli_session` 은 내장 도구의 `local_<uuid>` ID 도 받아 `cliSessionId` 로 바꿔 읽는다(UUID 앞 8자 이상도 됨).
- 모든 도구 호출(이름·원본 인자·오류)을 인자 검사 앞에서 stderr 로 남긴다. 세션 ID 인자 이름이 `session_id` 가 아니라 `cli_session_id` 인 것은 Desktop 이 `session_id` 이름을 따로 다루기 때문(12-10 Desktop 호출이 인자 없이 실패한 일) → `~/.config/Claude/logs/mcp-server-claude-cli.log`.
- 열린 창 판정은 Claude Code 가 실행 중 쓰는 `~/.claude/sessions/<pid>.json` 을 읽고, `/proc/<pid>/stat` 시작 시각이 `procStart` 와 같을 때만 열린 것으로 친다(죽은 등록·pid 재사용 제외).
- 세션 읽기는 `~/.claude/projects/*/<session_id>.jsonl` 을 읽는 것뿐(쓰기 없음). 서브에이전트 내부는 뺀다. 도구 출력은 비밀이 섞일 수 있어 기본으로 뺀다.
- 터미널 세션을 Desktop 에서 이어 시키려면 `run_task(resume_session_id=<그 id>)`. 그 세션이 터미널에서 아직 열려 있으면 두 곳이 같은 기록에 이어 쓰게 되니, 터미널 쪽이 멈춘 뒤에 쓸 것.
- `send_to_session` 은 Claude Code 세션 간 메시지(SendMessage)를 쓴다. 보조 세션 `claude -p`(기본 haiku, `CLAUDE_CLI_MCP_SEND_MODEL`)를 `dontAsk`·`--tools ListAgents SendMessage`·`--strict-mcp-config`·`--no-session-persistence` 로 한 번 돌린다(12-10 실측 약 4초, API 환산 약 $0.005). 받는 쪽은 권한 상승을 거부하도록 Claude Code 가 안내문을 붙인다. 같은 이름의 열린 창이 둘이면 거부.
- 받을 창 확인(12-10): Claude Desktop 은 이 서버에 elicitation 을 선언하지 않고(실측 `local-agent-mode-claude-cli`: roots·MCP Apps 만), '항상 허용' 이면 도구 승인 창도 안 뜬다(실측: 확인 없이 전송됨). 그래서 **서버가 바탕화면 확인 창을 직접 띄운다** — 모델이 대신 누를 수 없다. Desktop 은 서버를 `DISPLAY`·`WAYLAND_DISPLAY` 없이 띄우므로 `/run/user/<uid>/wayland-*`·`/tmp/.X11-unix/X0`·세션 버스를 찾아 넣는다. 응답 제한 `CLAUDE_CLI_MCP_CONFIRM_TIMEOUT`(기본 55초, 클라이언트 도구 타임아웃보다 짧게). zenity 4.2.1 은 `--timeout` 이 있으면 '보내지 않음' 에도 종료 코드 5(시간 초과)를 돌려준다(12-10 실측) — 그래서 종료 코드가 아니라 **걸린 시간**으로 거절과 무응답을 가른다(종료 코드·걸린 시간은 로그 `native_dialog`). `CLAUDE_CLI_MCP_CONFIRM=client-approval` 이면 바탕화면 확인 창을 띄우지 않고, 도구 설명·서버 지시문이 **받을 창이 분명하지 않을 때(① 아직 연락한 창 없음 ② 사용자가 '다른 세션' ③ 맞는 창이 여럿 ④ 사용자가 고르겠다) 클라이언트 선택 모달로 사용자에게 고르게 하고, 그 밖엔 직전에 연락한 창으로 바로 보내라**고 지시한다(12-10 오너 승인)(Claude Desktop 은 `list_cli_sessions` 결과로 대화 화면 선택 모달을 띄운다 — 12-10 실측). 서버는 `target`·`target_label` 이 같은 창인지만 검사하고, 모달이 떴는지는 확인할 수 없다(클라이언트 모델이 지시를 따르는 데 달림). 같은 규칙을 **서버 지시문(initialize 의 `instructions`)**에도 넣는다 — 도구 설명은 그 도구를 고를 때 읽히지만 서버 지시문은 클라이언트가 처음부터 기본 지시에 넣는다(모드마다 문구가 다름). **현재 이 기계의 Desktop 설정은 이 모드**(오너 결정 12-10: 두 번 확인 대신 Desktop 모달만).
- 창 설명(`target_label`)은 사람이 알아볼 단서로만 만든다: 창 이름 · 앱 · 작업 폴더 · **그 창에 마지막으로 직접 친 지시**. 세션 ID 는 창 화면에 안 보여 사람용 단서가 아니므로 설명·확인 창 어디에도 보이지 않는다(겹치면 'n번째' 번호). 검사는 바뀌지 않는 앞부분(이름·앱·폴더)만 대조 — 마지막 지시가 그사이 바뀌어도 통과, 상태(idle/busy)는 설명에서 뺐다.
- 첫 도구 호출 때 클라이언트 이름·능력을 로그(`client`)에 남긴다.
- 소켓(`cc-socks/<pid>.sock`) 직접 전송은 **하지 않는다**(12-10 판단). 받는 쪽이 발신 프로세스(pid·시작 시각)를 확인하고 세션마다 인증 키(`~/.claude/sessions/<pid>.<hash>.key`, 0600)를 게시하는 구조라, 직접 보내려면 Claude Code 세션을 흉내 내야 한다. 형식도 비공개이고 실행 파일 안 로직은 바로 읽을 수 없다.
- 기본 cwd 는 `~/Projects`(`CLAUDE_CLI_MCP_CWD` 로 변경).

## 등록 (Claude Desktop, Linux)

`~/.config/Claude/claude_desktop_config.json`:

```json
"mcpServers": {
  "claude-cli": {
    "command": "/home/manny/.local/bin/uv",
    "args": ["run", "--directory", "/home/manny/Projects/claude-cli-mcp", "server.py"]
  }
}
```

의존성은 `mcp==1.30.0` 고정(`uv.lock`).

## 형식이 깨졌을 때

세션 기록(jsonl)·창 등록(`~/.claude/sessions/<pid>.json`)은 공개 규격이 아니라 Claude Code 업데이트로 바뀔 수 있다.
코드를 스스로 고치지는 않고, **알아채고 · 조용히 틀리지 않고 · 대체 경로가 있으면 돌아간다.**

| 깨진 곳 | 감지 | 동작 |
|---|---|---|
| 세션 기록이 통째로 낯섦(user/assistant 기록 0, content 모양 80%↑ 낯섦) | `_transcript_check` → broken | `read_cli_session` 오류로 거부, 목록에 `format_warning` |
| 세션 기록 일부 낯섦(못 읽는 줄 5%↑, content·timestamp 20%↑) | degraded | 결과에 `format_warning` 을 붙여 반환 |
| 창 등록 형식(필수 `pid`·`sessionId`·`procStart`) | 대화형 claude 가 도는데 쓸 만한 등록 0 → broken | 공식 `ListAgents` 로 열린 창 조회(보조 세션, 30초 캐시), 제목이 유일하게 맞는 기록과 짝지음. 짝 못 지은 창은 `session_id` 없이 표시, 이름으로만 전송(도착 대조 불가) |
| 메시지 전달 | 받는 창 기록과 본문 대조 | `delivered=false` |

서버가 뜰 때 `self_check` 를 한 번 돌려 로그에 남긴다(`startup_self_check`). `KNOWN_GOOD_CLI_VERSION` 은 형식을 마지막으로 실물 대조한 버전.

회귀 시험(실제 ~/.claude 안 건드림, 보조 세션 안 띄움): `.venv/bin/python tests/test_format_guard.py`

## 답장 받기 (12-10)

보조 세션(`claude -p`)은 전달 뒤 끝나므로 받는 창이 SendMessage 로 답하면 아무 데도 안 간다. 그래서:
- 보내는 본문 끝에 안내 한 줄을 붙인다: "답은 SendMessage 로 보내지 말고 이 창에 적어라 — 보낸 쪽이 이 창 기록에서 읽는다."
- `send_to_session` 은 전달 뒤 `wait_reply_seconds`(기본 40, 최대 120) 동안 받는 창 기록에서 그 메시지 뒤의 답을 모아 `reply` 로 돌려준다. 턴 끝 표시는 `system`/`turn_duration`(2.1.341 실측), 사용자가 그 창에 새 지시를 치면 거기서 끊는다.
- 시간 안에 안 끝나면 `reply_status=still_working` + 지금까지의 답, 나머지는 `get_reply` 로.

## 창 설명의 최근 입력·작업 중 표시 (12-10)

- `list_cli_sessions` 의 `last_prompt`(사람이 친 것)와 창 설명(`target_label`)이 같은 함수·같은 범위(기록 끝 4MB)를 쓴다. 전엔 256KB/4MB 로 달라 도구 출력이 큰 창에서 `last_prompt` 가 null 이었다.
- 다른 세션에서 받은 메시지를 `last_received`(본문·시각·보낸 이름, 전달 안내 문구 뺌)로 따로 준다. 창 설명엔 사람이 친 것과 받은 것 중 더 최근 것을 "마지막 지시 “…”" / "받은 메시지 “…”" 로 붙인다.
- 창이 작업 중(`busy`)이면 설명 끝에 "· 작업 중", 그 창에 보내면 결과에 `busy_note`(작업이 끝난 뒤 처리되니 답이 늦을 수 있음 → `get_reply`).
- 창 대조는 바뀌지 않는 앞부분(이름·앱·폴더)만 보므로 최근 입력·상태가 바뀌어도 거부되지 않는다.

## 확인 대기 구분 (12-11 실측)

받는 창이 권한 확인을 띄우면 창 등록(`~/.claude/sessions/<pid>.json`)이 `status: "waiting"`, `waitingFor: "permission prompt"` 로 바뀐다(평소 `idle`, 작업 중 `busy`). 기록(jsonl)에는 승인 전까지 도구 요청조차 안 적혀 기록만으론 '작업 중' 과 구분이 안 된다. 그래서:
- `send_to_session`·`get_reply` 는 답을 기다리다 그 창이 `waiting` 이면 바로 멈추고 `reply_status: "waiting_for_user"` + `waiting_for` 를 돌려준다(사용자에게 그 창에서 승인·거절하라고 알리라는 안내, 승인을 대신 보내지 말라는 안내 포함).
- 창 설명 끝에 "· 확인 대기", 그런 창에 보내면 `busy_note`.
- `open_cli_window` 도 창이 열린 뒤 첫 지시의 답을 `wait_reply_seconds`(기본 40, 최대 50) 동안 기다려 `reply` 로 준다. 첫 지시는 명령줄 인자로 들어가 '사람이 친 입력' 으로 기록되므로 peer 메시지가 아니라 그 입력을 기준으로 찾는다. 연 창과 첫 지시는 `~/.local/state/claude-cli-mcp/opened_windows.json`(최근 200개)에 남겨, 보낸 메시지가 없는 창에 `get_reply` 하면 첫 지시의 답을 준다.
- 새 창은 `bash -lic 'exec "$@"' … claude …` 로 띄운다: 사람이 터미널을 열어 `claude` 를 친 것과 같은 환경(~/.bashrc 의 PATH — fnm 의 node 등)이 되게. 직접 띄우면 SessionStart 훅이 `node: not found` 로 실패했다(12-11). 첫 지시는 셸 문자열에 끼우지 않고 위치 인자로 넘긴다.
