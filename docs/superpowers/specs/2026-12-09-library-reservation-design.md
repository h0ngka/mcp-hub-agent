# 설계: Playwright MCP로 도서관 책 예약 (광명시 하안도서관)

- 작성일: 2026-12-09
- 상태: 초안 (빌더 검토 반영, 사용자 최종 승인 전)

## 1. 의도와 이유
외부 Agent(Claude, Gemini 등)가 Hub에 **"『○○』 예약해줘" 한마디**만 보내면, Hub가 도서관 사이트에 로그인해 책을 찾고 예약까지 마친 뒤 결과를 돌려준다. 사람은 중간에 브라우저를 보거나 클릭하지 않는다.

지금까지 Hub는 조회 전용 MCP(법령·KOSIS·열린국회)만 다뤘다. 이번 기능은 **웹사이트에서 실제 행동을 하는 첫 사례**이고, 첫 대상은 광명시도서관 통합 사이트의 하안도서관이다. 사용자는 피클(Pickle) 앱처럼 범용 브라우저 조작 방식(아래 A안)을 골랐다. 사이트별 전용 코드 없이 다른 예약 사이트로도 넓힐 수 있는 구조를 원하기 때문이다.

## 2. 목표 / 비목표 / 반목표
**목표**
- `/v1/query`와 MCP 게이트웨이(`ask_public_data`)로 들어온 "책 예약" 요청 하나로 하안도서관 예약을 끝낸다.
- 예약 결과(성공·대기 순번·실패 사유)를 JSON/SSE 응답으로 돌려준다.
- Playwright MCP를 `servers.yaml` 등록만으로 붙인다. 사이트별 요령은 코드가 아니라 `servers.yaml`(`agent_hint`, `result_hints`)에 적는다.

**비목표 (이번에 하지 않음)**
- 예약 취소, 대출 연장, 상호대차, 다른 도서관이나 사이트 지원
- 여러 사용자 계정 지원 (계정은 하나, `.env`)
- 전화 예약, 결제가 있는 예약

**반목표 (기술적으로 동작해도 실패로 보는 것)**
- **엉뚱한 책을 예약하는 것.** 후보가 둘 이상이면 예약하지 않고 후보 목록을 돌려준다.
- 비밀번호가 LLM 입력, 응답, 로그, SSE 이벤트 어디에든 평문으로 남는 것.
- 같은 책을 중복 예약하거나, 실패 후 무한 재시도로 사이트에 부하를 주거나 차단당하는 것.
- 예약이 안 됐는데 "예약했습니다"라고 답하는 것. 완료는 사이트의 확인 메시지나 내 예약 목록으로 확인한 경우에만 말한다.

## 3. 제약
- 로컬 LLM은 Qwen 35b-a3b다. 긴 화면 스냅샷과 여러 단계 조작에 약하다. 이것이 이 설계에서 가장 큰 위험이다.
- Hub는 도구 호출마다 MCP에 새로 연결한다(`connectors/client.py` `_session`). Playwright MCP는 연결(MCP 세션)마다 브라우저 컨텍스트를 따로 두므로, 지금 구조로는 로그인 상태와 열린 페이지가 호출 사이에 사라진다.
- `AGENT_MAX_STEPS=6`(전역)과 `AGENT_TIMEOUT_S=180`으로는 로그인 → 검색 → 상세 → 예약(대략 8~15회 도구 호출)이 부족하다.
- 도구 결과는 서버별 `max_result_chars`에서 잘린다(`executor.truncate`). 페이지 스냅샷은 수만 자가 될 수 있다.
- 사이트: `https://gmlib.gm.go.kr/front/`. 로그인은 아이디·비밀번호 폼(`userId`, `userPw`, action `/dls_lu/member/index.php?act=login`)이고 캡차나 본인인증은 보이지 않는다. 하안도서관은 통합 검색에서 도서관을 골라 찾는다. 예약 버튼부터의 화면은 로그인 후에만 보여서 아직 확인하지 못했다.
- 비밀값 규칙(CLAUDE.md): `.env`와 `.env.example`을 함께 갱신하고, 값은 출력하지 않는다.

## 4. 검토한 접근
| 안 | 내용 | 장점 | 단점 |
|---|---|---|---|
| **A. Playwright MCP + Qwen 직접 조작** (선택) | Playwright MCP를 등록하고 Qwen이 navigate/click/type/snapshot 도구로 예약 | 범용, 사이트 추가는 설정만 | 세션 유지 기능 필요, 작은 모델의 오조작·스냅샷 길이 위험, 느림 |
| B. 전용 예약 MCP 서버 | Playwright 라이브러리로 절차를 코드로 고정, `search_books`/`reserve_book`만 노출 | 정확·빠름, Hub 코어 무수정 | 사이트마다 코드 필요, 화면 변경 시 수정 |
| C. A + 절차 안내 | A에 사이트별 단계를 `agent_hint`로 상세히 적음 | A보다 안정적 | A의 불안정성 일부 남음 |

**사용자 선택: A.** 피클처럼 범용 방식을 원한다. 단, C의 장점인 절차 안내를 `servers.yaml`에 적는 것은 A의 원칙(코드 없이 설정으로)과 충돌하지 않으므로 함께 쓴다. A가 끝내 정확도 기준(9절)을 못 맞추면 B를 다시 검토한다.

## 5. 설계

### 5.1 구성
```
외부 Agent ──"『불편한 편의점』 예약해줘"──▶ Hub (/v1/query, /mcp)
   Router: 'library' 서버 선택 (keywords: 예약, 도서관, 책, 대출)
   Orchestrator 루프 (요청 단위 세션 유지)
      └─ library__browser_navigate / browser_snapshot / browser_click / browser_type ...
            │ Streamable HTTP (하나의 MCP 세션 = 하나의 브라우저 컨텍스트)
            ▼
   Playwright MCP 서버 (로컬, npx @playwright/mcp --port 8931 --headless --isolated)
            ▼
   https://gmlib.gm.go.kr
```

### 5.2 Playwright MCP 실행 (설정만)
- 이 저장소 밖에서 따로 띄우는 로컬 프로세스다. `servers.yaml`에는 `id: library`(Playwright MCP 인스턴스)를 등록한다. URL은 `${PLAYWRIGHT_MCP_URL:-http://127.0.0.1:8931/mcp}`.
- 실행 옵션: headless, `--isolated`(요청마다 깨끗한 브라우저 컨텍스트), 허용 도메인을 `gmlib.gm.go.kr`로 제한(지원되는 옵션이면 사용). 디버깅 때만 headed로 띄운다.
- 실행 명령과 버전 고정(`@playwright/mcp@<버전>`)은 `docs/DEVELOPMENT.md`에 적는다. Hub가 직접 띄우지는 않는다(Ollama와 같은 취급).
- `tool_allowlist`로 필요한 도구만 노출한다: `browser_navigate`, `browser_snapshot`, `browser_click`, `browser_type`, `browser_fill_form`(있으면), `browser_select_option`, `browser_wait_for`, `browser_press_key`. 파일 업로드, JS 실행(`browser_evaluate`), 탭, PDF 같은 도구는 노출하지 않는다. 정확한 도구 이름은 설치한 버전의 `tools/list`로 확정한다.

### 5.3 Hub 변경 1: 요청 단위 세션 유지
- `ServerConfig`에 `session_mode: per_call | per_request`를 추가한다. 기본값은 `per_call`이라 기존 서버 동작은 바뀌지 않는다.
- `per_request` 서버는 한 요청(Orchestrator 실행 하나) 안의 첫 도구 호출에서 MCP 세션을 열고, 요청이 끝날 때(정상 종료, 타임아웃, 예외, 클라이언트 연결 끊김 모두) 닫는다. 같은 요청 안의 도구 호출은 그 세션을 재사용한다.
- 동시 요청은 각자 자기 세션을 가진다. `--isolated`라서 브라우저 상태가 섞이지 않는다.
- 같은 세션을 쓰는 호출은 한 단계 안에서 병렬로 나와도 **순서대로 하나씩** 실행한다(지금 Executor는 한 단계의 도구 호출을 병렬 실행한다). (Claude 결정)
- 같은 인자 반복 호출 차단은 브라우저 도구에서는 정상 호출(다른 페이지에서 `browser_snapshot` 다시 부르기)도 막는다. 서버별로 끄는 설정(`repeat_call_guard: false`)을 두고 library에서는 끈다. 반복 방지는 `tool_call_limits`가 맡는다. (Claude 결정)
- 도구 목록 조회(`list_tools`)는 지금처럼 호출마다 연결하고 TTL 캐시를 쓴다.
- MCP 게이트웨이의 직접 중계(`library__browser_*`를 외부 Agent가 바로 부르는 경우)는 요청이 호출 하나라서 세션이 이어지지 않는다. 이번 범위에서는 **library 서버의 직접 중계를 막고 `ask_public_data`로만 쓰게 한다**(설정 `gateway_passthrough: false`).

### 5.4 Hub 변경 2: 서버별 단계·시간 한도
- `ServerConfig`에 `max_steps`와 `timeout_s_agent`(요청 전체 제한)를 추가한다. 라우팅된 서버에 값이 있으면 전역 기본값 대신 그중 큰 값을 쓴다. library 초기값은 `max_steps: 20`, 요청 전체 300초로 두고 실측으로 조정한다.
- 마무리 답변 90초 제한과 `LLM_MAX_TOKENS` 상한은 그대로 둔다(CLAUDE.md).

### 5.5 Hub 변경 3: 비밀값 주입과 가리기
- Qwen에게는 비밀번호를 보여 주지 않는다. `servers.yaml`에 `secrets: {GMLIB_ID: "${GMLIB_ID}", GMLIB_PW: "${GMLIB_PW}"}`를 두고, `agent_hint`로 "아이디 칸에는 `{{GMLIB_ID}}`, 비밀번호 칸에는 `{{GMLIB_PW}}`를 입력하라"고 안내한다.
- Executor가 도구 호출 직전에 인자 안의 `{{NAME}}`을 실제 값으로 바꾼다. 이벤트, 로그, 출처(`sources`)에는 바꾸기 전 인자(자리표시자)만 남긴다.
- 도구 결과에 비밀값이 그대로 나오면 `***`로 바꾼 뒤 LLM에 넘긴다(입력창 값이 스냅샷에 보이는 경우 대비).
- Playwright MCP 자체의 `--secrets` 기능이 같은 일을 해 주면 그것을 쓰고 Hub 쪽 구현은 줄인다. 설치 후 확인한다.

### 5.6 Hub 변경 4: 스냅샷 줄이기
- Playwright MCP의 접근성 스냅샷은 길다. `max_result_chars`에서 잘리면 예약 버튼이 사라질 수 있다.
- 1차: library의 `max_result_chars`를 넉넉히(예: 12000) 두고, 스냅샷에서 답에 쓰지 않는 줄(빈 `generic` 노드, 메뉴·푸터 반복 링크)을 지우는 서버별 결과 필터 설정(`result_drop_lines` 정규식 목록)을 추가한다. `result_drop_fields`의 텍스트 버전이다.
- 2차(필요 시): 검색 결과 페이지로 바로 가는 URL을 `agent_hint`에 적어 단계와 스냅샷 수를 줄인다(예: 검색어와 도서관 코드를 쿼리로 넣은 URL).

### 5.7 사이트 절차 안내 (`servers.yaml`의 `agent_hint`, `result_hints`)
사이트 탐색 후 확정하되, 형태는 이렇다.
1. 로그인 페이지 URL로 이동 → 아이디·비밀번호 자리표시자 입력 → 로그인.
2. 검색 URL(하안도서관 한정)로 이동.
3. 결과를 8절 규칙 2·3으로 판정한다. 0종이면 "못 찾음"(다른 분관 소장이면 그 사실), 판정이 안 되면 후보(제목·저자·출판사·연도) 또는 권 질문을 돌려주고 멈춘다. 조회 질문이면 여기서 멈춘다(규칙 1).
4. 1종이면 상세 → 예약 버튼 → 확인.
5. 확인 메시지(또는 내 예약 목록)로 성공을 확인한 뒤 답한다.
- `result_hints`: 로그인 실패 문구, "이미 예약", "예약 불가(비치중)", 예약 한도 초과 같은 문구가 결과에 보이면 재시도하지 말고 그 사유로 답하라는 안내.
- `tool_call_limits`: 예약 버튼 클릭이 반복되지 않게 `browser_click` 상한(예: 8), 로그인 시도는 안내로 1회.

### 5.8 응답
- API 스키마(`schemas.py`, SSE 이벤트)는 바꾸지 않는다. 결과는 기존 `answer` 텍스트와 `sources`로 전달한다. 형식이 바뀌면 `docs/API.md`도 고친다.

## 6. 보안
- 계정은 `.env`의 `GMLIB_ID`, `GMLIB_PW`에 두고 `.env.example`에 자리표시자를 추가한다.
- 브라우저 쪽 허용 도메인을 제한하고 위험한 도구는 노출하지 않는다(5.2).
- 예약은 실제 부작용이 있는 행동이다. 라우팅 범위는 8절 규칙 1을 따른다.
- Hub API Key가 없으면 열리는 현재 동작(`docs/SECURITY.md`)을 고려해, **library 서버는 `HUB_API_KEYS`가 비어 있으면 비활성**으로 둔다.
- `docs/SECURITY.md`에 쓰기 행동 서버와 비밀값 주입 방식을 추가한다.

## 7. 테스트
- 단위 테스트(`tests/unit`, `tests/fakes.py`):
  - `per_request` 세션: 한 요청의 여러 호출이 같은 세션을 쓰고, 끝나면(예외·타임아웃 포함) 닫히는지. `per_call` 기존 동작 회귀.
  - 비밀값 주입: 실제 호출 인자에는 값이 들어가고, 이벤트·로그·sources에는 자리표시자만 있는지. 결과 속 비밀값이 가려지는지.
  - 라우팅: 예약 의도 없는 질의·fallback·혼합 라우팅에서 library 제외.
  - 같은 세션 호출의 순차 실행, `repeat_call_guard: false`.
  - 서버별 `max_steps`·시간 한도 적용. `result_drop_lines`. 게이트웨이 직접 중계 차단.
- 통합 테스트(`-m integration`): 실제 Playwright MCP + 사이트로 검색까지만 자동 실행한다. **실제 예약은 자동 테스트에 넣지 않고** 수동 검증으로 하며, 검증 후 사이트에서 직접 취소한다.

## 8. 정한 것과 빌더에게 남긴 것
**사용자가 정한 것**: 첫 대상은 광명시 하안도서관. 외부 Agent 한마디로 예약을 끝낸다. 방식은 A(Playwright MCP + Qwen 직접 조작).

**사용자가 승인한 규칙 (2026-12-09)**
1. **실행 조건:** "예약" 의도가 분명한 요청만 library로 보낸다. 라우터 fallback(전체 서버 사용)과 다른 서버와의 혼합 라우팅에서는 library를 뺀다. "있어?", "대출 가능해?" 같은 조회 질문은 검색까지만 하고 예약하지 않는다. API Key별 권한 구분은 이번에 하지 않는다(단일 사용자). → router 수정(예: `ServerConfig.route_only_on_keywords` 같은 설정으로 fallback·혼합 제외)과 `ask_public_data` 설명 갱신이 필요하다.
2. **"정확히 1종" 기준:** 같은 작품의 판본이 여러 개(개정판, 연도별, 큰글자책)면 지금 예약 가능한 것 중 최신판을 예약한다. 상·하권이나 1·2권처럼 권이 나뉘면 어느 권인지 되묻는다(예약 안 함). 요청에 저자나 출판사가 있으면 그것으로 좁힌다. 제목이 다른 작품이 여럿 남으면 후보를 돌려준다.
3. **도서관 범위:** 하안도서관 소장본만 예약한다. 다른 분관에만 있으면 "○○도서관에 있음"을 알리고 예약하지 않는다(상호대차 범위 밖). 수령 도서관을 고르는 화면이 있으면 하안을 고른다.

**제안(Claude가 정함, 사용자 승인됨)**
- 비밀번호는 Hub가 자리표시자로 주입하고 LLM에는 보이지 않는다.
- Playwright MCP는 Hub 밖에서 따로 띄운다. headless, isolated.
- 게이트웨이 직접 중계는 막는다. API Key가 없으면 library는 비활성.

**빌더에게 남긴 것**: 정확한 Playwright MCP 버전과 도구 이름, `--secrets`·허용 도메인 옵션 지원 여부, 사이트 예약 화면의 실제 단계와 문구, 스냅샷 필터 정규식, `max_steps`·시간 한도 실측값.

## 9. 완료 기준
- 실제 사이트에서 서로 다른 책 5권으로 수동 검증한다: 단일 일치 3건, 후보 여럿 1건, 없는 책 1건. 단일 일치는 예약 성공을 사이트에서 확인하고, 나머지는 예약 없이 올바른 답을 돌려준다.
- 비밀번호가 로그, SSE, 응답 어디에도 나오지 않는다.
- 요청 하나가 300초 안에 끝난다.
- 5건 중 단일 일치 예약 성공이 3건 중 2건 미만이면 B안을 다시 검토한다.
- `uv run pytest` 통과. `docs/DEVELOPMENT.md` 진행 현황과 검증 기록 갱신.
