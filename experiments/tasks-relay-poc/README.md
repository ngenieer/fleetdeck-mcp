# tasks-relay-poc

claude.ai 커스텀 커넥터가 [MCP Tasks 확장](https://modelcontextprotocol.io/extensions/tasks/overview)
(`io.modelcontextprotocol/tasks`, 프로토콜 2026-07-28)의 완료를 받아 대화를 스스로 이어 가는지
확인하는 시험용 서버다. 확인이 끝나면 지운다.

타이머 도구 `wait_demo` 하나만 있다. PC나 fleetdeck에 접근하지 않고, 비밀값과 저장소를 쓰지 않으며,
런타임 의존성도 없다.

| 요청 | 응답 |
| - | - |
| tasks를 선언한 `wait_demo(seconds)` (기본 180, 5~600) | 즉시 task. 시간이 지나면 `tasks/get`이 `completed`와 결과를 준다 |
| tasks를 선언하지 않은 `wait_demo` | 기다리지 않고 "이 클라이언트는 tasks를 선언하지 않음 (프로토콜 …)" |
| 잘못되었거나 만료된 taskId | `-32602` |
| 선언 없이 보낸 `tasks/*` | `-32021` |

`initialize` 방식의 이전 프로토콜(2025-03-26 ~ 2025-11-25)도 최소한으로 받는다. 받지 않으면 그런
클라이언트는 연결부터 실패해서 "선언하지 않음"이라는 답을 볼 수 없다. 이 경로에서는 task를 만들지 않는다.

## 로컬 테스트

Node 22 이상에서 이 폴더를 열고 실행한다.

```sh
node --test
```

## 배포

Cloudflare 계정이 필요하다. 이 폴더에서 실행한다.

```sh
npx wrangler@4 login
npx wrangler@4 deploy
```

출력된 `https://tasks-relay-poc.<계정 하위 도메인>.workers.dev` 뒤에 `/mcp`를 붙인 것이 커넥터 URL이다.
인증이 없으므로 URL을 아는 사람은 누구나 타이머를 호출할 수 있다. URL을 공개하지 말고 시험 후 지운다.

## claude.ai 커넥터 등록

Pro·Max 기준이며 [도움말](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)을 따랐다.

1. <https://claude.ai/customize/connectors> 를 연다.
2. **+ Add** → **Add custom connector**.
3. `/mcp`까지 포함한 URL을 넣고 **Continue**.
4. **Sign-in method**를 **No sign-in**으로 둔다.
5. **Add**.

Team·Enterprise에서는 Owner가 **Organization settings > Connectors**에서 **Add** → **Custom** → **Web**으로
추가한 뒤, 각자 커넥터 화면에서 **Connect**를 누른다.

## 시험

[Claude 문서](https://code.claude.com/docs/en/mcp#mcp-tasks-in-the-cloud)에 따르면 tasks는 통합 Claude 환경의
**새 채팅**에서 동작한다. 기존 채팅은 안 될 수 있고, Free 요금제는 일부 계정만 된다. Free·Team·Enterprise의
시크릿 채팅과 HIPAA·ZDR 조직도 제외된다.

1. 다른 터미널에서 로그를 켠다. `pretty`를 꼭 붙인다. `json` 형식은 요청 URL과 헤더까지 출력한다.

   ```sh
   npx wrangler@4 tail tasks-relay-poc --format pretty
   ```

2. 새 채팅에서 **+** → **Connectors**로 이 커넥터를 켠다.
3. 이렇게 보낸다: `wait_demo를 seconds 180으로 한 번만 호출하고, 시작됐다고만 답한 뒤 턴을 끝내줘.`
4. **아무 메시지도 보내지 않고** 5분쯤 기다린다. 메시지를 보내면 그때 상태를 다시 확인하므로, 대화가
   스스로 깨어난 것인지 구분할 수 없다.
5. 같은 시험을 한 번 더 하되, 이번에는 채팅 창을 닫았다가 5분 뒤에 연다.

| 관찰 | 뜻 |
| - | - |
| 메시지 없이 "180초 대기 완료"가 올라옴 | 완료 시 대화가 깨어난다 |
| 로그에 `tasks/get`이 있는데 대화는 조용함 | 완료는 확인하지만 대화를 깨우지 않는다 |
| 호출이 3분 동안 끝나지 않다가 결과가 나옴 | task를 쓰지만 대화가 기다린다 |
| "선언하지 않음 (프로토콜 2026-07-28)" | 새 프로토콜이지만 이 채팅에는 tasks가 꺼져 있다 |
| "선언하지 않음 (프로토콜 2025-…)" | 이전 프로토콜로 연결되었다 |
| `tools/call` 로그가 없음 | 도구가 호출되지 않았다. 커넥터 연결부터 확인한다 |

로그에는 메서드 이름, 프로토콜 버전, 선언된 확장 이름만 남는다. 예:

```json
{"method":"tools/call","protocolVersion":"2026-07-28","extensions":["io.modelcontextprotocol/tasks"]}
```

Cloudflare의 호출 로그(invocation logs)에는 요청 정보가 담기므로 `wrangler.jsonc`에서 껐다.

## 시험 후 삭제

1. <https://claude.ai/customize/connectors/yours> 에서 커넥터를 고르고 점 세 개 메뉴 → **Remove**.
2. 이 폴더에서 Worker를 지운다.

   ```sh
   npx wrangler@4 delete --name tasks-relay-poc
   ```

3. 이 컴퓨터의 Cloudflare 로그인도 필요 없으면 `npx wrangler@4 logout`.

## 한계

- **취소는 접수만 된다.** taskId가 올바르면 `tasks/cancel`에 성공으로 답하지만, 기록할 곳이 없어 task는
  `cancelled`가 되지 않는다. 이후에도 `working`이었다가 제시간에 `completed`가 된다. 규격은 취소를 협조적
  동작으로 정의해 이를 허용한다. 서버에서 멈출 작업은 원래 없다. 실제로 취소하려면 Durable Objects 같은
  저장소가 필요하다.
- **taskId를 위조할 수 있다.** taskId는 `v1.<시작 ms>.<초>.<난수 128비트>`이고, 비밀값을 쓰지 않으므로 서명도
  없다. 형식과 범위가 맞으면 발급한 적 없는 값도 받는다. 얻을 수 있는 것은 타이머 결과뿐이지만,
  실제 작업을 다루는 서버에 이 방식을 그대로 쓰면 안 된다.
- **호출자를 구분하지 않는다.** 규격은 task 요청마다 권한을 확인하라고 하지만 이 서버에는 인증이 없다.
- task는 대기 시간이 끝나고 24시간 뒤 만료된다.
- `subscriptions/listen`은 구현하지 않아 `-32601`로 답한다. Claude는 `notifications/tasks`를 쓰지 않고
  `tasks/get`으로 확인한다고 문서에 적혀 있다.
- `tasks/*` 요청에 `Mcp-Name` 헤더가 없어도 받는다(값이 다르면 거부). 헤더 누락과 "확인하러 오지 않음"을
  혼동하지 않기 위해서다.
