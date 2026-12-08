# MCP Hub Agent: 개발 계획 및 아키텍처

## 1. Context
- 공공데이터 MCP 서버(법령·KOSIS·열린국회)를 한곳에서 관리하고, 외부 Agent(Claude, Gemini, 모두의 AI 등)가 **HTTP API 하나**로 질의하게 하는 중계 Agent를 만든다.
- 내부 추론은 **로컬 PC의 Qwen**이 맡는다. 질문 해석 → 도구 선택 → MCP 호출 → 결과 종합 순서로 진행한다.
- 응답 방식은 **JSON(동기)**과 **Streaming(SSE)** 두 가지다.
- MCP 서버는 계속 늘어난다. 그래서 **설정 파일에 항목만 추가하면 코드 수정 없이** 붙어야 한다.
- 역할 분담: 계획·아키텍처·코딩 모두 Claude가 맡는다. 구현 결정과 진행 현황은 docs/DEVELOPMENT.md에 기록한다.

## 2. 사전 조사 결과 (2026-12-08 실측)
| 서버 | Transport | 인증 | 도구(일부) |
|---|---|---|---|
| law `https://mcp.gomdori.app/law` | Streamable HTTP, JSON 응답, protocol 2025-06-18 | 없음 (선택: `law_oc`/`x-api-key` 헤더) | search_law, get_law_text, legal_research, legal_analysis, search_decisions, get_decision_text, get_annexes, ordinance_radar, discover_tools, execute_tool |
| kosis `https://kosismcp2026.vercel.app/api/mcp` | Streamable HTTP, **SSE 응답**, protocol 2025-03-26, `listChanged` | 없음 | kosis_search, kosis_get_data, kosis_table_info, kosis_meta, kosis_list, kosis_indicator, kosis_region_code, kosis_item_search, kosis_local_search, kosis_validate |
| bill `https://korean-bill-debate-mcp.vercel.app/mcp` | Streamable HTTP | **401: OAuth 또는 개인 연결 토큰(Bearer) 필요**, scope `mcp:tools offline_access` | (토큰을 받은 뒤 확인) |

여기서 나오는 설계 요구사항은 세 가지다.
- 응답 형식이 서버마다 다르다(JSON과 SSE). 공식 `mcp` Python SDK의 `streamablehttp_client`가 둘 다 처리한다.
- 서버별 인증 방식을 플러그인처럼 갈아 끼울 수 있어야 한다(none / header / bearer / oauth).
- 도구 수가 30개를 넘고 계속 늘어난다. 로컬 Qwen의 컨텍스트와 도구 선택 정확도를 지키려면 **2단계 라우팅**(서버 선택 → 그 서버의 도구만 노출)이 필요하다.

## 3. 기술 스택
- Python 3.12, 패키지 관리 `uv`
- API 서버: **FastAPI** + `sse-starlette`(SSE), Uvicorn
- MCP 클라이언트: 공식 **`mcp` SDK** (`mcp.client.streamable_http.streamablehttp_client`, `ClientSession`)
- LLM: 로컬 Qwen(Qwen3 계열 권장, function calling 지원)을 **OpenAI 호환 엔드포인트**로 호출한다. Ollama `http://localhost:11434/v1`, vLLM, LM Studio 모두 가능하다. 클라이언트는 `openai` SDK(AsyncOpenAI, base_url만 교체)
- 설정: `pydantic-settings` + `servers.yaml`
- 캐시: 기본은 인메모리 TTL(`cachetools`), 필요하면 Redis로 교체
- 로깅·추적: `structlog`(JSON 로그), request_id 전파
- 테스트: `pytest`, `pytest-asyncio`, `respx`(HTTP 목)

## 4. 아키텍처

```
 외부 Agent (Claude / Gemini / 모두의 AI / 기타)
        │  HTTPS  (API Key)
        ▼
┌──────────────────────── MCP Hub Agent (FastAPI) ────────────────────────┐
│ API Layer   POST /v1/query  (stream=false → JSON, true → SSE)            │
│             GET /v1/servers, GET /v1/tools, POST /v1/tools/call (직접호출)│
│             POST /v1/admin/servers/reload, GET /healthz                   │
│                     │                                                     │
│ Orchestrator (Agent Loop)                                                │
│   1) Router: 질문 → 관련 서버 선택 (Qwen, 서버 description 기반)          │
│   2) Planner/Executor: 선택 서버 도구만 노출 → Qwen tool-call 반복       │
│      (max_steps, 병렬 tool 실행, 결과 요약/절단)                          │
│   3) Synthesizer: 최종 답변 + 출처(서버/도구/인자) 생성                    │
│        │ events (AsyncIterator[AgentEvent])                               │
│        ├──────────► JSON 응답 집계기 / SSE 인코더                         │
│        ▼                                                                  │
│ LLM Adapter (OpenAI 호환 → 로컬 Qwen)                                    │
│ MCP Layer                                                                 │
│   ServerRegistry ← servers.yaml (hot reload)                              │
│   ConnectionManager: 서버별 세션 풀, initialize, 재연결, 타임아웃         │
│   ToolCatalog: tools/list 캐시, listChanged 반영, 이름 네임스페이스       │
│   AuthProvider: none | header | bearer | oauth(refresh)                   │
└──────────────────────────────────────────────────────────────────────────┘
        │ Streamable HTTP (JSON / SSE)
        ▼
  law MCP      kosis MCP      bill MCP      (+ 앞으로 추가될 서버)
```

### 핵심 설계 원칙
1. **코어는 한 개, 응답 방식은 어댑터로 분리**: Orchestrator는 항상 `AsyncIterator[AgentEvent]`만 내보낸다. SSE는 이벤트를 그대로 전송하고, JSON은 이벤트를 모아 하나의 응답으로 만든다. 두 모드의 로직이 따로 갈라지지 않는다.
2. **서버 추가는 설정만으로**: `servers.yaml`에 항목을 추가하고 reload 하면 끝난다. 서버별로 특수 처리가 필요하면 `hooks` 플러그인(선택)으로 넣는다.
3. **도구 네임스페이스**: LLM에는 도구를 `{server_id}__{tool_name}` 이름으로 노출한다(예: `law__search_law`). 서버끼리 도구 이름이 겹쳐도 충돌하지 않는다.
4. **로컬 LLM 친화**: 2단계 라우팅, 도구 description 길이 제한, MCP 결과는 N자까지 자르고 필요하면 요약, `max_steps` 제한을 둔다.
5. **장애 격리**: 서버별 타임아웃·재시도·서킷브레이커를 둔다. 서버 하나가 죽어도 나머지 서버로 답한다(부분 실패를 응답에 표시).

## 5. 디렉터리 구조
```
mcp-hub-agent/
├─ pyproject.toml
├─ .env.example                  # LLM_BASE_URL, LLM_MODEL, HUB_API_KEYS, BILL_MCP_TOKEN ...
├─ config/servers.yaml           # MCP 서버 레지스트리
├─ src/mcp_hub/
│  ├─ main.py                    # FastAPI app factory, lifespan(연결 초기화/종료)
│  ├─ settings.py                # pydantic-settings
│  ├─ api/
│  │  ├─ routes_query.py         # POST /v1/query (JSON/SSE 분기)
│  │  ├─ routes_tools.py         # /v1/servers, /v1/tools, /v1/tools/call
│  │  ├─ routes_admin.py         # reload, health
│  │  ├─ auth.py                 # 외부 Agent API Key 검증
│  │  └─ schemas.py              # Request/Response/Event pydantic 모델
│  ├─ mcp/
│  │  ├─ registry.py             # servers.yaml 로드·검증·reload
│  │  ├─ connection.py           # streamablehttp_client + ClientSession 수명관리
│  │  ├─ catalog.py              # tools/list 캐시, 네임스페이스, JSON Schema 정리
│  │  ├─ auth_providers.py       # none/header/bearer/oauth
│  │  └─ resilience.py           # timeout, retry(tenacity), circuit breaker
│  ├─ llm/
│  │  ├─ base.py                 # LLMClient Protocol (chat, chat_stream, tool calls)
│  │  └─ openai_compat.py        # Qwen(Ollama/vLLM) 구현, tool-call 파싱 보정
│  ├─ agent/
│  │  ├─ orchestrator.py         # run(query) -> AsyncIterator[AgentEvent]
│  │  ├─ router.py               # 서버 선택 (LLM + 키워드 폴백)
│  │  ├─ executor.py             # tool 실행, 병렬화, 결과 절단
│  │  ├─ prompts.py              # system/router/synth 프롬프트 (한국어)
│  │  └─ events.py               # AgentEvent 타입 정의
│  └─ output/
│     ├─ sse.py                  # AgentEvent → SSE
│     └─ aggregator.py           # AgentEvent → 최종 JSON
└─ tests/ (unit/, integration/, fixtures/)
```

## 6. 서버 레지스트리 (`config/servers.yaml`)
```yaml
servers:
  - id: law
    name: Korean Law MCP
    url: https://mcp.gomdori.app/law
    description: "대한민국 법령·조례·행정규칙·판례·해석례 검색과 본문 조회, 신구조문 대비, 벌칙 조회"
    keywords: [법, 법령, 조례, 판례, 시행령, 과태료]
    auth: { type: none }          # 선택: { type: header, headers: { law_oc: ${LAW_OC} } }
    timeout_s: 30
    enabled: true
    tool_allowlist: []            # 비우면 전체
    max_result_chars: 6000
  - id: kosis
    name: 국가통계포털(KOSIS)
    url: https://kosismcp2026.vercel.app/api/mcp
    description: "인구·경제·고용·물가 등 국가승인통계 검색, 통계표 조회, 지역별 지표"
    keywords: [통계, 인구, 실업률, 물가, GDP, 지역]
    auth: { type: none }
    timeout_s: 45
    enabled: true
  - id: bill
    name: 열린국회정보
    url: https://korean-bill-debate-mcp.vercel.app/mcp
    description: "국회 의안(법률안) 발의·심사 현황, 회의록·토론 내용 조회"
    keywords: [국회, 의안, 법률안, 발의, 회의록, 의원]
    auth: { type: bearer, token: ${BILL_MCP_TOKEN} }   # 개인 연결 토큰
    timeout_s: 30
    enabled: true
```
- `${ENV}` 치환을 지원하고, 비밀값은 `.env`에만 둔다.
- `POST /v1/admin/servers/reload`로 무중단 반영한다. 바뀐 서버만 다시 연결한다.

## 7. MCP Layer 상세
- **ConnectionManager**
  - 앱 lifespan에서 enabled 서버마다 `initialize`를 실행한다. 실패한 서버는 `degraded` 상태로 표시하고 백그라운드에서 재연결한다(지수 백오프).
  - Vercel 서버는 stateless일 수 있다. 세션이 만료(404/`mcp-session-id` 무효)되면 자동으로 재-initialize 한다.
  - 호출마다 `asyncio.wait_for(timeout_s)`를 걸고, 재시도는 멱등한 조회 도구에만 최대 2회로 제한한다.
- **ToolCatalog**
  - `tools/list` 결과를 캐시한다(TTL 10분). `notifications/tools/list_changed`를 받으면 무효화한다.
  - OpenAI tools 포맷으로 변환할 때 description은 400자까지 자르고, JSON Schema에서 `$schema`나 과도한 중첩을 정리한다.
  - law 서버의 `discover_tools`/`execute_tool`처럼 메타 도구가 있는 서버도 그대로 노출한다. 프롬프트에는 "필요하면 discover_tools로 먼저 찾아라"라는 서버별 instruction(initialize의 `instructions`)을 넣는다.
- **AuthProvider**
  - `none`, `header`(임의 헤더), `bearer`(고정 토큰)를 1차로 구현한다.
  - `oauth`는 2차로 구현한다: MCP SDK의 `OAuthClientProvider`와 토큰 저장소(파일 또는 Redis)를 쓰고, `offline_access`로 refresh 한다.
- **Resilience**: 서버별로 서킷브레이커를 둔다(연속 5회 실패 시 60초 open). open 상태인 서버는 라우터 후보에서 뺀다.

## 8. Agent(Orchestrator) 흐름
```
query ─► Router ─► [server_ids] ─► loop(step ≤ max_steps=6):
            Qwen(chat with tools of selected servers, stream)
              ├─ tool_calls → 병렬 실행(asyncio.gather) → 결과 절단 → messages에 추가
              └─ final text → Synthesizer(출처 포함) → done
```
- **Router**
  - Qwen에 서버 목록(id, description)을 주고 JSON으로 `{"servers":[...], "reason":...}`을 받는다(`response_format` 또는 JSON 파싱과 재시도).
  - 실패하면 keywords 매칭으로 폴백한다.
  - 요청의 `servers` 파라미터로 강제 지정할 수 있다.
- **Qwen tool-call 보정**: 모델이나 서빙 방식에 따라 tool call이 `<tool_call>{...}</tool_call>` 텍스트로 올 수 있다. 이 경우 파서로 보정하고, 잘못된 JSON이면 1회 재요청한다.
- **결과 처리**
  - MCP `CallToolResult.content`에서 text는 합치고, `structuredContent`가 있으면 그것을 우선 쓴다. `isError`이면 에러 메시지를 LLM에 그대로 전달해 스스로 수정하게 한다.
- **종료 조건**: 최종 답변이 나오거나, max_steps에 도달하거나, 전체 timeout(기본 120초)이 지나면 끝낸다. 중단되면 그때까지의 결과로 부분 답변을 만든다.
- **Raw 모드**: `mode: "tools_only"`로 요청하면 LLM 종합 없이 tool 결과만 반환한다. 외부 Agent가 직접 추론하고 싶을 때 쓴다.

## 9. API 명세

### 인증
- `Authorization: Bearer <HUB_API_KEY>`. 외부 Agent마다 키를 따로 발급한다(`.env`의 `HUB_API_KEYS`, client 이름 매핑).
- 키별 rate limit은 선택 사항이다(`slowapi`).

### `POST /v1/query`
```json
{
  "query": "2025년 청년 실업률과 관련 법령 개정 현황 알려줘",
  "stream": false,
  "servers": null,
  "mode": "answer",
  "max_steps": 6,
  "session_id": null,
  "options": { "include_tool_results": true, "language": "ko" }
}
```
- `servers`: null이면 자동 라우팅, 배열로 주면 강제 지정
- `mode`: `"answer"` 또는 `"tools_only"`
- `session_id`: 대화 이어가기(선택, 인메모리 히스토리)

**JSON 응답 (stream=false)**
```json
{
  "request_id": "req_...",
  "answer": "....",
  "routed_servers": ["kosis", "law"],
  "tool_calls": [
    { "server": "kosis", "tool": "kosis_search", "arguments": {...},
      "status": "ok", "latency_ms": 820, "result_preview": "..." }
  ],
  "sources": [{ "server": "law", "title": "청년고용촉진 특별법", "ref": "lawId=..." }],
  "errors": [{ "server": "bill", "message": "timeout" }],
  "usage": { "prompt_tokens": 0, "completion_tokens": 0, "steps": 3 },
  "elapsed_ms": 5400
}
```

**Streaming 응답 (stream=true, `text/event-stream`)**: 이벤트 종류
| event | data |
|---|---|
| `start` | `{request_id}` |
| `route` | `{servers, reason}` |
| `tool_call` | `{call_id, server, tool, arguments}` |
| `tool_result` | `{call_id, status, latency_ms, preview}` |
| `token` | `{text}`: 최종 답변 토큰 단위 |
| `error` | `{server?, message, fatal}` |
| `done` | 위 JSON 응답과 같은 최종 객체 |
- 15초마다 `: ping` keep-alive를 보낸다. 클라이언트 연결이 끊기면 실행 중인 작업을 취소한다(`request.is_disconnected()`).

### 보조 엔드포인트
- `GET /v1/servers`: 서버 목록, 상태(healthy/degraded/open), 도구 수
- `GET /v1/tools?server=law`: 네임스페이스가 붙은 도구 목록과 스키마
- `POST /v1/tools/call` `{server, tool, arguments}`: LLM 없이 직접 호출(JSON)
- `POST /v1/admin/servers/reload`, `GET /healthz`, `GET /readyz`

### 외부 Agent별 연동 가이드
- **Claude / Gemini / 모두의 AI**: `/v1/query`를 자신의 function(tool)으로 등록하고(OpenAPI 스펙은 FastAPI `/openapi.json`에서 자동 생성), 스트리밍을 지원하는 클라이언트는 `stream=true`로 부른다.
- 2차 확장(선택): 같은 코어 위에 **MCP 게이트웨이**(`/mcp`, 이 Hub 자체를 MCP 서버로 노출)를 추가하면 Claude·Gemini CLI가 바로 연결할 수 있다.

## 10. 설정 (`.env.example`)
```
LLM_BASE_URL=http://localhost:11434/v1
LLM_MODEL=qwen3:14b
LLM_API_KEY=ollama
LLM_TEMPERATURE=0.2
LLM_CONTEXT_TOKENS=32768
HUB_API_KEYS=claude:sk-xxx,gemini:sk-yyy,modu:sk-zzz
BILL_MCP_TOKEN=
LAW_OC=
AGENT_MAX_STEPS=6
AGENT_TIMEOUT_S=120
SERVERS_CONFIG=config/servers.yaml
```

## 11. 개발 단계 (작업 단위)
| Phase | 내용 | 완료 기준 |
|---|---|---|
| **P0 기반** | uv 프로젝트, settings, 로깅, FastAPI 골격, `/healthz` | 서버가 뜨고 health 응답 200 |
| **P1 MCP Layer** | registry(yaml, env 치환), connection(streamablehttp), catalog, auth(none/header/bearer), resilience | `/v1/servers`, `/v1/tools`, `/v1/tools/call`로 law·kosis 실제 호출 성공 |
| **P2 LLM Adapter** | OpenAI 호환 Qwen 클라이언트, stream·tool-call 파싱 보정 | 단위 테스트로 tool_call 파싱 검증, 로컬 Qwen과 실제 대화 성공 |
| **P3 Orchestrator** | router, executor(병렬, 절단), loop, synthesizer, AgentEvent | 이벤트 시퀀스가 단위 테스트를 통과(LLM과 MCP는 목) |
| **P4 Output** | aggregator(JSON), SSE 인코더, `/v1/query` 두 모드, disconnect 취소 | 같은 질의에 JSON과 SSE 결과가 일치 |
| **P5 보안·운영** | API Key 인증, rate limit, admin reload, 서킷브레이커 상태 노출 | 키가 없으면 401, reload 후 새 서버가 반영됨 |
| **P6 bill 서버** | 개인 연결 토큰으로 연결 → 이후 OAuth provider | bill 도구 목록 조회와 호출 성공 |
| **P7 확장(선택)** | MCP 게이트웨이(`/mcp`), session 히스토리, Redis 캐시, Docker | Claude Desktop에서 Hub에 MCP로 연결 |

## 12. 검증 방법
1. **단위**: `pytest`로 registry 파싱, catalog 변환, tool-call 파서, aggregator, SSE 인코딩을 검증한다(`respx`/fake LLM 사용).
2. **MCP 통합** (실서버, `pytest -m integration`):
   - `/v1/tools?server=law`에 `law__search_law`가 있어야 한다.
   - `/v1/tools/call {server:"law", tool:"search_law", arguments:{query:"근로기준법"}}`가 결과를 반환해야 한다.
   - `/v1/tools/call {server:"kosis", tool:"kosis_search", ...}`가 SSE 응답 서버에서도 정상이어야 한다.
3. **E2E** (로컬 Qwen 실행 상태):
   - `curl -H "Authorization: Bearer sk-xxx" -d '{"query":"근로기준법 제60조 연차휴가 내용","stream":false}' localhost:8000/v1/query`: routed_servers에 law가 있고, answer와 sources가 채워져야 한다.
   - 같은 질의를 `"stream":true`와 `curl -N`으로 보내면 `start → route → tool_call → tool_result → token… → done` 순서로 와야 한다.
   - 복합 질의("청년 실업률 추이와 관련 법률안 발의 현황")에서 kosis와 bill(또는 law)이 함께 라우팅되어야 한다.
4. **장애**: servers.yaml에 잘못된 URL 서버를 넣고 reload 했을 때 `errors`에 표시되고 나머지 서버로 답해야 한다.
5. **확장성**: 새 MCP 서버 항목을 yaml에 추가하고 reload 하면, 코드 수정 없이 `/v1/tools`에 나타나야 한다.

## 13. 리스크와 대응
- **로컬 Qwen의 tool-call 품질**: 14B 이상 Qwen3를 권장한다. 2단계 라우팅으로 노출 도구 수를 줄이고, 파서 보정과 재시도를 둔다. 품질이 부족하면 `tools_only` 모드로 외부 Agent가 추론하게 한다.
- **bill 서버 인증**: 처음에는 사용자가 발급받은 개인 연결 토큰으로 진행한다. 토큰 발급 절차는 서버 문서(https://korean-bill-debate-mcp.vercel.app)를 보고 확인해야 한다.
- **원격 MCP 서버 변경**: 도구 스키마가 바뀌는 것은 catalog TTL과 listChanged로 흡수한다. 통합 테스트를 주기적으로 실행한다.
