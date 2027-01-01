# fleetdeck

[English](README.md)

> 영문 [README.md](README.md)가 기준 문서입니다. 이 문서는 처음 쓰는 데 필요한 내용만 추린 안내이며, 두 문서가 다르면 영문이 맞습니다.

**fleetdeck은 Claude Desktop 같은 앱의 대화 하나에서 내 컴퓨터의 Claude Code 여러 개에 일을 맡기고, 답까지 받아 오게 해 주는
MCP 서버입니다(비공식).**

대화하면서 할 일을 정리하면 다듬어진 지시가 Claude Code로 갑니다. 새 Claude Code 창을 열 수도 있고, 이미 열려 있는 창에
메시지를 보내거나 창의 대화 기록을 읽을 수도 있습니다. API 키는 필요 없고, 이미 로그인해 둔 Claude Code를 그대로 씁니다.

> **비공식 도구입니다.** Anthropic이 만들거나 보증하거나 지원하지 않습니다. Claude Code의 공개되지 않은 내부 파일 형식에
> 의존하므로 Claude Code가 업데이트되면 언제든 일부 기능이 멈출 수 있습니다. 그럴 때는 `self_check`가 무엇이 맞지 않는지 알려 줍니다.

## 빠른 시작

5분 정도면 대화에서 첫 Claude Code 창을 열 수 있습니다. 지금은 Linux만 지원합니다.

**준비물**

- Linux용 **[Claude Desktop](https://claude.com/download)**: 로그인까지 마쳐 두세요.
- **[Claude Code](https://code.claude.com/docs/en/setup)**: 터미널에서 `claude`를 실행해 로그인하고, "안녕"처럼 메시지를 한 번
  보내 두세요. 대화 기록이 하나도 없으면 fleetdeck의 자체 점검이 `broken`으로 나옵니다.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**: fleetdeck을 내려받아 실행해 줍니다.
- GNOME Terminal, Ptyxis, Konsole 같은 터미널 프로그램([전체 목록](README.md#requirements))

**1. fleetdeck이 실행되는지 확인합니다.** 따로 설치할 것은 없습니다.

```sh
uvx fleetdeck-mcp
```

자체 점검 결과를 보여 주고 바로 끝납니다. `Self-check: ok`가 나오면 됩니다. `broken`이 나오면 위의 준비물대로
Claude Code에 메시지를 한 번 보낸 뒤 다시 해 보세요. 이어서 `uvx`의 전체 경로를 확인해 적어 두세요.

```sh
which uvx
```

**2. Claude Desktop에 등록합니다.** Claude Desktop을 완전히 종료하고 `~/.config/Claude/claude_desktop_config.json`을 엽니다.
파일이 없으면 새로 만드세요. 아래는 파일 전체 내용입니다. 이미 다른 항목이 있으면 그대로 두고 `mcpServers` 안에 `fleetdeck`만
추가하세요.

```json
{
  "mcpServers": {
    "fleetdeck": {
      "command": "<path-to-uvx>",
      "args": ["fleetdeck-mcp"],
      "env": {
        "FLEETDECK_CWD": "<your-projects-folder>"
      }
    }
  }
}
```

`<path-to-uvx>`에는 1번에서 적어 둔 경로를, `<your-projects-folder>`에는 프로젝트를 모아 둔 폴더를 넣습니다. 둘 다 `~` 없이 `/`로
시작하는 전체 경로여야 합니다.

**3. Claude Desktop을 다시 켜고** 새 대화에서 이렇게 요청합니다.

```text
fleetdeck의 self_check를 실행하고 상태를 알려 줘.
```

`ok`면 준비가 끝난 것입니다. 대화가 fleetdeck을 모른다고 하면 `~/.config/Claude/logs/mcp-server-fleetdeck.log`를 확인하세요.

**4. 첫 창을 엽니다.** `<project-folder>`를 내 프로젝트 폴더로 바꿔서 요청하세요.

```text
fleetdeck으로 <project-folder>에 Claude Code 창을 열고, 이 프로젝트가 무엇을 하는지 물어봐 줘. 아무것도 고치지는 말고.
```

터미널이 열리면서 Claude Code가 일을 시작하고, 답은 대화로 돌아옵니다. 창에서 폴더를 신뢰하는지 묻거나 권한을 요청하면 그
창에서 직접 답하세요.

## 주요 사용법

도구 이름을 외울 필요는 없습니다. 하고 싶은 일을 말하면 대화가 알맞은 도구를 고릅니다.

| 하고 싶은 일 | 쓰이는 도구 |
|---|---|
| 지켜보고 끼어들 수 있는 새 창에서 일 시키기 | `open_cli_window` |
| 창 없이 뒤에서 일 시키고 결과 받기 | `run_task`, `get_task` |
| 이미 열려 있는 창에 메시지 보내기 | `send_to_session` |
| 늦게 끝난 답 받아 오기 | `get_reply` |
| 열린 창들이 지금 무엇을 하는지 한눈에 보기 | `deck_status` |
| 지난 작업 기록 찾아 읽기 | `list_cli_sessions`, `read_cli_session` |
| fleetdeck이 연 창 닫기 | `close_cli_window` |
| 설정과 상태 점검하기 | `self_check` |

- 열려 있는 창에 메시지를 보낼 때는 **받을 창을 직접 고르는 대화상자**가 화면에 뜹니다. 이 대화상자에는 `zenity`, `kdialog`, `yad`
  중 하나가 필요합니다([자세히](README.md#choosing-the-receiving-window)).
- 오래 걸리는 일은 답이 `still_working`으로 먼저 돌아옵니다. 나중에 "답 왔는지 확인해 줘"라고 하면 됩니다.
- 일이 끝나면 데스크톱, ntfy, 텔레그램 등으로 [알림](README.md#completion-notifications)을 받을 수 있습니다.
- 설정은 모두 `claude_desktop_config.json`의 `env`에 넣습니다([전체 목록](README.md#environment-variables)). 이름에 오타가 있으면 그
  설정은 무시되는데, `self_check`가 잘못된 이름과 가장 비슷한 올바른 이름을 `config_warning`에 알려 줍니다.

### 일이 끝나면 대화가 스스로 이어지게 하기

완료 중계를 켜면 "끝났어?"라고 묻지 않아도, 맡긴 일이 끝나거나 창이 승인을 기다릴 때 claude.ai 대화가 스스로 깨어나
이어집니다. 내 Cloudflare 계정에 작은 서버를 하나 올려야 하며, 기본으로는 꺼져 있습니다. 설치 방법은
[완료 중계 안내](relay/README.ko.md)에 처음부터 끝까지 적어 두었습니다.

**0.1.3에는 이 기능이 없고 다음 릴리스부터 들어갑니다.** 그 전에 쓰려면 위 설정 파일의 `args`를 다음과 같이 바꿔 소스에서 바로
실행하세요: `"args": ["--from", "git+https://github.com/ngenieer/fleetdeck-mcp", "fleetdeck-mcp"]`

## 안전하게 쓰기

fleetdeck의 도구를 부를 수 있는 대화는 이 컴퓨터에서 Claude Code를 움직일 수 있습니다. 그래서 다음과 같이 제한합니다.

- **작업 폴더:** 기본으로 홈 폴더 안에서만 일을 시킬 수 있습니다. `FLEETDECK_ALLOWED_ROOTS`로 더 좁힐 수 있습니다.
- **읽기 범위:** 기본으로 이 컴퓨터의 모든 Claude Code 대화 기록을 읽을 수 있습니다. 허용한 폴더의 기록만 읽게 하려면
  `FLEETDECK_SESSION_SCOPE`를 `allowed_roots`로 설정하세요.
- **넓은 권한 거부:** 아무 명령이나 실행하거나 홈 폴더 전체에 쓸 수 있게 하는 `allowed_tools` 규칙은 거부합니다.
- **승인은 사람이 합니다:** 창이 권한을 물으면 그 창에서 직접 답하세요. fleetdeck으로 보낸 메시지는 승인으로 인정되지 않습니다.
- **새 창의 MCP 서버:** fleetdeck이 연 창은 기본으로 MCP 서버를 불러오지 않습니다.
- **외부로 나가는 내용:** ntfy, 텔레그램, 웹훅 알림을 켜면 지시문, 그리고 답의 첫 줄이 그 서비스로 전송됩니다. **공개 서버
  `ntfy.sh`에서는 토픽 이름을 아는 사람이면 누구나 알림을 읽을 수 있습니다.** 추측하기 어려운 긴 토픽 이름이나 접근 토큰, 직접
  운영하는 ntfy 서버를 쓰세요. `FLEETDECK_NOTIFY_INCLUDE_TEXT`를 `0`으로 두면 상태, 창 이름, 걸린 시간만 보냅니다. 완료 중계는 지시문, 답, 경로, 창 이름을 보내지 않습니다.

자세한 규칙은 영문 [Security policy](README.md#security-policy)에 있습니다.

## 더 읽을거리 (영문)

- [전체 도구 설명](README.md#tools)과 [동작 방식](README.md#how-it-behaves)
- [열린 창에 메시지 보내기](README.md#sending-messages-to-open-windows), [새 창 열기](README.md#opening-new-windows)
- [설치의 다른 방법과 Claude Code에 등록하기](README.md#installation)
- [Claude Code 업데이트로 형식이 바뀌었을 때](README.md#when-the-formats-break)
- [승인 봇 설정](docs/oob-approval.md#17-setting-up-the-approval-bot), [완료 중계 설계](docs/completion-relay.md)
- [변경 기록](CHANGELOG.md), [계획](ROADMAP.md)

라이선스는 [MIT](LICENSE)입니다.
