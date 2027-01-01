# fleetdeck 완료 중계

[English](README.md)

> 영문 [README.md](README.md)가 기준 문서입니다. 두 문서가 다르면 영문이 맞습니다.

fleetdeck으로 맡긴 일이 끝나거나 창이 사용자를 기다릴 때, claude.ai 대화가 스스로 이어지게 해 주는 작은 Cloudflare Worker입니다.
fleetdeck이 서명한 상태 신호를 이 서버로 보내고, 대화는 `wait_for_completion`이라는 도구 하나로 신호를 기다립니다. 설계와 이유는
[docs/completion-relay.md](../docs/completion-relay.md)(영문)에 있습니다.

- 사용자마다 자기 Cloudflare 계정에 하나씩 올려 씁니다. 보통은 무료 요금제로 충분합니다.
- 임의로 만든 감시 ID(`watch_id`), 상태, 순번, 시각만 저장합니다. 지시문, 답, 폴더, 창 이름은 저장하지 않으며, 다른 항목이 섞인 신호는
  거부합니다.
- 일이 끝나고 하루가 지나면 모두 지워집니다.
- 실행에 필요한 외부 라이브러리가 없습니다.

> **버전 안내.** PyPI에 있는 최신 버전인 fleetdeck 0.1.3에서는 아직 중계를 쓸 수 없고, 다음 릴리스부터 쓸 수 있습니다. 그 전에는
> [5단계](#5-fleetdeck에서-켜기)처럼 fleetdeck을 소스에서 실행하세요.

## 설치

세 가지를 서로 연결합니다. **중계 서버**(1~3단계), 대화가 신호를 기다릴 때 쓰는 claude.ai의 **커넥터**(4단계), 그리고 일이 끝나면
신호를 보내는 내 컴퓨터의 **fleetdeck**(5단계)입니다. 20분 정도 잡으시면 됩니다.

### 준비물

| 필요한 것 | 설명 |
|---|---|
| Claude Desktop에서 동작하는 fleetdeck | [빠른 시작](../README.ko.md#빠른-시작) |
| Cloudflare 계정 | <https://dash.cloudflare.com/sign-up>에서 만듭니다. 무료 요금제면 됩니다 |
| Node.js 22.13 이상(`npx` 포함) | <https://nodejs.org/en/download>에서 받고, `node --version`으로 확인합니다 |
| `git`, `openssl`, `python3` | 대부분의 Linux에 이미 있습니다 |
| 클립보드 도구 | 키를 화면에 띄우지 않고 붙여넣는 데 씁니다. Wayland는 `wl-clipboard`, X11은 `xclip`입니다 |

`echo $XDG_SESSION_TYPE`을 실행하면 `wayland`인지 `x11`인지 나옵니다. Ubuntu와 Debian에서는 Wayland라면 이렇게 설치합니다.

```sh
sudo apt install wl-clipboard
```

X11이라면 이렇게 설치합니다.

```sh
sudo apt install xclip
```

코드를 받습니다. 뒤에 나오는 `npx`와 `node` 명령은 모두 이 `relay` 폴더에서 실행합니다.

```sh
git clone https://github.com/ngenieer/fleetdeck-mcp
cd fleetdeck-mcp/relay
```

### 1. 키 만들기

키는 저장소 바깥에 있는, 나만 읽을 수 있는 파일에 저장되며 화면에는 나오지 않습니다. 파일이 이미 있으면 덮어쓰지 않고
`cannot overwrite existing file`이라는 오류를 냅니다.

```sh
( set -C; umask 077; mkdir -p ~/.config/fleetdeck
  printf 'CONNECTOR_KEY=%s\nSIGNAL_KEY=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" \
    > ~/.config/fleetdeck/relay-secrets.env )
```

### 2. 배포하기

키를 코드와 함께 Worker의 비밀값으로 올리므로, 서버가 키 없이 실행되는 순간은 없습니다.

```sh
npx wrangler@4 login
npx wrangler@4 deploy --secrets-file ~/.config/fleetdeck/relay-secrets.env
```

새 Cloudflare 계정이라면 첫 배포 때 `workers.dev` 하위 도메인을 등록할지 묻습니다. 등록한다고 답하고 이름을 정하세요. 거절하면
배포가 실패합니다.

배포가 끝나면 중계 서버의 주소가 `https://fleetdeck-relay.<your-subdomain>.workers.dev` 형태로 나옵니다. 아래에서는 이 주소를
`<relay-address>`라고 적습니다. 다음에 다시 배포할 때는 비밀값이 유지되므로 `npx wrangler@4 deploy`만 실행하면 됩니다. fleetdeck이
키 파일에서 `SIGNAL_KEY`를 읽으니 파일은 지우지 마세요.

### 3. 서버 점검하기

```sh
node --env-file="$HOME/.config/fleetdeck/relay-secrets.env" scripts/smoke.js <relay-address>
```

모든 줄이 `ok`로 시작해야 합니다. `FAIL`로 시작하는 줄이 있으면 다음을 확인하세요.

- 2단계에서 나온 주소를 넣었는지 봅니다. 여기서는 끝에 `/mcp`를 **붙이지 않습니다**.
- 키 파일이 배포할 때 쓴 그 파일인지 봅니다. 그 뒤에 다시 만들었거나 확실하지 않으면 2단계의 `deploy --secrets-file` 명령을 다시
  실행합니다.
- 처음 배포한 직후에는 주소가 아직 응답하지 않을 수 있습니다. 1분쯤 뒤에 다시 해 보세요.

### 4. 커넥터 추가하기

같은 주소를 두 곳에 서로 다르게 적습니다. 가장 헷갈리기 쉬운 부분입니다.

| 적는 곳 | 주소 |
|---|---|
| claude.ai의 커넥터(이번 단계) | `<relay-address>/mcp`: 끝에 `/mcp`를 **붙입니다** |
| fleetdeck의 `FLEETDECK_RELAY_URL`(5단계) | `<relay-address>`: `/mcp`를 **붙이지 않습니다** |

무료(Free) 요금제에는 두 가지 제한이 있습니다.

- 커스텀 커넥터를 **하나만** 추가할 수 있습니다. 이미 있다면 먼저 지워야 합니다.
- 기다리는 데는 MCP tasks 기능이 필요한데, 무료 요금제의 대화에서는 일부 계정에만 제공되며 설정으로 켤 수 없습니다. Pro, Max, Ultra,
  Team, Enterprise 요금제의 새 대화에서는 쓸 수 있습니다. 단, Team과 Enterprise의 시크릿 대화, 그리고 HIPAA나 데이터 무보존(zero data
  retention)을 적용한 조직에서는 쓸 수 없습니다
  ([MCP tasks in cloud sessions and claude.ai chats](https://code.claude.com/docs/en/mcp#mcp-tasks-in-the-cloud)).

Free, Pro, Max, Ultra 요금제에서는 다음과 같이 합니다(출처:
[Add a connector by URL](https://claude.com/docs/connectors/custom/add-unlisted#authenticate-with-request-headers)).

1. 커넥터 키를 화면에 띄우지 않고 복사합니다. Wayland에서는:

   ```sh
   sed -n 's/^CONNECTOR_KEY=//p' ~/.config/fleetdeck/relay-secrets.env | tr -d '\n' | wl-copy
   ```

   X11에서는:

   ```sh
   sed -n 's/^CONNECTOR_KEY=//p' ~/.config/fleetdeck/relay-secrets.env | tr -d '\n' | xclip -selection clipboard
   ```

2. <https://claude.ai/customize/connectors>를 열고 **Add** → **Add custom connector**를 누릅니다.
3. 끝에 `/mcp`를 붙인 주소를 넣고 **Continue**를 누릅니다. 주소에 키를 넣지 마세요.
4. **API key**를 고르고 키를 붙여넣은 뒤, **Send as**에서 **Authorization: Bearer**를 고릅니다.
   - **API key**가 없으면 **No sign-in**을 고르고 **Request headers**를 씁니다. 안 보이면 **Advanced**를 펼쳐 보세요. 헤더 이름에 `authorization`, 값에 `Bearer `(뒤에 한 칸 띄움)와 키를 이어서 넣고 **Required**를
     선택합니다.
   - 다른 로그인 방식에 **Detected** 표시가 되어 있으면 위의 방식으로 바꿉니다.
5. **Add**를 누릅니다. 그런 다음 다른 글자를 아무거나 복사해서 클립보드에 키가 남지 않게 하세요.

Team과 Enterprise 요금제에서는 Owner가 **Organization settings > Connectors**에서 추가하며, 조직의 모든 사람이 같은 키를 쓰게 됩니다.
이 중계는 한 사람이 쓰도록 만들었으니 개인 계정을 권합니다.

### 5. fleetdeck에서 켜기

1. Claude Desktop이 내려받기를 기다리지 않도록 fleetdeck 소스를 미리 한 번 받아 둡니다. 0.1.3보다 새로운 릴리스가 나온 뒤에는 이
   과정이 필요 없습니다.

   ```sh
   uvx --from git+https://github.com/ngenieer/fleetdeck-mcp fleetdeck-mcp --version
   ```

   버전 번호는 릴리스할 때만 바뀌므로 아직 `0.1.3`으로 나올 수 있습니다.

2. 메뉴나 트레이 아이콘에서 **Claude Desktop을 완전히 종료합니다.** 창만 닫으면 앱이 이전 설정으로 계속 실행되고 있을 수 있습니다.
3. `~/.config/Claude/claude_desktop_config.json`을 고칩니다. 아래는 파일 전체 내용입니다. 다른 항목이 있으면 그대로 두고 `fleetdeck`
   부분만 바꾸세요.

   ```json
   {
     "mcpServers": {
       "fleetdeck": {
         "command": "<path-to-uvx>",
         "args": ["--from", "git+https://github.com/ngenieer/fleetdeck-mcp", "fleetdeck-mcp"],
         "env": {
           "FLEETDECK_CWD": "<your-projects-folder>",
           "FLEETDECK_RELAY_URL": "<relay-address>"
         }
       }
     }
   }
   ```

   `<path-to-uvx>`에는 `which uvx`를 실행하면 나오는 경로를, `<your-projects-folder>`에는 프로젝트 폴더의 전체 경로를 넣습니다. 0.1.3보다
   새로운 릴리스에서는 `"args": ["fleetdeck-mcp"]`만으로 충분합니다. 키 파일이 `~/.config/fleetdeck/relay-secrets.env`에 있지 않다면
   `FLEETDECK_RELAY_KEY_FILE`도 설정하세요.

4. 제대로 적었는지 확인합니다. 이름과 판정만 나오고 값은 나오지 않습니다.

   ```sh
   python3 - <<'EOF'
   import json, pathlib, re
   path = pathlib.Path.home() / ".config/Claude/claude_desktop_config.json"
   server = json.loads(path.read_text())["mcpServers"]["fleetdeck"]
   env = server.get("env", {})
   for name, value in env.items():
       print(name, "is set" if value.strip() else "is EMPTY")
   url = env.get("FLEETDECK_RELAY_URL", "")
   print("command:", "is a full path" if server.get("command", "").startswith("/") else "NOT A FULL PATH")
   print("relay address:", "looks right" if re.fullmatch(r"https://[^/\s<>]+/?", url) else "MISSING OR WRONG")
   EOF
   ```

   주소가 맞으면 `looks right`, 빠졌거나 틀리면 `MISSING OR WRONG`이 나옵니다. 키 파일도 확인합니다. `600`과 `2`(키 두 개가 모두
   있음)가 차례로 나와야 합니다.

   ```sh
   stat -c '%a' ~/.config/fleetdeck/relay-secrets.env
   grep -cE '^(CONNECTOR|SIGNAL)_KEY=.{32,}$' ~/.config/fleetdeck/relay-secrets.env
   ```

5. Claude Desktop을 다시 켭니다.

### 6. 첫 시험

1. Claude Desktop에서 **새** 대화를 열고 **+** → **Connectors**에서 커넥터를 켭니다.
2. 점검을 요청합니다.

   ```text
   fleetdeck의 self_check를 실행하고 config.relay와 config_warning을 알려 줘.
   ```

   `config.relay.on`이 `true`이고 `config_warning`이 없어야 합니다.

3. 1분 넘게 걸리는 일을 맡깁니다. 금방 끝나는 일은 중계를 거치지 않고 답이 바로 돌아오기 때문입니다. `<project-folder>`는 내 프로젝트
   폴더로 바꾸세요.

   ```text
   fleetdeck으로 <project-folder>에 Claude Code 창을 열고, 아무것도 고치지 말고 코드를 읽어서 모든 부분을 자세히 설명하는 개요를
   쓰게 해 줘. 완료 중계로 기다렸다가 답이 오면 요약해 줘.
   ```

4. 대화가 `wait_for_completion`을 부르고 응답을 마치면 정상입니다. 아무것도 입력하지 말고 기다리세요.
5. 창의 일이 끝나면 대화가 스스로 이어져 `get_reply`로 답을 읽고 요약해 줍니다.

끝나면 `self_check`를 한 번 더 요청하세요. `config.relay.last_send.outcome`이 `ok`여야 합니다. 대화가 깨어나기까지 걸리는 시간은 일정하지
않습니다. 일이 끝나고 약 4초 만에 깨어난 시험도 있고, 약 12분이 걸린 시험도 있습니다.

## 문제 해결

먼저 fleetdeck의 `self_check`를 요청하세요. 결과에 주소와 키는 나오지 않습니다.

| 증상 | 원인 | 해결 방법 |
|---|---|---|
| 중계 서버가 **503**으로 답하거나 `last_send.outcome: "http 503"`이 나옴 | 서버에 쓸 수 있는 키가 없습니다 | 2단계를 `--secrets-file`까지 넣어 다시 실행합니다 |
| 커넥터를 추가할 때나 대화에서 **401**이 나옴 | 커넥터가 키를 보내지 않거나 틀린 키를 보냅니다 | 커넥터를 지우고 4단계를 다시 합니다. **Send as**는 **Authorization: Bearer**여야 합니다 |
| `last_send.outcome: "http 401"` | 키 파일의 `SIGNAL_KEY`가 배포한 키와 다르거나, 컴퓨터 시계가 5분 넘게 어긋났습니다(이때는 `clock_offset_s`가 함께 나옵니다) | 2단계를 다시 하거나 시계를 맞춥니다. fleetdeck이 5분 안에 다시 시도합니다 |
| `last_send.outcome: "http 404"` | `FLEETDECK_RELAY_URL`이 다른 Worker의 주소입니다 | 2단계에서 나온 주소를 넣습니다 |
| `config.relay.on`이 `false` | 함께 나오는 `why_off`나 `problem`에 이유가 있습니다. 주소를 설정하지 않음, `https://`로 시작하지 않음, 키 파일이 없거나 다른 사람도 읽을 수 있음 등입니다 | 원인을 고치고 앱을 완전히 종료한 뒤 다시 켭니다. 키 파일 권한은 `chmod 600`으로 고칩니다 |
| `config_warning`에 `FLEEDECK_RELAY_URL` 같은 이름이 나옴 | 설정 이름에 오타가 있어 무시되고 있습니다 | "did you mean" 뒤에 나온 이름으로 고칩니다 |
| `self_check`에 `config.relay`가 없음 | fleetdeck 0.1.3 이하가 실행 중이거나 앱이 완전히 종료되지 않았습니다 | 5단계를 처음부터 다시 합니다 |
| 대화에 fleetdeck 도구가 안 보임 | 서버가 시작되지 않았습니다. 대부분 `command`가 전체 경로가 아니거나 JSON 문법이 틀린 경우입니다 | 5단계 4번의 확인 명령을 실행하고 `~/.config/Claude/logs/mcp-server-fleetdeck.log`를 봅니다 |
| 대화에 `wait_for_completion`이 안 보임 | 이 대화에서 커넥터가 꺼져 있습니다 | **+** → **Connectors**에서 켭니다. 그래도 안 되면 새 대화를 엽니다 |
| 대화가 기다리지 않거나 직접 확인하라고 함 | 기다릴지는 모델이 판단합니다 | "완료 중계로 기다려 줘"라고 말합니다 |
| 일이 끝나지 않았는데 `wait_for_completion`이 실패하거나 바로 끝남 | 이 대화에서 MCP tasks를 쓸 수 없습니다(4단계의 요금제 설명 참고) | 시크릿 대화가 아닌 새 대화에서 해 봅니다. 무료 요금제라면 계정에 이 기능이 없을 수 있습니다 |
| 대화가 늦게 깨어남 | 한동안 조용했던 대화는 사용자가 다시 입력할 때에야 결과를 확인하기도 합니다. 정확한 원인은 모릅니다 | "끝났어?"처럼 아무 말이나 입력합니다. 오래 걸리는 일은 대화에 나중에 확인할 예약도 걸어 달라고 하세요 |
| 깨어났는데 일이 끝나지 않음(`needs_user`) | 창이 30초 넘게 사용자의 승인을 기다리고 있습니다 | 그 창에서 직접 답한 뒤, 대화에 계속 기다려 달라고 합니다 |

실제 일을 맡기지 않고 오래 기다리는 시험만 해 볼 수도 있습니다. 아래 명령은 감시를 하나 등록해 대화에 알려 줄 감시 ID(`watch_id`)를 보여 주고, 25분
뒤에 `done`을 보냅니다.

```sh
node --env-file="$HOME/.config/fleetdeck/relay-secrets.env" scripts/long-wait.js <relay-address> 25
```

서버 기록은 이렇게 봅니다.

```sh
npx wrangler@4 tail fleetdeck-relay --format pretty
```

커넥터 요청의 메서드, 프로토콜 버전, 확장 이름과 신호의 상태, 요청을 거부한 이유만 기록됩니다. 키, 감시 ID, 헤더, 본문은 기록하지
않습니다. `--format json`은 쓰지 마세요. Wrangler가 요청마다 URL과 헤더를 덧붙입니다.

## 키

| 비밀값 | 쓰는 쪽 | 할 수 있는 일 |
|---|---|---|
| `CONNECTOR_KEY` | Claude가 `Authorization: Bearer …`로 보냄 | 기다리기만 할 수 있고, 상태는 보고할 수 없습니다 |
| `SIGNAL_KEY` | fleetdeck이 서명(HMAC-SHA256)에만 쓰고 보내지는 않음 | 상태 보고만 할 수 있고, 기다리거나 읽을 수 없습니다 |

둘 다 있어야 하며, 공백 없이 32자 이상이고 서로 달라야 합니다. **그렇지 않으면 서버는 모든 요청에 503으로 답합니다.**

Claude는 커넥터 키를 다시 보여 주지 않고, 키만 바꿀 수도 없습니다. 바꾸려면 커넥터를 지우고 다시 추가하세요.

**두 키를 모두 바꾸려면** `relay-secrets.env`를 다른 곳으로 옮기고 1, 2단계를 다시 한 다음, 커넥터를 지우고 새 키로 추가합니다. 새로
배포하는 순간 이전 키는 쓸 수 없게 됩니다. fleetdeck은 새 파일을 알아서 읽습니다.

## 모두 제거하기

1. Claude Desktop을 종료하고 설정에서 `FLEETDECK_RELAY_URL`을 뺀 뒤 다시 켭니다.
2. <https://claude.ai/customize/connectors/yours>에서 커넥터를 고르고 점 세 개 메뉴에서 **Remove**를 누릅니다.
3. 이 폴더에서 Worker와 저장된 데이터를 지웁니다.

   ```sh
   npx wrangler@4 delete --name fleetdeck-relay
   ```

4. 키 파일을 지우고, Cloudflare를 달리 쓰지 않는다면 로그아웃합니다.

   ```sh
   rm ~/.config/fleetdeck/relay-secrets.env
   npx wrangler@4 logout
   ```

커넥터를 Worker보다 먼저 지우세요. Worker가 먼저 없어지면, 기다리던 대화에서 상태 확인이 실패하고 추적이 중단되었다는 안내가
나옵니다.

## 개발

```sh
npm test
```

로컬 Workers 환경에서 실행하려면 임의로 만든 키 두 개를 `.dev.vars`에 넣습니다(git에서 제외되어 있습니다). 그런 다음 서버를 켜고, 다른
터미널에서 점검합니다.

```sh
npx wrangler@4 dev --port 8787
```

```sh
node --env-file=.dev.vars scripts/smoke.js http://127.0.0.1:8787
```
