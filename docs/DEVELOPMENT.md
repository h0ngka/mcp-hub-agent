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

로컬 Qwen은 Ollama로 실행합니다. 기본 모델은 `qwen4:35b-a3b`입니다(2026-12-09 qwen3.6에서 전환, 검증 기록 8차). `qwen3.6:35b-a3b`도 설치되어 있어 `LLM_MODEL`로 되돌릴 수 있습니다.
```bash
ollama serve                 # 이미 떠 있으면 생략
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

### Playwright MCP (library 서버, 도서관 예약)
`library` 서버는 로컬 Playwright MCP를 브라우저로 조작합니다. Hub는 이 프로세스를 띄우지 않으므로 Ollama처럼 따로 띄웁니다.
```bash
scripts/run_playwright_mcp.sh        # http://127.0.0.1:8931/mcp (PLAYWRIGHT_MCP_URL), Node.js·npx 필요
```
- 버전은 `@playwright/mcp@0.0.86`으로 고정합니다(2026-12-09 확인). 올릴 때는 `--help`와 `tools/list`로 옵션과 도구 이름을 다시 확인하고 `servers.yaml`의 `tool_allowlist`를 맞춥니다.
- 옵션: `--headless --isolated`(MCP 세션마다 메모리 프로필), `--allowed-origins https://gmlib.gm.go.kr`(외부 글꼴·통계 스크립트만 막히고 사이트는 정상 동작, 보안 경계는 아님), `--no-webmcp`, `--image-responses omit`, `--output-dir`(동작마다 남는 스냅샷 `.yml`·콘솔 로그를 저장소 밖 `$TMPDIR/playwright-mcp-output`에 둠). 디버깅 때만 `--headless`를 빼고 띄웁니다.
- 0.0.86에는 `--secrets <dotenv 파일>` 옵션이 있지만 Hub의 `{{GMLIB_ID}}`/`{{GMLIB_PW}}` 자리표시자 주입·결과 가리기(Task 3)와 겹치므로 쓰지 않습니다.
- 확인: `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8931/mcp`가 400을 돌려주면 떠 있는 것입니다(연결 거부가 아님).
- `library`는 `requires_api_key: true`라서 `HUB_AUTH_ENABLED=false`이거나 `HUB_API_KEYS`가 비어 있으면 `missing_credentials`로 비활성됩니다.
- 0.0.86에서는 `browser_navigate`·`browser_click` 결과에 스냅샷이 들어 있지 않고 파일 링크만 옵니다. ref는 `browser_snapshot`을 부른 뒤에만 쓸 수 있습니다("Ref e29 not found in the current page snapshot"). `agent_hint`에 이 순서를 적었습니다.

## 3. 테스트
```bash
uv run pytest                    # 단위 테스트 (가짜 LLM/MCP, 네트워크 불필요)
uv run pytest -m integration     # 실서버: law·kosis 원격 MCP + 로컬 Qwen E2E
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
- library: `GMLIB_ID`, `GMLIB_PW`는 `servers.yaml`의 `secrets`로만 쓰입니다. LLM은 `{{GMLIB_ID}}`/`{{GMLIB_PW}}`만 보고 Hub가 MCP 호출 직전에 값을 넣습니다. 사이트는 로그인 3회 실패 시 계정을 일시 잠그므로 `tool_call_limits`로 `browser_fill_form`을 1회로 막았고, `browser_type`은 노출하지 않습니다(0회).
- library는 실제 예약을 하므로 기본은 API Key 필수(`requires_api_key: ${LIBRARY_REQUIRES_API_KEY:-true}`)입니다. 혼자 테스트할 때만 `.env`에서 `LIBRARY_REQUIRES_API_KEY=false`로 끄고, 이때는 `HUB_HOST=127.0.0.1`로 둡니다([SECURITY.md](SECURITY.md) 3절).

## 8. 진행 현황
| Phase | 상태 |
|---|---|
| P0 기반 | ✅ |
| P1 MCP Layer (registry, client, catalog, auth: none/header/bearer, 서킷브레이커) | ✅ law·kosis 실서버 확인 |
| P2 LLM Adapter (OpenAI 호환, 스트리밍, tool-call 보정) | ✅ 로컬 qwen3.6:35b-a3b 확인 |
| P3 Orchestrator | ✅ |
| P4 Output (JSON/SSE, 연결 끊김 시 취소) | ✅ |
| P5 보안·운영 (API Key, reload, 상태) | ✅ / ⬜ rate limit |
| P6 bill 서버 | ✅ 호환용 개인 링크(`BILL_MCP_URL`)로 연결, 도구 13개. Bearer 방식은 401로 거부됨. OAuth는 추후 |
| P7 확장 | ✅ MCP 게이트웨이(`/mcp`) / ⬜ Redis, Docker |
| 도서관 예약(library) | 🔶 Hub 기능(Task 1~6) ✅, Playwright MCP 0.0.86 등록·검색·조회 경로 ✅, 로그인·예약 확인 대화상자·예약내역 화면 실측 ✅ / ⬜ 최종 수락 뒤 화면과 Hub 경유 예약 end-to-end(검증 기록 11차·11-2차·11-3차 참고) |

### 검증 기록 11차 (2026-12-09, library 서버: Playwright MCP 등록과 하안도서관 사이트 탐색)
- Playwright MCP `@playwright/mcp@0.0.86` 도구 25개 중 9개만 노출: `browser_navigate`, `browser_snapshot`, `browser_click`, `browser_type`, `browser_fill_form`, `browser_select_option`, `browser_wait_for`, `browser_press_key`, `browser_handle_dialog`. 로그인 실패 등은 alert 대화상자로 떠서, 대화상자가 떠 있는 동안 다른 도구가 모두 실패하므로(`does not handle the modal state`) `browser_handle_dialog`를 추가했습니다.
- 사이트에서 확인한 것(로그인 전 화면 기준):
  - 로그인: `https://gmlib.gm.go.kr/front/index.php?g_page=member&m_page=member01`, textbox "아이디"·"비밀번호", 버튼 "로그인 LOGIN"(일반 POST, 비밀번호 가공 없음). 실패 시 alert "아이디 또는 비밀번호가 틀립니다. N회 실패하였습니다. 3회이상 실패 시 일시적으로 로그인이 제한이 됩니다."
  - 하안 한정 검색: `https://gmlib.gm.go.kr/dls_le/index.php?mod=wdDataSearch&act=searchIList&item=total&word=<검색어>&manageCode[MB]=MB`. 자료검색 페이지(`/front/…search01`)는 이 페이지를 iframe으로 감싸므로 직접 열면 스냅샷이 18.9천 자로 줄어듭니다(감싼 페이지 30.5천 자). `manageCode`를 빼면 전체 도서관 검색이며 도서관 이름 옆에 (건수)가 나옵니다.
  - 결과 항목: 제목, 저자, 발행처, 발행년, 청구기호(복본은 끝에 `=2`, `=3`), 소장기관, 자료실, 상태(`대출가능` / `대출중` / `대출중(예약 N 명)`). `대출중` 항목에만 "대출예약" 링크가 있습니다. `대출가능` 항목은 "도서 예약불가"로 표시되고 "상호대차"·"무인대출예약" 링크가 붙습니다. 0건이면 "총 0권(개)", "검색된 자료가 없습니다."
  - 상세 화면의 소장정보 표에서 "대출예약"은 `act=dataReserve&bookKey=…` 링크입니다. 로그인 후 이 링크를 누른 다음 화면(확인 대화상자, 수령 도서관 선택, 완료·이미 예약·한도 초과 문구)은 확인하지 못했습니다.
- `result_drop_lines`(12개): 하안 검색 6건 18,870자 → 6,105자, 전체 도서관 검색 29,906자 → 9,932자. `max_result_chars: 12000` 안에 결과 10건이 들어갑니다.
- 검색 경로(예약 없음, Hub `/v1/query`, `servers: ["library"]`, 이번 검증만 입력 도구를 뺀 설정 사본 사용): "하안도서관에서 『불편한 편의점』 검색만 해줘" → `finish_reason: stop`, 3단계(navigate → snapshot → 답), 14.9초. 같은 요청 안의 두 호출이 한 세션을 이어 썼고(per_request) 오류 로그는 없었습니다. 답에 하안 소장 6건과 각 대출 상태(대출중·예약 인원, 외국어판 대출가능·예약불가)가 정확히 들어갔고 로그인하지 않았습니다. Hub 로그와 응답 JSON에서 `GMLIB_PW`·`GMLIB_ID`·`HUB_API_KEYS` 값은 0회 나왔습니다.
- 막힌 것: 탐색 중 로그인 1회가 "아이디 또는 비밀번호가 틀립니다(1회 실패)"로 실패했습니다. 로그인 폼은 값을 가공하지 않으므로 `.env`의 `GMLIB_ID`/`GMLIB_PW` 값을 사용자가 확인해야 합니다. 잠김을 피하려고 더 시도하지 않았습니다. 예약 관련 `result_hints`(이미 예약, 예약할 수 없, 예약불가, 초과)는 흔한 표현으로 넣었고, 로그인 확인 후 실제 문구로 고쳐야 합니다.

### 검증 기록 11-2차 (2026-12-09, library: API Key 필수 설정화, 로그인 재시도, 조회 질문)
- `requires_api_key`를 `${LIBRARY_REQUIRES_API_KEY:-true}`로 바꿨습니다. 값이 없거나 비면 true이고, `"false"`면 꺼집니다(단위 테스트 2개). 로컬 `.env`는 `false`, `HUB_HOST=127.0.0.1`, `HUB_AUTH_ENABLED=false`로 두고 확인했습니다.
- 로그인(사용자가 `.env` 계정을 고친 뒤 1회만 시도): 다시 alert "아이디 또는 비밀번호가 틀립니다. 1회 실패하였습니다. 3회이상 실패 시 일시적으로 로그인이 제한이 됩니다."로 실패했습니다. 두 번째 시도는 하지 않았습니다.
  - 문구가 이번에도 "1회"라서 실패 횟수가 초기화됐는지, 누적 2회인데 문구만 같은지는 알 수 없습니다.
  - `browser_fill_form`은 아이디·비밀번호 칸을 정상적으로 채웠습니다(Playwright 코드 기준). `.env` 값은 아이디 6자, 비밀번호 9자(따옴표로 감쌈, `#` 포함)이고 파싱 결과에 앞뒤 공백이 없습니다. Task 7 때와 길이가 같습니다.
  - 그래서 로그인 성공 화면, "대출예약"(`act=dataReserve`)을 누른 뒤 화면, 수령 도서관 선택, 확인·완료 문구, 내 예약 목록 형식은 여전히 확인하지 못했습니다. "대출예약" 링크는 열지 않았습니다.
  - 공개 페이지에서 본 것: 내서재는 `https://gmlib.gm.go.kr/front/index.php?g_page=mypage&m_page=mypage01`(메뉴 "나의 도서관 > 내서재")입니다. 예약 목록이 여기 있는지는 추정입니다. 로그인 링크에는 `returnUrl`(base64) 인자가 붙기도 합니다(미검증).
- 안내·한도 보완(`servers.yaml` library):
  - 순서를 하안 한정 검색 → 판정 → (예약 요청이고 대상 1건일 때만) 로그인 → 예약으로 바꿨습니다. 로그인 페이지에서는 snapshot을 먼저 하고 `browser_fill_form` 한 번으로만 로그인합니다.
  - `browser_type`은 allowlist에서 빼고 `tool_call_limits`를 0으로 뒀습니다. 검색은 URL로, 로그인은 fill_form으로 하므로 입력 도구가 필요 없고, 남겨 두면 로그인을 다시 입력하는 경로가 됩니다. `browser_handle_dialog`는 3 → 5로 올렸습니다(로그인 결과·예약 확인·완료 안내).
  - 판정 규칙: 복본 중 하나라도 대출가능이면 "지금 대출 가능"으로 답하고 예약하지 않습니다. 번역서·원서는 판본이 아니라 다른 작품입니다. "예약 가능해?"는 조회 질문입니다.
  - 완료 판정: "예약하시겠습니까?" 같은 확인 문구는 완료가 아닙니다. 완료는 완료 문구(추정: "예약되었습니다"·"예약이 완료") 또는 내서재 예약 목록에 그 책이 보이는 경우입니다(추정). 로그인 실패 hint를 `browser_wait_for`·`browser_handle_dialog` 결과에도 붙였고(실제로 click·wait_for 결과의 "Modal state"에 나옴), 로그인 제한 hint는 매 실패 문구의 "제한이 됩니다"와 겹치지 않게 "제한되었"(추정)으로 맞췄습니다.
- Hub `/v1/query`(`servers: ["library"]`, 인증 끔, `LIBRARY_REQUIRES_API_KEY=false`): library가 healthy로 켜졌습니다.
  - "하안도서관에 『불편한 편의점』 있어?" → `finish_reason: stop`, 3단계(navigate → snapshot → 답), 17.9초. 2021년판 복본 3권 모두 대출중(1권 예약 1명), "불편한 편의점. 2"(2022) 대출중으로 답했고 로그인하지 않았습니다. 답에 베트남어 몇 단어("tất cả đều")가 섞였습니다.
  - "하안도서관에 『작별하지 않는다』 예약 가능해?"(하안 5권: 대출중 2, 대출가능 3) → `finish_reason: stop`, 3단계, 8.5초. "지금 바로 대출 가능, 예약할 필요 없음"으로 답했고 로그인·예약하지 않았습니다.
  - Hub 로그·응답 JSON·탐색 기록에서 `GMLIB_ID`·`GMLIB_PW`·`HUB_API_KEYS`·`LAW_OC`·`BILL_MCP_URL` 값은 0회 나왔습니다(스크립트 비교).

### 검증 기록 11-3차 (2026-12-09, library: 로그인 성공 후 예약 화면 탐색)
사용자가 일반 브라우저에서 로그인에 성공해 실패 횟수를 초기화하고 `.env`의 `GMLIB_PW`를 고친 뒤, 직접 MCP 세션 스크립트로 탐색했습니다(Hub 경유 아님). 로그인은 1회만 시도했고 성공했습니다. **최종 수락(실제 예약 신청)은 하지 않았습니다.**
- 로그인 성공 화면: 실패 대화상자 없이 로그인 페이지를 벗어납니다. 로그인 POST 뒤 사이트가 `http://gmlib.gm.go.kr/`로 리다이렉트하는데, Playwright MCP의 `--allowed-origins "https://gmlib.gm.go.kr"`가 http 요청을 막아 클릭 결과의 Page URL이 `chrome-error://chromewebdata/`(제목 `gmlib.gm.go.kr`, 스냅샷 "gmlib.gm.go.kr이(가) 차단됨 / ERR_BLOCKED_BY_CLIENT")가 됩니다. 로그인 쿠키는 이미 설정돼 있어 https 페이지는 로그인 상태로 열립니다. http 출처는 세션 쿠키가 평문으로 나가므로 허용하지 않고, 이 화면을 성공 신호로 안내합니다. https 첫 화면 머리에는 "로그인" 대신 "로그아웃" 링크가 보입니다(이름·"님" 표시는 첫 화면에 없음).
- 검색 결과의 "대출예약" 링크(로그인 후): `href="./index.php?mod=wdDataSearch&act=dataReserve&bookKey=…"`, `onclick="return confirm('대출예약을 하시겠습니까?');"`. 사이트 JS(`wdDataSearch.js`)에는 예약 관련 코드가 없습니다. 즉 확인 대화상자가 유일한 관문이고, 수락하면 GET 한 번으로 바로 신청되는 구조입니다. 수령 도서관을 고르는 화면은 수락 전에는 없습니다. 탐색 때는 `act=dataReserve` 요청을 브라우저에서 차단(page.route abort, 차단 동작을 먼저 확인)해 둔 상태에서 링크를 누르고, 확인 대화상자("대출예약을 하시겠습니까?", 클릭 결과의 "Modal state")를 **취소**로 닫았습니다. 네트워크 기록에 `dataReserve` 요청은 없었습니다.
- **상세 페이지의 "대출예약" 버튼에는 확인 창이 없습니다**(`<a href="…act=dataReserve…" class="btn">`). 누르면 바로 신청되므로 안내에서 상세 페이지를 열지 않게 했습니다.
- 수령 도서관: 사이트 안내(이용자서비스 > 관외대출도서예약)에 "수령안내문자 받은 후 3일 이내 신청 도서관 자료실에서 수령", "예약권수 : 1인 3권 이내", "권당 예약 인원은 최대 3명(3인 초과 시 예약 불가)"이 있습니다. 예약도서 상호대차 전환 안내에도 "해당 도서가 소장 도서관에 도착하면"이 있어 수령처는 소장 도서관(하안)으로 봅니다.
- 내 예약 목록: `https://gmlib.gm.go.kr/dls_le/index.php?mod=wdDataSearch&act=dataLoanList&loanType=loanReservationData`(내서재 iframe의 "예약내역" 탭, 직접 열면 스냅샷 3.7천 자 → drop 후 2.7천 자). 머리에 회원 이름("○○님")·회원번호·"대출가능여부"·"예약권수 : N 건"이 나오고, 표 열은 번호, 등록번호, 자료명, 신청일자 / 반납예정일, 예약만기일, 소장기관, 상호대차 전환신청, 취소입니다. 비어 있으면 "예약중인 도서가 없습니다."(이번에 실제로 비어 있었음). 예약이 있을 때의 한 줄 형식은 열 이름까지만 확인했습니다.
- `servers.yaml` library 반영:
  - 실측으로 바꾼 것: 로그인 성공 판정(차단 화면 = 성공, 예약내역의 "예약권수" 표시로 확인), 예약 절차(로그인 → 예약내역 확인 → 하안 검색 재열기 → 목록의 대출예약 → 확인 수락 → 예약내역에서 완료 확인), 확인 문구 "대출예약을 하시겠습니까?"(이전 추정 "예약하시겠습니까"는 실제 문구와 맞지 않았음), 수령 도서관 선택 없음, 1인 3권·권당 3명 규정, 빈 예약내역 문구.
  - 새 `result_hints`: 클릭 결과 `chrome-error://chromewebdata`·스냅샷 `ERR_BLOCKED_BY_CLIENT`(로그인 성공 → 예약내역으로), `예약중인 도서가 없습니다`, `예약권수 : 3 건`(한도), `(예약 3 명)`(권당 인원 한도).
  - 새 `result_drop_lines` 2개: 예약내역·내서재 머리의 회원 이름 줄(`strong …: ○○님`)과 회원번호 줄. 모델 입력과 응답에 개인정보가 넘어가지 않게 합니다. 예약권수·표·도서 행·대출예약 링크는 남깁니다(단위 테스트).
  - 여전히 추정: 수락 뒤 뜨는 완료·이미 예약·예약 불가·한도 초과 문구, 로그인 제한 문구("제한되었"). 완료 판정은 "예약내역 자료명에 그 책이 보이면 완료"로 둡니다.
- 보지 못한 것: 최종 수락 뒤 화면(alert 문구와 이동 위치), 예약이 있는 예약내역의 실제 한 줄, "대출중(예약 3 명)" 항목에 대출예약 링크가 보이는지, Hub(Qwen) 경유 예약 흐름 전체. `browser_navigate` 한도 6은 새 절차(검색·로그인·예약내역·검색 재열기·예약내역) 5회에 맞습니다.
- 탐색 기록(scratchpad)·스테이징한 diff·이 문서에서 `.env` 비밀값은 0회 나왔고(스크립트 비교), 회원 이름·회원번호는 기록에서 `***`로 바꿨습니다.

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
- `stop_on_result` (servers.yaml, ToolExecutor): `[{pattern, reason}]`. 이 서버 도구의 원래 결과 텍스트(redact·drop_lines 전, 오류 결과 포함)에 정규식(`re.M`)이 매치되면 그 요청에서 그 서버의 도구를 더 실행하지 않습니다. 같은 단계에 줄 선 같은 서버 호출도 서버별 락 안에서 검사하므로 실행되지 않습니다. 매치된 결과 끝과 이후 호출 결과에 `[Hub 중단] {reason} …`가 붙고(`error: "stopped: {reason}"`), 다른 서버·최종 답변은 계속되며, `done.errors`에 `{"server", "message": "stopped: {reason}"}`가 한 번 들어갑니다. library는 로그인 실패·제한 문구와 허용 목록 밖 `Page URL`(상세 페이지 등)에 씁니다. 기본값은 빈 목록입니다.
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
