# MCP Hub Agent API 명세 (외부 Agent 연동용)

- 기본 주소: `http://127.0.0.1:8000`
- OpenAPI 스펙: `GET /openapi.json`. Swagger UI는 `/docs`에서 볼 수 있습니다. Claude·Gemini 등에 function(tool)으로 등록할 때 이 스펙을 그대로 쓰면 됩니다.
- 인증: `Authorization: Bearer <API_KEY>` 헤더를 보냅니다. `X-API-Key: <API_KEY>`도 허용합니다.
  - 키는 `.env`의 `HUB_API_KEYS=claude:키1,gemini:키2,modu:키3` 형식으로 외부 Agent마다 따로 발급합니다.
  - `HUB_AUTH_ENABLED=false`로 설정하면 키를 지우지 않고도 인증을 끌 수 있습니다(REST와 `/mcp` 모두). 신뢰할 수 있는 내부망에서 테스트할 때만 쓰세요. 접속할 수 있는 누구나 Hub를 사용할 수 있습니다.
  - 키를 하나도 설정하지 않으면 인증이 꺼집니다(개발용).

---

## 1. `POST /v1/query`: 자연어 질의

### 요청
```json
{
  "query": "2025년 청년 실업률과 관련 법률안 발의 현황 알려줘",
  "stream": false,
  "servers": null,
  "mode": "answer",
  "max_steps": null,
  "session_id": null,
  "options": { "include_tool_results": true, "language": "ko" }
}
```
| 필드 | 설명 |
|---|---|
| `query` | 자연어 질문 (필수) |
| `stream` | `false`이면 JSON 한 번에, `true`이면 SSE(`text/event-stream`)로 응답 |
| `servers` | 사용할 서버 id 목록(예: `["law"]`). `null`이면 Qwen이 자동으로 고릅니다 |
| `mode` | `answer`이면 최종 답변까지 생성. `tools_only`이면 답변 없이 도구 결과만 돌려줍니다. 외부 Agent가 직접 추론할 때 씁니다 |
| `max_steps` | 도구 호출 반복 최대 횟수(1~12). 기본값은 `AGENT_MAX_STEPS` |
| `session_id` | 같은 값을 보내면 이전 문답을 이어서 처리합니다(인메모리, 최근 10턴) |
| `options.include_tool_results` | `tool_calls[].result_preview` 포함 여부 |
| `options.language` | 답변 언어(`ko`, `en` …) |

### JSON 응답 (`stream: false`)
```json
{
  "request_id": "req_3f2a...",
  "session_id": null,
  "answer": "2025년 청년(15~29세) 실업률은 ...",
  "routed_servers": ["kosis", "bill"],
  "route_reason": "통계와 국회 의안 정보가 모두 필요",
  "tool_calls": [
    {
      "call_id": "call_ab12",
      "server": "kosis",
      "tool": "kosis_search",
      "arguments": {"keyword": "청년 실업률"},
      "status": "ok",
      "latency_ms": 820,
      "result_preview": "...",
      "error": null
    }
  ],
  "sources": [{"server": "kosis", "tool": "kosis_search", "arguments": {"keyword": "청년 실업률"}}],
  "errors": [{"server": "bill", "message": "server unavailable"}],
  "usage": {"prompt_tokens": 5120, "completion_tokens": 640, "steps": 3},
  "elapsed_ms": 15400,
  "finish_reason": "stop"
}
```

`tool_calls[].error`에는 MCP 오류 메시지 외에 Hub가 호출을 실행하지 않은 경우 다음 값이 옵니다(`status: "error"`, `latency_ms: 0`, `sources`에서는 빠짐).

| 값 | 뜻 |
|---|---|
| `duplicate call` | 같은 요청에서 같은 도구를 같은 인자(또는 `limit` 같은 결과 개수 인자만 다르게)로 이미 호출함 |
| `call limit` | 같은 요청에서 그 도구의 호출 한도(`servers.yaml`의 `tool_call_limits`)에 도달함 |
| `total call limit` | 같은 요청에서 전체 도구 호출 한도(`AGENT_MAX_TOOL_CALLS` 10 + 서버 1개 추가마다 `AGENT_TOOL_CALLS_PER_EXTRA_SERVER` 5)에 도달해 실행하지 않음 |
| `tool blocked` | 같은 요청에서 그 도구가 연속으로 연결 실패(시간 초과·5xx 등, 기본 2회 `AGENT_MAX_CONSECUTIVE_TOOL_ERRORS`)해 더 부르지 않음 |
| `timeout` | MCP 서버가 시간 제한(`timeout_s`) 안에 응답하지 않음 |

`finish_reason` 값의 뜻은 다음과 같습니다.

| 값 | 뜻 |
|---|---|
| `stop` | 정상 종료 |
| `max_steps` | 반복 한도나 전체 도구 호출 한도에 도달해 그때까지의 결과로 답함 |
| `timeout` | 전체 시간 한도에 도달 |
| `error` | 내부 오류. `errors`에 사유가 들어 있습니다 |

### SSE 응답 (`stream: true`)
`event:`와 `data:`(JSON) 쌍이 이어서 옵니다. 15초마다 keep-alive 주석(`: ping`)이 섞여 옵니다.

| event | data | 설명 |
|---|---|---|
| `start` | `{request_id}` | 시작 |
| `route` | `{servers, reason, method}` | 선택된 서버. method는 `llm`, `keyword`, `forced`, `single`, `all` 중 하나 |
| `tool_call` | `{call_id, name, arguments, step}` | 도구 호출 시작. name은 `{server}__{tool}` 형식 |
| `tool_result` | `{call_id, server, tool, status, latency_ms, preview}` | 도구 결과 |
| `token` | `{text, step}` | 답변 텍스트 조각 |
| `answer_reset` | `{step}` | 앞서 받은 token이 최종 답변이 아니었다는 표시. 화면의 답변을 지웁니다 |
| `error` | `{server, message, fatal}` | 서버나 도구 단위 오류. `fatal=true`이면 곧 `done`이 옵니다 |
| `done` | JSON 응답과 같은 객체 | 종료. **최종 답변의 기준은 `done.answer`입니다** |

예:
```
event: start
data: {"request_id": "req_..."}

event: route
data: {"servers": ["law"], "reason": "법령 조문 질문", "method": "llm"}

event: tool_call
data: {"call_id": "call_1", "name": "law__get_law_text", "arguments": {"lawId": "...", "jo": "60"}, "step": 1}

event: tool_result
data: {"call_id": "call_1", "server": "law", "tool": "get_law_text", "status": "ok", "latency_ms": 930, "preview": "제60조(연차 유급휴가) ..."}

event: token
data: {"text": "근로기준법 제60조에 따르면", "step": 2}

event: done
data: {"request_id": "req_...", "answer": "...", ...}
```

클라이언트 연결이 끊기면 서버는 진행 중인 처리를 취소합니다.

---

## 2. 보조 엔드포인트

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/v1/servers` | 서버 목록과 상태. status는 `unknown`, `healthy`, `degraded`, `missing_credentials`, `circuit_open`, `disabled` 중 하나이며 도구 수도 함께 옵니다 |
| GET | `/v1/tools?server=law` | 도구 목록(이름, 설명, 입력 스키마). server를 생략하면 사용 가능한 전체 |
| POST | `/v1/tools/call` | `{server, tool, arguments}`를 받아 LLM 없이 MCP 도구를 직접 호출 |
| POST | `/v1/admin/servers/reload` | `config/servers.yaml`을 다시 읽어 무중단 반영 |
| GET | `/healthz` | 프로세스 생존 확인(인증 없음) |
| GET | `/readyz` | 사용 가능한 MCP 서버가 하나 이상인지 확인(인증 없음) |

오류 코드는 다음과 같습니다.

| 코드 | 뜻 |
|---|---|
| 401 | API Key 오류 |
| 404 | 알 수 없는 서버 |
| 422 | 요청 형식 오류 |
| 502 | MCP 호출 실패 |
| 503 | 서버를 사용할 수 없음 |

---

## 3. 호출 예시

```bash
# JSON
curl -s http://127.0.0.1:8000/v1/query \
  -H "Authorization: Bearer change-me-claude" -H "Content-Type: application/json" \
  -d '{"query":"근로기준법 제60조 연차휴가 내용 알려줘"}'

# SSE
curl -N http://127.0.0.1:8000/v1/query \
  -H "Authorization: Bearer change-me-claude" -H "Content-Type: application/json" \
  -d '{"query":"최근 5년 합계출산율 추이","stream":true}'
```

```python
# Python 클라이언트 (httpx), SSE 소비
import httpx, json

with httpx.stream("POST", "http://127.0.0.1:8000/v1/query",
                  headers={"Authorization": "Bearer change-me-claude"},
                  json={"query": "청년 실업률 추이", "stream": True}, timeout=None) as r:
    event = None
    for line in r.iter_lines():
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            data = json.loads(line[6:])
            if event == "token":
                print(data["text"], end="", flush=True)
            elif event == "done":
                print("\n\n[출처]", data["sources"])
```

## 4. MCP 게이트웨이 (`/mcp`)
Hub 자체가 MCP 서버(Streamable HTTP, stateless)로도 동작합니다. MCP를 지원하는 클라이언트는 REST 대신 이 주소를 커넥터로 등록하면 됩니다.

- 주소: `http://127.0.0.1:8000/mcp`
- 인증: REST와 같은 Hub API Key를 `Authorization: Bearer <키>` 헤더로 보냅니다(`X-API-Key`도 허용). 키가 없거나 틀리면 401입니다.
- 노출 도구:

| 도구 | 설명 | 끄는 설정 |
|---|---|---|
| `ask_public_data(query, servers?, mode?)` | Hub의 Qwen Agent가 서버 선택, 도구 호출, 답변 작성까지 처리합니다(`/v1/query`와 같음). 결과 텍스트는 답변 뒤에 근거 도구 호출 목록이 붙고, `structuredContent`에는 `/v1/query`의 JSON 응답 전체가 들어갑니다. 클라이언트가 `progressToken`을 보내면 진행 알림(`route`, `tool_call`, `tool_result`)을 보냅니다 | `GATEWAY_EXPOSE_ASK=false` |
| `{server}__{tool}` (현재 33개) | 등록된 MCP 서버의 원본 도구를 그대로 중계합니다. 외부 Agent가 직접 고릅니다 | `GATEWAY_EXPOSE_TOOLS=false` |

게이트웨이 전체를 끄려면 `GATEWAY_ENABLED=false`로 설정합니다.

클라이언트 등록 예 (Claude Code):
```bash
claude mcp add --transport http MCP-HUB-AGENT http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer <HUB_API_KEY>"
```

Python (MCP SDK):
```python
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async with httpx.AsyncClient(headers={"Authorization": "Bearer <HUB_API_KEY>"}, timeout=httpx.Timeout(30, read=400)) as http:
    async with streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("ask_public_data", {"query": "근로기준법 제60조 요약"})
            print(res.content[0].text)
```

`ask_public_data`는 수십 초에서 수 분이 걸릴 수 있습니다. 클라이언트의 도구 호출 타임아웃을 넉넉하게 잡으세요.

### 내부망의 다른 PC에서 등록하기
Hub PC 쪽 준비 (`.env`):
```
HUB_HOST=0.0.0.0                 # 모든 네트워크 주소에서 접속 허용
HUB_API_KEYS=이름:무작위키,...    # 견본 키(change-me-*)는 반드시 교체
GATEWAY_EXPOSE_TOOLS=false       # (선택) ask_public_data 만 노출
```
서버를 재시작한 뒤, 다른 PC에서 `curl http://<Hub PC IP>:8000/healthz`가 `{"status":"ok"}`를 돌려주면 연결 준비가 된 것입니다. Hub PC의 IP는 macOS에서 `ipconfig getifaddr en0`로 확인합니다.

다른 PC에서 등록하는 방법 (`<HUB_IP>`와 `<HUB_API_KEY>`는 실제 값으로 바꿉니다). `HUB_AUTH_ENABLED=false`이면 아래 예시에서 `Authorization` 헤더 부분을 빼면 됩니다(예: `claude mcp add --transport http MCP-HUB-AGENT http://<HUB_IP>:8000/mcp`).

**Claude Code**
```bash
claude mcp add --transport http MCP-HUB-AGENT http://<HUB_IP>:8000/mcp \
  --header "Authorization: Bearer <HUB_API_KEY>"
```

**Gemini CLI** (`~/.gemini/settings.json`)
```json
{
  "mcpServers": {
    "MCP-HUB-AGENT": {
      "httpUrl": "http://<HUB_IP>:8000/mcp",
      "headers": { "Authorization": "Bearer <HUB_API_KEY>" },
      "timeout": 400000
    }
  }
}
```

**Claude Desktop** (`claude_desktop_config.json`). 로컬 설정 파일로는 stdio 서버만 등록할 수 있어서 `mcp-remote` 브리지를 씁니다(Node.js 필요):
```json
{
  "mcpServers": {
    "MCP-HUB-AGENT": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://<HUB_IP>:8000/mcp", "--allow-http",
               "--header", "Authorization:Bearer ${HUB_API_KEY}"],
      "env": { "HUB_API_KEY": "<HUB_API_KEY>" }
    }
  }
}
```
설정 화면의 "커스텀 커넥터"는 Anthropic 클라우드에서 접속하는 방식이라 내부망 주소에는 닿지 않습니다.

주의할 점:
- Hub PC가 잠자기에 들어가거나 IP가 바뀌면(DHCP) 접속이 끊깁니다. 계속 쓰려면 잠자기를 끄고, 공유기에서 IP를 고정하는 것이 좋습니다.
- 통신은 HTTP(암호화 없음)입니다. 신뢰할 수 있는 내부망에서만 쓰세요. 외부에 열 때는 HTTPS 리버스 프록시를 앞에 두어야 합니다.
- macOS 방화벽을 켜면 Python의 들어오는 연결을 허용해야 합니다.

## 5. 외부 Agent별 연동 요령
- **MCP를 지원하는 클라이언트 (Claude Desktop/Code, Gemini CLI 등)**: `/mcp`를 커넥터로 등록합니다(위 4절). 별도 코드가 필요 없습니다.
- **Claude / Gemini API (function calling)**: `/v1/query`를 도구 하나(`ask_public_data(query, servers?)`)로 등록하고, 응답의 `answer`와 `sources`를 사용합니다.
- **외부 Agent가 직접 추론하려는 경우**: `mode: "tools_only"`로 원자료만 받거나, `/v1/tools`와 `/v1/tools/call`로 도구를 직접 다룹니다.
- **채팅 UI(모두의 AI 등)**: `stream: true`로 받아 `token`을 화면에 이어 붙이고, `answer_reset`을 받으면 지우고, `done`에서 출처를 표시합니다.
