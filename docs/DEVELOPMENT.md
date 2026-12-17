# 개발 가이드

## 1. 환경 준비
- Python **3.11 이상**이 필요합니다. MCP SDK 요구사항이며, 이 PC의 시스템 Python 3.9로는 실행되지 않습니다.
- 패키지 관리는 [uv](https://docs.astral.sh/uv/)를 권장합니다.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # uv 설치 (최초 1회)
cd _mcp-hub-agent
uv python install 3.12
uv sync                                            # .venv 생성 + 의존성 설치
cp .env.example .env                               # 키·토큰 입력
```

LLM은 OpenRouter의 `upstage/solar-mini-4-5`(Solar mini 4.5)를 씁니다. 2026-12-17에 로컬 Ollama에서 OpenRouter `qwen/qwen4-35b-a3b`로 옮겼고(검증 기록 12차), 같은 날 법령 질문 비교에서 더 빠르고 정확해 Solar로 바꿨습니다(검증 기록 13차). `.env`에 다음 줄을 둡니다.
```bash
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=upstage/solar-mini-4-5
# LLM_MODEL=qwen/qwen4-35b-a3b    # 시험용(Qwen4). 위 줄을 주석 처리하고 이 줄의 # 를 지운다
LLM_API_KEY=<OpenRouter 키>      # https://openrouter.ai/keys
```
- 요금(100만 토큰당, 2026-12-17 모델 목록 기준): Solar mini 4.5 입력 $0.03·출력 $0.12, Qwen4 입력 $0.024·출력 $0.144. 질의 하나에 입력 3만~5만 토큰이라 어느 쪽이든 약 $0.001입니다. 키 사용량은 `GET https://openrouter.ai/api/v1/key`로 확인합니다(요금 없음).
- 무료(`:free`) Qwen·Solar 모델은 2026-12-17 기준 OpenRouter에 없습니다.
- Qwen4는 비교·시험용으로만 씁니다. Qwen4 답변의 중국어 섞임 후처리(9차)는 제거했으므로, Qwen4로 시험하면 답에 한자가 섞일 수 있습니다(시스템 프롬프트의 "한국어로만" 규칙은 남아 있습니다).
- LLM에 실제로 보낸 내용은 `LLM_REQUEST_LOG`로 확인합니다. `summary`는 서버 로그에 호출마다 `LLM 요청 #n …`(모델, 메시지·도구 수, 마지막 메시지 앞 200자)과 `LLM 응답 #n …`(시간, 토큰, 호출한 도구, 답 앞부분) 두 줄을 남깁니다. `full`은 그에 더해 `logs/llm_requests.jsonl`(git 제외)에 메시지 전체·파라미터·응답·토큰을 한 줄씩 씁니다. 파일 기록에도 로그와 같은 비밀값 가리기와 `LLM_API_KEY` 가리기를 적용합니다. 한 질문은 라우팅·도구 단계·마무리·중국어 교정까지 LLM을 여러 번 부릅니다.
  ```bash
  tail -f logs/llm_requests.jsonl | jq '{n, model, last: .messages[-1].content[:300], tools: .response.tool_calls, usage}'
  ```
- 로컬 Ollama로 되돌리려면 세 줄을 `http://localhost:11434/v1`, `qwen4:35b-a3b`, `ollama`로 바꿉니다(`.env.example` 주석). `qwen3.6:35b-a3b`도 설치되어 있습니다(검증 기록 8차).
```bash
ollama serve                 # Ollama 를 쓸 때만. 이미 떠 있으면 생략
ollama list                  # 모델 확인
```

## 2. 실행
```bash
uv run mcp-hub                                   # .env 의 HUB_HOST:HUB_PORT 로 실행
# 또는
uv run uvicorn mcp_hub.main:app --host 127.0.0.1 --port 8000
```
- Swagger UI는 http://127.0.0.1:8000/docs 에서 엽니다.
- 상태는 `curl -H "Authorization: Bearer <키>" localhost:8000/v1/servers`로 확인합니다.

## 3. 테스트
```bash
uv run pytest                    # 단위 테스트 (가짜 LLM/MCP, 네트워크 불필요)
uv run pytest -m integration     # 실서버: law·kosis·bill 원격 MCP + LLM(LLM_BASE_URL) E2E. OpenRouter 면 요금 발생(1회 약 $0.001)
```

## 4. MCP 서버 추가 방법 (코드 수정 없음)
1. `config/servers.yaml`에 항목을 추가합니다.
   ```yaml
   - id: newsvc                 # 소문자/숫자/_ (‘__’ 금지)
     name: 새 서비스
     url: https://example.com/mcp
     description: "이 서버가 다루는 데이터. 라우터가 이 설명을 보고 서버를 고릅니다"
     keywords: [키워드1, 키워드2]   # LLM 라우팅이 실패했을 때 쓰는 폴백
     auth: { type: bearer, token: "${NEWSVC_TOKEN}" }
     timeout_s: 30
     max_result_chars: 6000
     # 선택 항목
     agent_hint: "시스템 프롬프트에 넣을 검색 요령"
     result_hints: [{tool: some_tool, contains: "결과에 있으면", hint: "결과 뒤에 붙일 안내"}]
     heavy_tools: [slow_tool]          # heavy_tool_keywords 가 질문에 있을 때만 노출
     heavy_tool_keywords: [경과, 쟁점]
     result_drop_fields: [source_hash] # JSON 결과에서 지우고 압축할 필드
     tool_call_limits: {some_tool: 3}  # 한 요청에서의 최대 호출 횟수
   ```
2. 비밀값은 `.env`에 넣습니다(`NEWSVC_TOKEN=...`).
3. `POST /v1/admin/servers/reload`를 호출하면 바뀐 서버만 다시 만들어지고 도구 목록을 다시 받아 옵니다.
4. `GET /v1/tools?server=newsvc`로 반영됐는지 확인합니다.

새 인증 방식(예: OAuth)이 필요하면 `src/mcp_hub/connectors/auth_providers.py`의 `build_headers`와 `registry.AuthConfig.type`에 추가합니다.

## 5. 코드 구조
```
src/mcp_hub/
├─ main.py / __main__.py   FastAPI 앱 생성, lifespan(서버 로드·warm-up)
├─ settings.py             .env 설정
├─ schemas.py              API 요청/응답 모델 (외부 Agent 와의 계약)
├─ hub.py                  레지스트리·클라이언트·카탈로그·LLM·Orchestrator 묶음, reload
├─ api/                    routes_query(JSON/SSE), routes_tools, routes_admin, deps(인증)
├─ connectors/             registry(yaml) · client(MCP Streamable HTTP) · catalog(도구 캐시/네임스페이스)
│                          auth_providers · resilience(서킷브레이커)
├─ llm/                    base(인터페이스) · openai_compat(Qwen) · textproc(<think>/<tool_call> 보정)
├─ agent/                  orchestrator(루프) · router(서버 선택) · executor(병렬 실행) · prompts · events
└─ output/                 aggregator(JSON) · sse
```

처리 흐름은 다음과 같습니다.
```
QueryRequest → Orchestrator.run()
  ├─ Router: 질문 → 서버 선택 (Qwen JSON 응답 → 실패하면 키워드 → 그래도 없으면 전체)
  ├─ ToolCatalog.get_tools(선택 서버): 그 서버들의 도구만 Qwen 에 노출 ({server}__{tool})
  ├─ loop: Qwen stream → tool_calls 면 ToolExecutor 로 병렬 실행 → 결과를 messages 에 추가
  │        tool_calls 없으면 최종 답변
  └─ AgentEvent 스트림 → (stream=true) SSE 그대로 / (stream=false) aggregator 가 done 이벤트로 JSON 생성
```

## 6. 계획(PLAN.md) 대비 구현 메모
| 항목 | 구현 결정 |
|---|---|
| MCP 연결 | 서버별 세션을 계속 유지하지 않고, **작업마다 연결하고 initialize** 합니다. Vercel처럼 stateless인 서버의 세션 만료 문제와 anyio 태스크 수명 문제를 피하기 위해서입니다. 도구 목록은 TTL(기본 600초)로 캐시하므로 연결 비용은 도구 호출에만 듭니다 |
| 로깅 | structlog 대신 표준 `logging`을 씁니다(의존성 최소화) |
| Rate limit, Redis, OAuth, Docker | 아직 구현하지 않았습니다(P5 일부, P6, P7 일부) |

## 7. 자격증명 메모
보안 포인트 전체와 그 이유는 [SECURITY.md](SECURITY.md)에 있습니다.

- `.env` 값은 시작할 때 OS 환경변수로 올라가고, `servers.yaml`의 `${VAR}` 치환에 쓰입니다.
- law: `LAW_OC`를 URL 쿼리 `?oc=`로 보냅니다(`https://mcp.gomdori.app/law?oc=${LAW_OC}`). 다만 키가 없거나 잘못돼도 서버가 똑같이 응답하므로(서버 쪽 기본 키로 추정) 실제로 적용되는지는 결과로 확인할 수 없습니다. `/v1/servers`에는 쿼리를 `?***`로, 로그에는 `oc=***`로 가려서 보여줍니다.
- bill: `BILL_MCP_URL`(호환용 개인 링크)이 비어 있으면 `missing_credentials` 상태로 비활성됩니다. `/v1/servers`에는 URL의 긴 경로 조각과 쿼리를 `***`로 가려서 보여줍니다.

## 8. 진행 현황
| Phase | 상태 |
|---|---|
| P0 기반 | ✅ |
| P1 MCP Layer (registry, client, catalog, auth: none/header/bearer, 서킷브레이커) | ✅ law·kosis 실서버 확인 |
| P2 LLM Adapter (OpenAI 호환, 스트리밍, tool-call 보정) | ✅ 로컬 qwen3.6:35b-a3b·qwen4 확인, OpenRouter `qwen/qwen4-35b-a3b`로 전환, 이어 `upstage/solar-mini-4-5`를 기본으로(설정만 변경, 13차) |
| P3 Orchestrator | ✅ |
| P4 Output (JSON/SSE, 연결 끊김 시 취소) | ✅ |
| P5 보안·운영 (API Key, reload, 상태) | ✅ / ⬜ rate limit |
| P6 bill 서버 | ✅ 호환용 개인 링크(`BILL_MCP_URL`)로 연결, 도구 13개. Bearer 방식은 401로 거부됨. OAuth는 추후 |
| P7 확장 | ✅ MCP 게이트웨이(`/mcp`) / ⬜ Redis, Docker |

### 검증 기록 14차 (2026-12-17, 오케스트레이터 가드레일 추가)
- 팀 스펙(Solar mini 4.5 기준 에이전트 제어) 중 이미 있던 것: 반복 한도(`AGENT_MAX_STEPS`), 한도 도달 시 도구 없이 마무리(`FORCE_FINAL`), 같은 인자 중복 호출 차단. 그대로 둡니다.
- 새로 넣은 것:
  - **전체 도구 호출 한도** `AGENT_MAX_TOOL_CALLS=10`: 도구별 한도만 있어 한 단계에 여러 도구를 한꺼번에 부르면 막을 수 없었습니다. 스펙 기본값 8 대신 10으로 둡니다. 13차에서 Solar의 가장 자세한 답(음주운전 질문)이 도구 9회 실행에서 나왔기 때문입니다.
  - **도구별 연속 연결 실패 차단** `AGENT_MAX_CONSECUTIVE_TOOL_ERRORS=2`: 12차 뒤 "2023년 합계출산율" 질의에서 KOSIS 도구가 시간 초과(20초)를 3번 내 약 60초를 잃었습니다. 이제 2번째 실패 뒤로는 그 요청에서 부르지 않습니다.
- 넣지 않은 것: 스펙의 `MAX_ITERATIONS=5`(지금 6을 유지, 13차 근거 위와 같음), 단계별 `reasoning_effort` 분기(생각 모드를 쓰지 않고, 켜면 시간·요금이 늘며 Solar 지원이 확인되지 않음).
- API 응답 형식은 그대로입니다. `tool_calls[].error`에 `total call limit`, `tool blocked` 값이 추가됐습니다(`docs/API.md`).
- 단위 테스트 66개 통과(가드레일 4개 추가). 실제 KOSIS 무응답 상황 재현은 하지 않았습니다.
- `docs/QUESTIONS.md` 전체(22개 + 이어 묻기 1쌍) 1회 실행(Solar, 합계 12분 18초, 약 $0.047):
  - 모두 답이 나왔습니다. `tool blocked`는 "저출산 현황 + 법령 + 법안" 질의에서 `kosis_get_data` 2회 연속 시간 초과 뒤 2번 작동했고, `total call limit`은 중대재해법 쟁점 질의에서 `get_speech` 반복 호출을 3번 막았습니다.
  - 문제: 호출 상한이 10으로 고정이라 서버 3개 질의에서 KOSIS·law가 10회를 다 써 bill을 못 부른 답이 2개("관련 법률안은 호출 한도 도달로 조회하지 못함")였습니다. 단계 한도처럼 서버 1개 추가마다 +5회(`AGENT_TOOL_CALLS_PER_EXTRA_SERVER`)로 바꿨습니다. 단위 테스트 67개 통과. 바꾼 뒤 3개 서버 질의는 다시 측정하지 않았습니다.
  - 그 밖: KOSIS 질의 5개 모두 도구가 20초씩 응답하지 않는 일이 1~2번 있었습니다. "중대재해처벌법 개정안 토론 쟁점"은 bill `explore_issue`가 다른 법안(청년고용) 회의록을 가져와 실패했습니다(답에서 밝힘).

### 검증 기록 13차 (2026-12-17, 기본 LLM을 Solar mini 4.5로 전환)
- `docs/QUESTIONS.md` 법령 질문 5개를 같은 Hub 코드에서 모델만 바꿔 3회씩 돌렸습니다(질문마다 두 모델을 번갈아 실행). 비교용으로 외부 Agent(Claude)가 `/v1/tools/call`로 law 도구를 직접 불러 1회 답했습니다.
- 품질은 law 도구로 확인한 조문·판례 원문과 대조해 0~3점으로 매겼습니다(Claude 채점, 사람 검토 전).

| | Qwen4 35B-A3B | Solar mini 4.5 | 외부 Agent 직접(1회) |
|---|---|---|---|
| 응답 시간 중앙값 | 10.6초 | 6.2초 | 18.3초(생각 시간 포함, 도구 실행은 1~3초) |
| 품질 평균(0~3) | 2.07 | 2.73 | 2.8 |
| 도구 없이 답함 | 2/15 | 0/15 | 0/5 |
| 단계 한도 도달 | 2/15 | 6/15 | — |
| 비용(15회 합계) | 약 $0.017 | 약 $0.020 | — |

- Qwen4는 연차휴가 질문에서 3회 중 2회 도구를 부르지 않고 기억으로 답해 조문에 없는 내용("20일 한도", "100분의 5 가산")을 넣었습니다. 판례 질문은 3회 중 2회가 사건번호만 나열했습니다.
- Solar는 음주운전·개인정보 보호법 질문에서 단계 한도에 자주 걸렸지만, 마무리 답변 단계 덕분에 답은 대부분 완성됐습니다. 개인정보 보호법 신구 대비는 실행마다 고른 개정이 달랐습니다.
- 결론: 기본 모델을 `upstage/solar-mini-4-5`로 바꿨습니다(`.env`, `.env.example`). Qwen4는 시험용 주석 줄로 남겨 `LLM_MODEL` 한 줄로 바꿀 수 있습니다.
- 중국어 섞임 후처리 제거: `agent/script_fix.py`와 `ANSWER_SCRIPT_FIX` 설정을 지웠습니다(9차에서 Qwen4 때문에 넣은 기능). 이 단계는 답에 한자가 섞였을 때만 LLM을 불렀고, 13차 답변 30개(Qwen4·Solar)에는 해당하는 답이 없었습니다. SSE `answer_reset`은 도구 호출 앞 텍스트를 지우는 용도로 그대로 있습니다. 단위 테스트 62개 통과(교정 테스트 9개 삭제, 후처리 없음을 확인하는 테스트 1개 추가).
- 남은 일: Solar의 단계 한도 도달(6/15)을 줄일 안내(`result_hints`, `tool_call_limits`) 검토. KOSIS·bill 질문은 아직 Solar로 측정하지 않았습니다.

### 검증 기록 12차 (2026-12-17, LLM을 OpenRouter로 전환)
- 설정만 바꿨습니다(`LLM_BASE_URL`, `LLM_MODEL=qwen/qwen4-35b-a3b`, `LLM_API_KEY`). LLM 클라이언트가 이미 OpenAI 호환이라 코드 수정은 없습니다.
- 키 확인: `GET /api/v1/key` 200, 무료 등급 계정(충전 크레딧 0). 크레딧 0에서도 유료 모델 호출이 거부되지 않고 사용액이 쌓였습니다(`GET /api/v1/credits`의 `total_usage`). 이 상태가 언제까지 허용되는지 알 수 없으므로 실제 운영 전에 크레딧을 충전합니다. 키에 걸린 $5는 지출 상한이지 잔액이 아닙니다.
- `LLM_REASONING_EFFORT=none`을 그대로 보내도 OpenRouter가 거부하지 않았습니다.
- Hub LLM 클라이언트 직접 호출: 일반 답변 1.4초, 도구 호출(`get_time(tz="Asia/Seoul")`) 0.8초로 정상입니다.
- 통합 테스트 4개 통과(law, kosis, bill, LLM E2E). E2E 테스트의 LLM 확인(`_llm_up`)이 인증 헤더 없이 3초 제한으로 `/models`를 불러, 모델 수백 개를 돌려주는 OpenRouter에서 시간 초과로 건너뛰어지던 것을 고쳤습니다(인증 헤더 추가, 20초). 테스트 이름도 `test_agent_end_to_end_with_llm`으로 바꿨습니다.
- Hub 실제 질의(OpenRouter):

| 질의 | 라우팅 | 도구 호출 | 소요 | 토큰(입력/출력) |
|---|---|---|---|---|
| 근로기준법 제60조 연차 유급휴가 | law | search_law, get_law_text ×2 | 11.8초 | 32,672 / 1,018 |
| 2023년 대한민국 합계출산율 | kosis | local_search, validate, get_data ×2 | 15.4초 | 51,705 / 903 |

- 두 질의 모두 `finish_reason: stop`이고 답변 내용이 정상이었습니다. 로컬 qwen4 측정(8차, 질의당 수십 초~수 분)보다 빠르지만 같은 질의 조건으로 비교한 것은 아닙니다.
- 남은 확인: SSE 스트리밍 경로, 6개 질문 × 3회 재측정, 중국어 섞임(9차) 재발 여부.

### 검증 기록 2차 (2026-12-08, 생각 모드 끔: `LLM_REASONING_EFFORT=none`)
- 단위 테스트 34개 통과, 통합 테스트 4개 통과(law, kosis, bill, Qwen E2E)
- SSE 실제 질의:

| 질의 | 라우팅 | 도구 호출 | 소요 | 결과 |
|---|---|---|---|---|
| 제22대 전세사기 피해자 지원 법률안 현황 | bill | search_bills ×2 (정식 법률명 포함) | 26초 | 계류 법안 번호까지 정확히 답함 (1차 때는 123초 걸려 "법안 없음"으로 오답) |
| 최근 5년 합계출산율 추이 | kosis | 3회 | 16초 (1차 99초) | 정상 |
| 근로기준법 제60조 요약 | law | 2회 | 9초 (1차 15초) | 정상 |
| 청년 실업률 + 청년고용 법률안 | kosis + bill | 6회 | 229초 | bill `explore_issue`가 90초를 두 번 넘김 → 시간 제한이 작동해 모은 결과로 마무리(`finish_reason: timeout`) |

### 2차에서 고친 것
- **로그 토큰 노출**: httpx가 INFO 로그에 개인 링크 URL을 통째로 남겼습니다. 이 로그를 WARNING으로 올리고, URL 경로 안의 긴 토큰을 `***`로 바꾸는 `RedactSecrets` 필터를 넣었습니다.
- **Agent 시간 제한 누락**: 180초 제한을 단계와 단계 사이에서만 검사하고 있어서, Qwen 생성이 끝나지 않으면 요청이 무한정 걸렸습니다(Ollama까지 멈춤). 이제 스트리밍 중에도 검사하고, 제한을 넘기면 그때까지 모은 결과로 마무리합니다. 마무리 답변에는 90초를 따로 줍니다.
- **Qwen 생각 모드**: qwen3.6은 "1+1"에도 생각 토큰을 수백 개 씁니다. `reasoning_effort: none`이 기본값이 되었고 `LLM_MAX_TOKENS`(4096) 상한을 넣었습니다.
- **검색 품질**:
  - 결과가 0건이면 다른 표현으로 다시 찾고, 도구가 "완전성 주장이 아님"이라고 밝히면 없다고 단정하지 않도록 프롬프트 규칙을 넣었습니다.
  - 시간 초과된 호출을 같은 인자로 반복하지 않도록 했습니다.
  - 서버별 검색 요령을 적는 `agent_hint` 항목을 새로 만들었습니다(bill에는 정식 법률명으로 검색하라는 요령과 explore_issue 사용 범위를 적음).
- `.env` 값이 `servers.yaml`의 `${VAR}`에 전달되지 않던 버그를 고쳤습니다.

### 검증 기록 3차 (2026-12-08, 세션 사실 확인·중복 호출·정식 명칭)
문제와 조치:

| 문제 | 조치 | 재검증 결과 |
|---|---|---|
| 세션으로 이어 물은 질문("그 법의 소관 부처는?")에 도구 없이 답함. "도로정책과"는 지어낸 값이었음 | 프롬프트 규칙 9: 이전 대화에 근거가 없던 새 사실은 다시 도구로 확인 | `get_law_info`로 확인해 "국토교통부 생활교통복지과"로 정확히 답함 (9초) |
| 같은 도구를 같은 인자로 반복 호출 | 규칙 10, 그리고 **코드에서 중복 차단**: Orchestrator가 같은 (도구, 인자)를 다시 실행하지 않고 "이미 호출함" 안내를 돌려줌(`error: "duplicate call"`, 출처에서도 제외) | 중복 호출이 0ms로 차단됨 |
| 법안 검색에 정식 법률명을 쓰지 않음 | 규칙 11과 라우터 안내: 법률명이 약칭이면 law도 골라 `search_law`로 정식 명칭부터 확인. bill `agent_hint` 보강 | law로 "청년고용촉진 특별법"을 확인한 뒤 검색 |
| 정식 명칭으로 찾아도 0건 | 원인은 Qwen이 **띄어쓰기를 지운 것**("청년고용촉진특별법" 0건, "청년고용촉진 특별법" 10건). bill `agent_hint`에 띄어쓰기 유지 규칙 추가 | 제22대 개정안 10건, 소관 위원회, 소위 대안 의결까지 답함 |

남은 문제: 서버 3개를 쓰는 복합 질의("청년 실업률 + 청년고용 법률안")는 6단계 한도에 걸리기 쉽습니다. 이번 실행에서는 KOSIS 조회 1회가 45초를 넘겨 통계 수치가 빠졌고, `explore_issue`(75초)도 힌트를 무시하고 호출됐습니다. 실행할 때마다 결과가 달라집니다.

### 검증 기록 10차 (2026-12-09, 국회 질문 반복 검색)
증상: "이번 국회에서 발의된 저출산 관련 법률안" 질문에서 qwen4가 검색어만 바꿔("저출산", "저출산 대응", "저출산 정책" …) `search_bills`를 7번 부르고 단계 한도에 걸림(9차 측정 3/3).

원인: `search_bills` 결과 20건이 들여쓰기 JSON으로 15,569자인데 bill `max_result_chars`가 8,000자라, 법안 11건만 남고 맨 끝의 `selection` 안내("완전성 주장이 아님")가 잘려 나갔습니다. 대신 Hub가 붙이는 "결과가 길어 생략됨. **더 좁은 조건으로 다시 조회하세요**"가 남아 모델이 다시 검색했습니다. 법안 한 건(약 780자) 중 약 210자는 답에 쓰지 않는 `official_url`·`source_hash`·`retrieved_at`였습니다.

조치:
- `result_drop_fields` (servers.yaml, executor): JSON 결과에서 지정 필드를 지우고 공백을 압축합니다. bill은 `official_url`, `source_hash`, `retrieved_at` → 15,569자 → 7,270자, 20건과 `selection`이 모두 남습니다. `documents`(법안 본문)·`id`는 다른 도구가 쓸 수 있어 남겼습니다.
- 잘림 안내 문구를 "앞부분으로 답할 수 있으면 그대로 답하세요"로 바꿨습니다(모든 서버).
- `tool_call_limits` (servers.yaml, Orchestrator): 한 요청에서 도구별 최대 실행 횟수. bill `search_bills` 3, `get_bill_status` 3. 넘으면 실행하지 않고 "지금까지의 결과로 답하라"는 안내를 돌려줍니다(`error: "call limit"`).
- bill `result_hints`: `comprehensive_answer_allowed: false`는 전체가 아닐 수 있다는 뜻일 뿐이니 반복 검색하지 말고 그 점을 밝히라는 안내 추가.

측정(qwen4, 6개 질문 × 3회):

| | 9차 | 10차 |
|---|---|---|
| 국회 질문 | 45~93초, 3/3 단계 한도, `search_bills` 실행 7번 | 38~48초, 0/3 단계 한도, 실행 3번 + 한도로 막힘 2번 |
| 법령+국회 질문 | 3/3 단계 한도 | 1/3 단계 한도 |
| 6개 합계 평균 | 382초, 단계 한도 9/18 | 319초, 단계 한도 6/18 |

- 국회 답변 3개 모두 "검색 결과는 전체가 아닐 수 있음"을 밝혔습니다.
- 모델은 여전히 검색어를 바꿔 다시 찾으려 합니다(매번 5번 시도). 안내 문구가 아니라 호출 한도가 막았습니다.
- 다른 문제: 국회 답변 1개가 제22대 국회를 "제21대"라고 잘못 적었습니다(검색 인자는 `assembly_term: 22`).
- 같은 브랜치에서 코드 리뷰(9차 PR 포함): 교정 결과를 `str.replace`로 바꾸면 괄호 병기 `(章)`까지 바뀌던 문제를 낱말 단위 교체로 고쳤습니다. 단위 테스트 63개 통과.

### 검증 기록 9차 (2026-12-09, 한국어 답변의 중국어 섞임 대응)
> 13차(2026-12-17)에서 기본 모델을 Solar로 바꾸며 아래 후처리(`script_fix.py`, `ANSWER_SCRIPT_FIX`)는 제거했습니다. 시스템 프롬프트 규칙은 남아 있습니다.

qwen4는 한국어 답변 중간에 중국어 낱말을 섞습니다(8차 측정 18개 중 3개).

| 시도 | 결과 |
|---|---|
| 시스템 프롬프트 규칙("한국어로만, 중국어 섞지 말 것", 예시 없이) | 18개 중 2개로 거의 그대로("📌立法目的(제1조)"). 규칙은 유지 |
| 후처리 1안: 섞인 줄 전체를 LLM에 보내 고친 줄을 받음 | 기존 5건은 고쳐졌으나 "법률**으로**" 조사 오류. 조사 규칙을 프롬프트에 넣자 원문을 그대로 돌려주는 경우가 늘고("相对稳定" 5/5 실패) 뜻이 틀린 교정이 나옴("体的" → "체류형") |
| 후처리 최종안 (`agent/script_fix.py`) | 실제 qwen4로 4건 × 5회: 한자 남음 0/20, 조사 오류 0/20, 교정당 0.2~0.5초 |

최종안:
- 중국어가 붙은 **낱말만**(앞뒤 한글 포함, 예: "수준으로相对稳定한") 보내 바꿀 말만 받습니다. 괄호 병기 한자("장(章)")는 건드리지 않습니다.
- 바꾼 말에 한자가 남으면 그 사실을 알려 주고 한 번 더 묻습니다. 그래도 남으면 원래 낱말을 둡니다("중소기업体的" → "중소기업体内的" 같은 응답이 실제로 나옴).
- 조사는 프롬프트로 막히지 않아 코드로 고칩니다: 받침이 없거나 ㄹ 받침인 글자 뒤 '으로' → '로'. 반대 방향은 "경로" 같은 낱말을 망칠 수 있어 하지 않습니다.
- 섞인 낱말이 있을 때만 LLM을 부릅니다. 끄려면 `ANSWER_SCRIPT_FIX=false`.
- SSE에서는 이미 내보낸 답을 `answer_reset`으로 지우고 `token` 하나로 고친 답 전체를 보냅니다(새 이벤트 없음, `docs/API.md`에 설명).

Hub 전체 측정(6개 질문 × 3회, 후처리 1안으로 측정): 교정 2회 실행, 최종 답변에 중국어 남음 0/18, 합계 평균 382초(8차 337초. 교정 자체는 1초 안팎이라 차이는 대부분 실행마다의 편차). 최종안은 위 실제 모델 확인과 단위 테스트로 검증했고 Hub 전체 재측정은 하지 않았습니다.

남은 문제: 뜻이 애매한 섞임은 교정도 어색합니다("중소기업体的" → "중소기업 형태의", 5회 중 2회는 "형태(형태)의"처럼 중복).

### 검증 기록 8차 (2026-12-09, 모델 전환 qwen3.6 → qwen4, 속도 조정)
같은 질문 6개(법령, 통계, 국회, 법령+통계, 법령+국회, 3개 서버 각 1개, `docs/QUESTIONS.md`에서 고름)를 `/v1/query`로 보냈습니다. RAM이 48GB라 두 모델을 동시에 올릴 수 없어 차례로 측정했습니다.

모델 자체(Ollama 직접 호출):

| | qwen3.6:35b-a3b | qwen4:35b-a3b |
|---|---|---|
| 생성 속도 | 약 89 tok/s | 약 51 tok/s |
| 메모리 | 21.8 GiB | 22.9 GiB (Ollama 보고 파라미터 수 56.8B) |

Hub 질문 6개 합계:

| 측정 | 합계 | 단계 한도(`max_steps`) 도달 |
|---|---|---|
| qwen3.6, 조정 전 | 408초 | 0/6 |
| qwen4, 조정 전 | 657초 | 3/6 |
| qwen4, KOSIS 시간 제한 + bill 안내 | 424초 | 4/6 |
| qwen4, + 중복 차단 확장 + law 안내 (3회) | 358 / 327 / 438초 (평균 374) | 6/18 |

- 답변 품질은 qwen4가 낫습니다. 근거 조문을 넓게 인용하고(주 52시간 → 제50조·제53조·특례·벌칙), 질문에 맞는 통계를 고르며(육아휴직자 수), 확인하지 못한 내용은 밝힙니다. 그래서 기본값을 qwen4로 바꿨습니다(`settings.py`, `.env.example`).
- 조정 전 qwen3.6 수치는 KOSIS 90초 멈춤 3번을 포함합니다. 같은 조정을 하면 qwen3.6이 여전히 약 2배 빠를 것으로 봅니다(재측정은 안 함).

조정 내용:

| 문제 | 원인 | 조치 |
|---|---|---|
| KOSIS 호출이 90초씩 멈춤 (두 모델 모두, 통계 질문마다) | `kosis_validate` 등이 가끔 응답 없음. 정상 호출은 최대 3.0초 | kosis `timeout_s` 90 → 20 |
| `get_bill_status` 18번 호출 | 검색 결과의 법안마다 상세 조회 | bill `agent_hint`·`result_hints`: 상세 조회는 3건 이내 → 3건 이하로 지켜짐 |
| 같은 검색어로 limit만 20, 50, 100, 200으로 바꿔 재검색 | 인자가 달라 기존 중복 차단을 빠져나감 | Orchestrator가 결과 개수 인자(`limit`, `max_results`, `page_size`, `per_page`, `top_k`, `num_results`, `display`)만 다른 호출도 중복으로 처리. `offset`·`page`는 제외 |
| `get_law_text`를 조문마다 호출(최대 17번) | 목차를 보고 조문을 하나씩 조회 | law `agent_hint`: 핵심 조문 3~5개만, efYd만 바꾼 재조회 금지 → 대체로 3~6번, 가끔 넘침 |

남은 문제:
- **qwen4 답변에 중국어가 섞임**: 18개 중 3개(예: "중소기업体的", "相对稳定한"). 9차에서 대응했습니다.
- 국회 질문은 이제 검색어를 바꿔 가며("저출산 대응", "저출산 정책" …) 7번 검색해 단계 한도에 걸립니다.
- 통계 질문 1번이 194초 걸렸고, 도구 시간은 43초였습니다(원인 미확인).
- KOSIS 20초 시간 초과가 18회 중 6번 있었으나 모두 다른 표·조건으로 다시 조회해 데이터를 받았습니다.
- 단위 테스트 48개, 통합 테스트 4개(qwen4) 통과.

### 검증 기록 7차 (2026-12-08, 인증 끄기 스위치)
- `HUB_AUTH_ENABLED` 설정을 추가했습니다(기본 `true`). `false`이면 `HUB_API_KEYS`를 남겨 둔 채 인증만 끕니다. 시작할 때 경고 로그를 남깁니다.
- 현재 로컬 `.env`는 `HUB_AUTH_ENABLED=false`입니다. 토큰 없이 `/mcp`의 `ask_public_data`와 REST `/v1/servers`가 동작하는 것을 내부망 주소로 확인했습니다.
- 고친 것: 단위 테스트가 실제 `.env` 값(OS 환경변수로 올라간 값)의 영향을 받아 6개가 실패했습니다. 이제 `create_app`은 settings를 넘기지 않았을 때만 `.env`를 읽고, `__main__`은 직접 읽습니다. 또 `tests/conftest.py`가 단위 테스트에서 설정용 환경변수를 지웁니다. 셸에 다른 값을 넣고 돌려도 47개 모두 통과합니다.

### 검증 기록 6차 (2026-12-08, 내부망 공개)
- `.env` 변경:
  - `HUB_HOST=0.0.0.0`
  - `GATEWAY_EXPOSE_TOOLS=false`: 원본 도구 중계를 끄고 `ask_public_data`만 노출
  - `HUB_API_KEYS`의 견본 키를 무작위 키로 교체
- 내부망 주소(`http://<Hub PC IP>:8000/mcp`)로 접속해 확인했습니다. 다른 PC와 같은 경로입니다.
  - MCP SDK의 Host 헤더 검사에 막히지 않음
  - 도구 목록은 `ask_public_data` 하나만 보이고, 원본 도구 호출은 거부됨
  - `ask_public_data`가 9.7초에 정상 답변
  - 예전 견본 키는 401로 거부됨
- 실제 다른 PC에서의 등록은 직접 확인하지 못했습니다. 등록 방법은 `docs/API.md` 4절에 있습니다.

### 검증 기록 5차 (2026-12-08, P7 MCP 게이트웨이)
- 구현: `src/mcp_hub/gateway.py`. MCP SDK 저수준 `Server`와 `StreamableHTTPSessionManager`(stateless)를 FastAPI의 `/mcp` 경로에 연결했습니다. Hub API Key로 인증합니다.
- 단위 테스트 8개(`tests/unit/test_gateway.py`): 실제 MCP 클라이언트로 ASGI 앱에 접속해 도구 목록, 중계, `ask_public_data`, 노출 설정, 401, 진행 알림을 확인했습니다. 전체 단위 테스트는 46개 통과입니다.
- 실서버(HTTP, 원격 MCP와 Qwen 연결 상태):
  - initialize: `mcp-hub-agent 0.1.0`, protocol 2025-11-25
  - 도구 34개(ask 1, law 10, kosis 10, bill 13)
  - 중계: `law__search_law` 0.3초, `bill__search_bills` 0.7초
  - `ask_public_data`(근로기준법 제60조): 3~10초에 근거와 함께 답변
  - 키가 없으면 401
- 고친 것: 진행 알림에 `related_request_id`를 지정하지 않으면 stateless 모드에서 알림이 버려졌습니다. 이제 해당 요청의 응답 스트림으로 보냅니다.

### 검증 기록 4차 (2026-12-08, 복합 질의 개선)
적용한 것:

| 기능 | 설정 위치 | 동작 |
|---|---|---|
| 전체 도구 호출 한도 | `.env` `AGENT_MAX_TOOL_CALLS=10`, `AGENT_TOOL_CALLS_PER_EXTRA_SERVER=5` | 한 요청에서 실제로 실행하는 도구 호출 수 상한. 라우팅된 서버가 n개면 `10 + 5×(n-1)`(서버 3개면 20). 한 단계에 여러 도구를 한꺼번에 불러도 넘으면 실행하지 않고(`error: "total call limit"`), 다음 단계에서 도구 없이 마무리(`finish_reason: max_steps`). 중복·한도로 건너뛴 호출은 세지 않음 |
| 도구별 연속 연결 실패 차단 | `.env` `AGENT_MAX_CONSECUTIVE_TOOL_ERRORS=2` | 같은 도구가 한 요청에서 연속 2번 연결 실패(시간 초과·연결 오류·5xx·서버 사용 불가)하면 그 요청에서 막고 "이 도구 없이 답하라"는 안내를 돌려줌(`error: "tool blocked"`). 성공하면 0으로 돌아감. 인자 오류나 도구가 돌려준 오류 결과는 세지 않음. 서버 단위 서킷 브레이커(5회, 요청 간 유지)와 별개 |
| 서버 수에 따른 단계·시간 확장 | `.env` `AGENT_STEPS_PER_EXTRA_SERVER=1`, `AGENT_TIMEOUT_PER_EXTRA_SERVER_S=60` | 라우팅된 서버가 n개면 단계 한도는 `AGENT_MAX_STEPS + (n-1)`, 시간 한도는 `AGENT_TIMEOUT_S + 60×(n-1)`. 서버 3개면 8단계·300초. `route` 이벤트에 `max_steps` 표시 |
| 무거운 도구 조건부 노출 | `servers.yaml` `heavy_tools`, `heavy_tool_keywords` | 질의에 키워드(경과, 논의, 토론, 심사 …)가 없으면 해당 도구를 LLM에 보여주지 않음. bill: `explore_issue`, `start_research` |
| 결과 옆 안내 | `servers.yaml` `result_hints` (tool, contains, hint) | 도구 결과에 특정 문자열이 있으면 결과 뒤에 `[Hub 안내]`를 덧붙임. bill: `search_bills`가 0건이면 정식 명칭과 띄어쓰기를 지키라고 안내. 시스템 프롬프트의 힌트는 작은 모델이 잊어버려서 결과 옆에 다시 붙임 |
| KOSIS 시간 제한 | `servers.yaml` | 45초 → 90초 |

복합 질의("청년 실업률 + 청년고용 법률안") 결과:

| 실행 | 단계 | 소요 | 통계 수치 | 법안 | 비고 |
|---|---|---|---|---|---|
| 3차 (개선 전) | 6/6 | 165초 | 빠짐 | 10건 | explore_issue 75초 |
| 4차 #1 | 8/8 | 51초 | 있음 | 개정안과 발의 의원 | 정식 명칭 "청년고용촉진 특별법"(띄어쓰기 유지)으로 검색 |
| 4차 #2 | 5 | 115초 | 빠짐 | 개정안 | KOSIS `kosis_validate`가 90초를 넘김(원격 서버 지연). 중복 호출 1회 차단 |

- 무거운 도구는 4차 두 번 모두 호출되지 않았습니다.
- 법안 검색은 두 번 모두 띄어쓰기를 지킨 정식 명칭으로 했습니다.
- 통계 부분은 KOSIS 원격 서버의 응답 지연에 따라 결과가 달라집니다.

### 관찰된 점과 개선 후보
- KOSIS 원격 서버가 가끔 90초 넘게 응답하지 않습니다. 서킷브레이커는 연속 5회 실패해야 열리므로, 이런 단발성 지연에는 Agent가 다른 표나 그때까지의 결과로 대응합니다.
- bill의 `explore_issue`와 `start_research`는 1분 넘게 걸리기도 합니다. 넓은 주제에는 search_bills를 쓰도록 힌트를 넣었습니다. `start_research`는 비동기 조사 작업이므로, 나중에 진행 상태를 확인하며 기다리는 흐름을 지원할 수 있습니다.
- 외부 Agent 쪽 HTTP 타임아웃은 300초 이상으로 잡거나 `stream: true`를 쓰는 것이 좋습니다.
- 생각 모드를 켜면(`LLM_REASONING_EFFORT=low` 이상) 복잡한 질의의 품질이 오를 수 있지만 훨씬 느려집니다.

### 검증 기록 1차 (생각 모드 켬, 참고용)
- 합계출산율 JSON: 99초 / 6단계, 근로기준법 SSE: 15초, 이벤트 순서와 token·`done.answer` 일치 확인, 인증·reload·직접 호출 정상.
