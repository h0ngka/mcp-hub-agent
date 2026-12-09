# 도서관 책 예약 (Playwright MCP) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 외부 Agent가 "『○○』 예약해줘" 한마디를 보내면, Hub의 Qwen이 Playwright MCP로 광명시도서관 사이트에 로그인해 하안도서관 소장본을 예약하고 결과를 답한다.

**Architecture:** Playwright MCP는 Hub 밖의 로컬 HTTP MCP 서버로 띄우고 `servers.yaml`에 `library`로 등록한다. Hub 코어에는 서버별 설정으로 켜는 기능 다섯 가지를 추가한다. ① 요청 단위 MCP 세션 유지(전용 소유 태스크가 세션을 열고 닫음) ② 비밀값 자리표시자 주입과 결과 가리기 ③ 스냅샷 줄 필터 ④ 서버별 단계·시간 한도와 반복 호출 차단 해제 ⑤ 라우팅·게이트웨이 제한. 사이트 절차는 `agent_hint`와 `result_hints`에 적는다.

**Tech Stack:** Python 3.12(uv), FastAPI, 공식 `mcp` SDK(`streamable_http_client`, `ClientSession`), anyio, pytest(asyncio_mode=auto), `@playwright/mcp`(Node, npx).

**Spec:** `docs/superpowers/specs/2026-12-09-library-reservation-design.md`

## Global Constraints
- 명령은 `~/.local/bin/uv run …`으로 실행한다(시스템 Python 3.9 금지).
- 새 `ServerConfig` 필드는 모두 기본값이 기존 동작과 같아야 한다. law·kosis·bill 동작은 바뀌지 않는다.
- 비밀값(`GMLIB_ID`, `GMLIB_PW`, `BILL_MCP_URL`, `LAW_OC`)은 로그·출력·테스트·커밋에 넣지 않는다. 테스트에는 가짜 값을 쓴다. `.env`는 값을 출력하지 말고 설정 여부와 길이만 본다.
- 새 `${VAR}`를 추가하면 `.env.example`과 로컬 `.env`를 함께 갱신하고 변수 이름 목록이 같은지 이름만 비교한다.
- `LLM_MAX_TOKENS` 상한과 마무리 답변 90초 제한(`final_grace_s`)은 유지한다.
- API 응답 스키마(`schemas.py`, SSE 이벤트 종류)는 바꾸지 않는다.
- 테스트 설정은 `Settings(_env_file=None, ...)`로 만든다.
- 브랜치 `feat/library-reservation`에서 작업한다(`main` 직접 커밋 금지, `--no-verify` 금지). 커밋 메시지 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`를 붙인다.
- 실제 예약은 자동 테스트에서 하지 않는다. 수동 검증 후 사이트에서 직접 취소한다.

## Review Focus
1. **소유 태스크가 아닌 곳에서 세션 닫기:** MCP 세션(anyio task group)을 연 태스크와 닫는 태스크가 다르면 "cancel scope in a different task" 오류가 난다. 요청이 정상 종료, 타임아웃, 예외, 클라이언트 연결 끊김(async generator `aclose`) 중 어떻게 끝나도 세션이 닫히고 오류가 새지 않아야 한다. → Task 1, Task 2 테스트.
2. **비밀값 누출 경로:** 도구 오류 메시지(`MCPCallError` 문자열), `tool_call` 이벤트 인자, `done.sources`, 결과 미리보기(`preview`)에 실제 비밀번호가 나오면 안 된다. → Task 3 테스트.
3. **조회 질문이 예약으로 이어지는 경우:** "하안도서관에 『X』 있어?"는 library로 라우팅되지 않아야 한다. 제목에 "법"이 들어간 책을 예약할 때 라우터가 library와 law를 함께 고르면 library만 남아야 한다. → Task 5 테스트.
4. **같은 세션 호출의 병렬 실행:** 한 단계에서 `browser_click` 두 개가 나와도 순서대로 하나씩 실행돼야 한다. → Task 2 테스트.
5. **세션이 중간에 죽은 경우:** 브라우저 세션 연결이 끊기면 다음 호출은 오류 메시지를 돌려주고, 요청은 `done`으로 끝나야 한다(무한 대기 금지). → Task 1 테스트.

---

### Task 1: 요청 단위 MCP 세션 (`RequestSessions`)

**Files:**
- Create: `src/mcp_hub/connectors/session_pool.py`
- Modify: `src/mcp_hub/connectors/client.py` (`MCPServerClient`에 `open_session()` 추가, 결과 변환을 함수로 분리)
- Modify: `src/mcp_hub/connectors/registry.py` (`ServerConfig.session_mode`)
- Test: `tests/unit/test_session_pool.py`

**Interfaces:**
- Produces:
  - `ServerConfig.session_mode: Literal["per_call", "per_request"] = "per_call"`
  - `MCPServerClient.open_session(self) -> AbstractAsyncContextManager[BoundSession]`: 기존 `_session()`을 감싸 `BoundSession`을 내준다. `BoundSession.call_tool(name: str, arguments: dict) -> ToolResult`는 `tool_allowed` 검사, `fail_after(timeout_s)`, `_ok`/`_fail` 처리를 `MCPServerClient.call_tool`과 똑같이 한다.
  - `to_tool_result(result) -> ToolResult` (`client.py` 모듈 함수, 기존 `call_tool` 끝부분 추출)
  - `class RequestSessions` (`session_pool.py`):
    - `async def call(self, server_id: str, opener: Callable[[], AbstractAsyncContextManager[SessionLike]], tool: str, arguments: dict) -> ToolResult`
    - `async def aclose(self) -> None` (여러 번 불러도 안전)
    - `SessionLike`는 `call_tool(name, arguments) -> Awaitable[ToolResult]`를 가진 Protocol.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/unit/test_session_pool.py`). 가짜 opener는 열기·닫기 횟수와 진입·종료 태스크를 기록하는 `asynccontextmanager`로 만든다.

```python
async def test_same_server_reuses_one_session():
    pool = RequestSessions(); opener = FakeOpener()
    await pool.call("library", opener, "browser_navigate", {"url": "u"})
    await pool.call("library", opener, "browser_snapshot", {})
    assert opener.opened == 1
    await pool.aclose()
    assert opener.closed == 1

async def test_session_closed_in_same_task_it_was_opened():
    pool = RequestSessions(); opener = FakeOpener()
    await asyncio.gather(pool.call("library", opener, "a", {}), pool.call("library", opener, "b", {}))
    await pool.aclose()
    assert opener.enter_task is opener.exit_task  # anyio cancel scope 규칙

async def test_calls_on_one_session_run_sequentially():
    pool = RequestSessions(); opener = FakeOpener(delay=0.05)
    await asyncio.gather(*(pool.call("library", opener, f"t{i}", {}) for i in range(3)))
    assert opener.max_concurrent == 1
    assert opener.order == ["t0", "t1", "t2"]
    await pool.aclose()

async def test_open_failure_returns_error_to_each_call_and_does_not_hang():
    pool = RequestSessions()
    with pytest.raises(MCPCallError):
        await asyncio.wait_for(pool.call("library", FailingOpener(), "a", {}), 2)
    await asyncio.wait_for(pool.aclose(), 2)

async def test_aclose_without_calls_and_twice_is_safe():
    pool = RequestSessions(); await pool.aclose(); await pool.aclose()
```

- [ ] **Step 2: 실패 확인**
Run: `~/.local/bin/uv run pytest tests/unit/test_session_pool.py -v`
Expected: FAIL (`ModuleNotFoundError: mcp_hub.connectors.session_pool`)

- [ ] **Step 3: `RequestSessions` 구현.** 서버마다 **소유 태스크** 하나(`asyncio.create_task`)가 `async with opener() as session:` 안에서 `asyncio.Queue`의 `(tool, arguments, future)`를 하나씩 처리한다. 세션 열기와 닫기가 모두 그 태스크 안에서 일어난다. `call`은 future를 넣고 기다린다. `aclose`는 종료 표시를 넣고 태스크를 기다린다. 열기에 실패하면 대기 중인 future와 이후 호출 모두 `MCPCallError`로 끝낸다. 소유 태스크가 죽어도 `call`이 영원히 기다리지 않도록, future를 기다릴 때 태스크 종료도 함께 감시한다.

- [ ] **Step 4: `ServerConfig.session_mode`, `MCPServerClient.open_session`, `to_tool_result` 추가.** 기존 `call_tool`은 `to_tool_result`를 쓰도록만 바꾸고 동작은 그대로 둔다.

- [ ] **Step 5: 통과 확인**
Run: `~/.local/bin/uv run pytest tests/unit -v`
Expected: 새 테스트 PASS, 기존 테스트 모두 PASS

- [ ] **Step 6: Commit** — `feat: 요청 단위 MCP 세션 풀(RequestSessions) 추가`

---

### Task 2: Executor·Orchestrator에 요청 세션 연결

**Files:**
- Modify: `src/mcp_hub/agent/executor.py` (`ToolExecutor.__init__`, `_one`, `run`)
- Modify: `src/mcp_hub/agent/orchestrator.py` (`run`: 세션 생성과 `finally` 정리)
- Modify: `src/mcp_hub/hub.py` (`_apply`에서 `per_request_servers` 전달)
- Modify: `tests/fakes.py` (`FakeMCPClient.open_session` 추가: 열기·닫기 횟수 기록)
- Test: `tests/unit/test_catalog_executor.py`, `tests/unit/test_orchestrator_api.py`

**Interfaces:**
- Consumes: `RequestSessions.call/aclose`, `MCPServerClient.open_session` (Task 1)
- Produces:
  - `ToolExecutor(..., per_request_servers: set[str] | None = None)`
  - `ToolExecutor.run(calls, allowed, sessions: RequestSessions | None = None) -> list[ToolExecution]`: `per_request_servers`에 속한 서버는 `sessions.call(server, client.open_session, tool, args)`로, 나머지는 지금처럼 `client.call_tool`로 부른다. `sessions`가 `None`이면 모든 서버를 per_call로 부른다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
async def test_executor_per_request_server_uses_shared_session():
    # FakeMCPClient("library", {...}) + per_request_servers={"library"}
    # 두 번 run → open_session 1회, call_tool(직접) 0회
    ...
    assert lib.opened == 1 and lib.direct_calls == 0

async def test_executor_per_call_server_unchanged_with_sessions():
    # law 는 sessions 를 넘겨도 client.call_tool 직접 호출
    ...

async def test_orchestrator_closes_request_session_on_done():
    # library 서버 2단계 도구 호출 후 text_step → done 이후 lib.closed == 1

async def test_orchestrator_closes_request_session_when_consumer_stops_early():
    gen = hub.orchestrator.run(req, request_id="r")
    async for ev in gen:
        if ev.type == "tool_result":
            break
    await gen.aclose()
    assert lib.closed == 1

async def test_orchestrator_closes_request_session_on_timeout():
    # timeout_s 를 아주 짧게, 도구 호출 1회 후 마감 → finish_reason == "timeout", lib.closed == 1
```

- [ ] **Step 2: 실패 확인**
Run: `~/.local/bin/uv run pytest tests/unit/test_catalog_executor.py tests/unit/test_orchestrator_api.py -v`
Expected: 새 테스트 FAIL

- [ ] **Step 3: 구현.** `Orchestrator.run`은 시작할 때 `RequestSessions()`를 만들어 `self.hub.executor.run(fresh, allowed, sessions)`에 넘기고, 본문 전체를 `try/finally`로 감싸 `await sessions.aclose()`를 부른다. `done` 이벤트를 내기 **전에** 닫는다(브라우저를 빨리 돌려주기 위해). `Hub._apply`는 `{sid for sid, c in new.items() if c.config.session_mode == "per_request"}`를 넘긴다.

- [ ] **Step 4: 통과 확인**
Run: `~/.local/bin/uv run pytest tests/unit -v`
Expected: 모두 PASS

- [ ] **Step 5: Commit** — `feat: per_request 서버는 한 요청 동안 같은 MCP 세션을 쓴다`

---

### Task 3: 비밀값 주입·가리기와 결과 줄 필터

**Files:**
- Create: `src/mcp_hub/agent/secrets.py`
- Modify: `src/mcp_hub/connectors/registry.py` (`ServerConfig.secrets`, `ServerConfig.result_drop_lines`)
- Modify: `src/mcp_hub/agent/executor.py` (`_one`에서 주입·가리기·필터 적용)
- Modify: `src/mcp_hub/hub.py` (`_apply`에서 전달)
- Test: `tests/unit/test_secrets.py`, `tests/unit/test_catalog_executor.py`

**Interfaces:**
- Produces:
  - `ServerConfig.secrets: dict[str, str] = {}`: 이름 → 값(`${GMLIB_PW}` 치환 후). 이름은 `[A-Z0-9_]+`.
  - `ServerConfig.result_drop_lines: list[str] = []`: 정규식. 결과 텍스트에서 하나라도 매치되는 줄을 지운다. 잘못된 정규식은 설정 로드 때 `ValueError`.
  - `inject_secrets(value: Any, secrets: dict[str, str]) -> Any` (`secrets.py`): dict·list를 재귀적으로 돌며 문자열 속 `{{NAME}}`을 값으로 바꾼다. 모르는 이름은 그대로 둔다. 원본은 바꾸지 않는다.
  - `redact_secrets(text: str, secrets: dict[str, str]) -> str`: 값이 4자 이상인 비밀값을 `***`로 바꾼다.
  - `drop_lines(text: str, patterns: list[re.Pattern]) -> str` (`executor.py`)
  - `ToolExecutor(..., secrets: dict[str, dict[str, str]] | None = None, result_drop_lines: dict[str, list[str]] | None = None)`

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_inject_secrets_nested_and_unknown_kept():
    args = {"fields": [{"value": "{{GMLIB_PW}}"}, {"value": "{{OTHER}}"}]}
    out = inject_secrets(args, {"GMLIB_PW": "pw-fake-1234"})
    assert out["fields"][0]["value"] == "pw-fake-1234"
    assert out["fields"][1]["value"] == "{{OTHER}}"
    assert args["fields"][0]["value"] == "{{GMLIB_PW}}"  # 원본 불변

def test_redact_secrets():
    assert redact_secrets('textbox "비밀번호": pw-fake-1234', {"GMLIB_PW": "pw-fake-1234"}) == 'textbox "비밀번호": ***'

async def test_executor_sends_real_value_but_records_placeholder():
    # FakeMCPClient 가 받은 인자: 실제 값 / ToolExecution.arguments·preview·text: 자리표시자 또는 ***
    ...
    assert lib.calls[0][1]["text"] == "pw-fake-1234"
    assert ex.arguments["text"] == "{{GMLIB_PW}}"
    assert "pw-fake-1234" not in ex.text and "pw-fake-1234" not in ex.preview

async def test_executor_redacts_secret_in_error_message():
    # call_tool 이 MCPCallError("... pw-fake-1234 ...") → ex.text, ex.error 에 값 없음

async def test_done_event_has_no_secret():
    # orchestrator 1회 실행 후 모든 이벤트를 json.dumps 한 문자열에 "pw-fake-1234" 없음

async def test_drop_lines_applied_before_truncate():
    # result_drop_lines=[r"^\s*- generic\s*$"] 인 서버: 해당 줄이 사라지고, 남은 줄은 순서 유지

def test_invalid_drop_line_regex_rejected():
    with pytest.raises(ValueError):
        ServerConfig(id="x", name="x", url="u", result_drop_lines=["("])
```

- [ ] **Step 2: 실패 확인**
Run: `~/.local/bin/uv run pytest tests/unit/test_secrets.py tests/unit/test_catalog_executor.py -v`
Expected: FAIL

- [ ] **Step 3: 구현.** `_one` 순서: 실제 호출 인자 = `inject_secrets(call.arguments, secrets[server])` → 호출 → 결과 텍스트(또는 오류 메시지)에 `redact_secrets` → `drop_lines` → `compact_json` → `truncate` → 힌트. `ToolExecution.arguments`에는 `call.arguments`(자리표시자)를 그대로 둔다. `result_hints`의 `contains` 검사는 가린 뒤의 텍스트로 한다.

- [ ] **Step 4: 통과 확인**
Run: `~/.local/bin/uv run pytest tests/unit -v`
Expected: 모두 PASS

- [ ] **Step 5: Commit** — `feat: 서버별 비밀값 자리표시자 주입·결과 가리기, 결과 줄 필터`

---

### Task 4: 서버별 단계·시간 한도와 반복 호출 차단 해제

**Files:**
- Modify: `src/mcp_hub/connectors/registry.py` (`max_steps`, `agent_timeout_s`, `repeat_call_guard`)
- Modify: `src/mcp_hub/agent/orchestrator.py` (`run`)
- Test: `tests/unit/test_orchestrator_api.py`

**Interfaces:**
- Produces:
  - `ServerConfig.max_steps: int | None = None`
  - `ServerConfig.agent_timeout_s: float | None = None`
  - `ServerConfig.repeat_call_guard: bool = True`
  - 규칙: 라우팅된 서버 중 값이 있는 것의 최댓값을 전역 기본값과 비교해 큰 값을 쓴다. `max_steps = req.max_steps or max(default + extra*steps_per_extra, *server_max_steps)`. `deadline = started + max(timeout_s, *server_agent_timeout_s) + extra*timeout_per_extra`. `route` 이벤트의 `max_steps`도 같은 값.
  - `repeat_call_guard=False`인 서버의 도구는 `seen_calls` 중복 검사를 건너뛴다. `tool_call_limits`는 그대로 적용한다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
async def test_server_max_steps_overrides_default():
    # 전역 agent_max_steps=4, library.max_steps=20 → route 이벤트 max_steps == 20, 6단계 도구 호출이 max_steps 로 끊기지 않음

async def test_server_max_steps_not_applied_when_not_routed():
    # law 만 라우팅 → max_steps == 4

async def test_repeat_guard_off_allows_same_args_twice():
    # library(repeat_call_guard=False) browser_snapshot {} 2회 → 둘 다 실제 실행(lib.calls 2개)

async def test_repeat_guard_off_still_respects_tool_call_limits():
    # tool_call_limits={"browser_click": 2}, 3회 호출 → 실제 실행 2회
```

- [ ] **Step 2: 실패 확인**
Run: `~/.local/bin/uv run pytest tests/unit/test_orchestrator_api.py -v`
Expected: 새 테스트 FAIL

- [ ] **Step 3: 구현** (위 규칙대로)

- [ ] **Step 4: 통과 확인**
Run: `~/.local/bin/uv run pytest tests/unit -v`
Expected: 모두 PASS

- [ ] **Step 5: Commit** — `feat: 서버별 max_steps·agent_timeout_s, repeat_call_guard 설정`

---

### Task 5: 예약 서버 라우팅 제한

**Files:**
- Modify: `src/mcp_hub/connectors/registry.py` (`route_requires_keywords`)
- Modify: `src/mcp_hub/agent/router.py` (`Router.route`)
- Test: `tests/unit/test_router.py` (새 파일)

**Interfaces:**
- Produces:
  - `ServerConfig.route_requires_keywords: list[str] = []`: 비어 있지 않으면 "제한 서버"다.
  - 규칙 (`forced`가 아닐 때만):
    1. 질의에 `route_requires_keywords` 중 하나도 없는 제한 서버는 후보에서 뺀다.
    2. `method == "all"` 폴백에서는 제한 서버를 뺀다.
    3. LLM이나 키워드가 제한 서버와 다른 서버를 함께 고르면 제한 서버 **하나만** 남긴다(질의에 필수 키워드가 있는 상태이므로 예약 의도가 분명하다고 본다). 사양의 "혼합 라우팅에서는 뺀다"를 이렇게 해석한다. 제목에 "법"이 든 책의 예약이 law로 새는 것을 막기 위해서다.
    4. `forced`(요청이 `servers`로 지정)는 규칙을 적용하지 않는다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
LIB = ServerConfig(id="library", name="도서관", url="u", keywords=["예약", "도서관", "책"], route_requires_keywords=["예약"])

async def test_lookup_query_does_not_route_to_restricted_server():
    d = await Router(FakeLLM([], route_json='{"servers": ["library"]}')).route("하안도서관에 『불편한 편의점』 있어?", [LAW, LIB])
    assert "library" not in d.servers

async def test_reserve_query_routes_to_restricted_server():
    d = await Router(FakeLLM([], route_json='{"servers": ["library"]}')).route("『불편한 편의점』 예약해줘", [LAW, LIB])
    assert d.servers == ["library"]

async def test_mixed_selection_keeps_only_restricted_server():
    d = await Router(FakeLLM([], route_json='{"servers": ["law", "library"]}')).route("『법의 정신』 예약해줘", [LAW, LIB])
    assert d.servers == ["library"]

async def test_all_fallback_excludes_restricted_server():
    d = await Router(FakeLLM([], route_json='{}')).route("예약 아무거나", [LAW, KOSIS, LIB_NO_KW_MATCH])
    assert "library" not in d.servers  # 키워드 폴백도 실패해 all 로 갈 때

async def test_forced_bypasses_restriction():
    d = await Router(FakeLLM([])).route("있어?", [LAW, LIB], forced=["library"])
    assert d.servers == ["library"]

async def test_single_candidate_after_filter_is_used_without_llm():
    # 제한 서버가 빠져 후보가 law 하나 → method == "single"
```

- [ ] **Step 2: 실패 확인**
Run: `~/.local/bin/uv run pytest tests/unit/test_router.py -v`
Expected: FAIL

- [ ] **Step 3: 구현** (위 규칙대로. 1번 필터는 기존 `len(candidates) == 1` 분기보다 먼저 적용한다)

- [ ] **Step 4: 통과 확인**
Run: `~/.local/bin/uv run pytest tests/unit -v`
Expected: 모두 PASS

- [ ] **Step 5: Commit** — `feat: route_requires_keywords로 예약 서버를 명시적 요청에만 라우팅`

---

### Task 6: 게이트웨이 직접 중계 차단과 API Key 필수 서버

**Files:**
- Modify: `src/mcp_hub/connectors/registry.py` (`gateway_passthrough`, `requires_api_key`)
- Modify: `src/mcp_hub/gateway.py` (`list_tools`, `_relay`, `ASK_DESCRIPTION`, `GATEWAY_INSTRUCTIONS`, `ASK_SCHEMA.servers` 설명)
- Modify: `src/mcp_hub/hub.py` (`_apply`: `requires_api_key`이고 `settings.api_key_map()`이 비면 상태 `missing_credentials`, `last_error="HUB_API_KEYS 가 설정돼야 사용할 수 있는 서버"`)
- Modify: `src/mcp_hub/api/routes_tools.py` (`POST /v1/tools/call`도 `gateway_passthrough=False` 서버는 거부. 같은 이유로 막는다)
- Modify: `docs/API.md` (`ask_public_data` 설명과 직접 중계 제외 서버 안내)
- Test: `tests/unit/test_gateway.py`, `tests/unit/test_registry_auth.py`, `tests/unit/test_orchestrator_api.py`

**Interfaces:**
- Produces:
  - `ServerConfig.gateway_passthrough: bool = True`
  - `ServerConfig.requires_api_key: bool = False`
  - `ASK_DESCRIPTION`은 "공공데이터 조회"와 함께 "도서관 책 예약(실제 예약이 실행됨)"을 포함한다. 서버 목록 문구는 하드코딩하지 말고 지금 방식을 유지한다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
async def test_gateway_hides_and_refuses_non_passthrough_tools():
    # library(gateway_passthrough=False) 도구는 list_tools 에 없고, library__browser_click 호출 → isError, "ask_public_data" 안내 문구 포함

def test_tools_call_endpoint_refuses_non_passthrough_server():
    # POST /v1/tools/call {"server":"library",...} → 403

def test_requires_api_key_server_disabled_without_keys():
    # Settings(_env_file=None, hub_api_keys="") + library(requires_api_key=True) → client.available is False, status "missing_credentials"

def test_requires_api_key_server_enabled_with_keys():
    # hub_api_keys="claude:secret" → available
```

- [ ] **Step 2: 실패 확인**
Run: `~/.local/bin/uv run pytest tests/unit -v`
Expected: 새 테스트 FAIL

- [ ] **Step 3: 구현** (위 인터페이스대로)

- [ ] **Step 4: 통과 확인**
Run: `~/.local/bin/uv run pytest tests/unit -v`
Expected: 모두 PASS

- [ ] **Step 5: Commit** — `feat: 예약 서버의 게이트웨이 직접 중계 차단, API Key 필수 옵션`

---

### Task 7: Playwright MCP 준비와 사이트 탐색, `servers.yaml` 등록

이 작업은 사용자의 도서관 계정이 필요하다. 시작 전에 사용자가 `.env`에 `GMLIB_ID`, `GMLIB_PW`를 넣었는지 **이름과 길이만** 확인한다. 비어 있으면 멈추고 사용자에게 요청한다.

**Files:**
- Modify: `config/servers.yaml` (`library` 항목)
- Modify: `.env.example`, 로컬 `.env` (`GMLIB_ID`, `GMLIB_PW`, `PLAYWRIGHT_MCP_URL`)
- Modify: `docs/DEVELOPMENT.md` (Playwright MCP 실행 방법, 고정 버전)
- Create: `scripts/run_playwright_mcp.sh` (실행 명령 한 줄과 옵션)

**Interfaces:**
- Consumes: Task 1~6의 모든 `ServerConfig` 필드
- Produces: `library` 서버 항목. 테스트·문서가 이 id를 쓴다.

- [ ] **Step 1: Playwright MCP 버전 고정과 옵션 확인.** `npx -y @playwright/mcp@latest --help`로 현재 버전과 옵션을 확인하고 `scripts/run_playwright_mcp.sh`에 `@playwright/mcp@<확인한 버전>`을 고정한다. 확인할 옵션: `--port`, `--headless`, `--isolated`, 허용 도메인(`--allowed-origins` 등), `--secrets`. `--secrets`가 Hub의 자리표시자 방식과 겹치면 문서에 기록만 하고 Hub 방식을 쓴다(Task 3 완료).
Expected: `--port 8931 --headless --isolated`로 띄운 뒤 `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8931/mcp`가 400·405·406 같은 응답 코드를 돌려준다(연결 거부가 아님).

- [ ] **Step 2: `servers.yaml`에 `library` 추가 (1차, 안내 문구는 비워 둠)**

```yaml
  - id: library
    name: 광명시도서관 예약 (Playwright)
    url: "${PLAYWRIGHT_MCP_URL:-http://127.0.0.1:8931/mcp}"
    description: "광명시 하안도서관 책 예약: 도서관 사이트에 로그인해 소장 도서를 검색하고 예약한다(실제 예약이 실행됨)"
    keywords: [예약, 도서관, 하안도서관, 책]
    route_requires_keywords: [예약]
    auth: {type: none}
    timeout_s: 60
    session_mode: per_request
    max_steps: 20
    agent_timeout_s: 300
    repeat_call_guard: false
    gateway_passthrough: false
    requires_api_key: true
    max_result_chars: 12000
    secrets: {GMLIB_ID: "${GMLIB_ID}", GMLIB_PW: "${GMLIB_PW}"}
    tool_allowlist: [browser_navigate, browser_snapshot, browser_click, browser_type, browser_fill_form, browser_select_option, browser_wait_for, browser_press_key]
    tool_call_limits: {browser_click: 8, browser_navigate: 6}
```
`tool_allowlist`는 Step 1에서 확인한 실제 도구 이름으로 맞춘다.

- [ ] **Step 3: `.env.example`과 `.env` 갱신 후 이름 비교**
Run: `diff <(grep -oE '^[A-Z_]+=' .env.example | sort) <(grep -oE '^[A-Z_]+=' .env | sort)`
Expected: 출력 없음

- [ ] **Step 4: 사이트 탐색.** Hub를 띄우고 `POST /v1/query`에 `servers: ["library"]`로 "하안도서관에서 『불편한 편의점』 검색만 해줘" 같은 요청을 보낸다. 또는 짧은 Python 스크립트(scratchpad, `mcp` SDK)로 Playwright MCP에 직접 붙어 한 세션에서 navigate·snapshot을 해 본다. 확인해서 기록할 것:
  - 로그인 URL, 로그인 성공·실패 문구
  - 하안도서관으로 한정한 검색 URL(쿼리 파라미터)
  - 검색 결과의 소장 도서관, 대출 상태 표시
  - 예약 버튼 위치, 수령 도서관 선택 화면 유무, 완료·이미 예약·예약 불가·한도 초과 문구
  - 스냅샷에서 지울 반복 줄(메뉴·푸터)
  **이 단계에서 예약 버튼은 누르지 않는다.**

- [ ] **Step 5: `agent_hint`, `result_hints`, `result_drop_lines` 작성.** 사양 5.7과 8절 규칙 1~3을 Step 4에서 확인한 URL과 문구로 적는다. 반드시 들어갈 내용:
  - 아이디 칸은 `{{GMLIB_ID}}`, 비밀번호 칸은 `{{GMLIB_PW}}`로 입력한다. 로그인은 한 번만 시도한다.
  - 하안 한정 검색 URL로 바로 이동한다.
  - 판정 규칙: 판본은 예약 가능한 최신판, 권이 나뉘면 되묻기, 저자·출판사로 좁히기, 다른 분관만 있으면 알리기.
  - 질의에 예약 의도가 없으면 검색 결과만 답한다.
  - 완료 문구를 확인한 경우에만 "예약했습니다"라고 답한다.
  `result_hints`: 로그인 실패, 이미 예약, 예약 불가, 한도 초과 문구 각각에 "재시도하지 말고 그 사유로 답하라".

- [ ] **Step 6: 검색 경로 확인** (예약 없이). Step 4와 같은 조회 요청을 다시 보낸다.
Expected:
  - `done.finish_reason == "stop"`
  - 답에 하안도서관 소장 여부와 대출 상태가 들어 있다.
  - Hub 로그와 응답 JSON에 비밀번호 값이 없다(`grep -c`로 길이만 확인, 값 출력 금지).

- [ ] **Step 7: Commit** — `feat: Playwright MCP 기반 library 서버 등록과 하안도서관 안내`

---

### Task 8: 통합 테스트, 수동 예약 검증, 문서

**Files:**
- Modify: `tests/integration/test_live.py` (library 검색 테스트, 예약 없음)
- Modify: `docs/DEVELOPMENT.md` (진행 현황, 검증 기록 표)
- Modify: `docs/SECURITY.md` (쓰기 행동 서버, 비밀값 주입, API Key 필수, 직접 중계 차단)

- [ ] **Step 1: 통합 테스트 추가**

```python
@pytest.mark.integration
async def test_library_search_only_live():
    # servers=["library"], query="하안도서관에 『불편한 편의점』 있어?"
    # finish_reason == "stop", answer 에 "하안" 포함, tool_calls 에 browser_click 중 예약 관련 클릭 없음은
    # 자동 판정이 어려우므로: query 에 '예약' 이 없음을 전제로 answer 에 "예약했습니다" 가 없음을 확인
```
Run: `~/.local/bin/uv run pytest -m integration tests/integration/test_live.py -k library -v` (Playwright MCP와 Ollama 실행 상태)
Expected: PASS

- [ ] **Step 2: 수동 예약 검증 5건** (사용자와 함께, 책 목록은 사용자와 정한다). 외부 Agent 경로(`ask_public_data`)로 보낸다.

| 경우 | 건수 | 기대 |
|---|---|---|
| 하안 소장, 단일 일치 | 3 | 예약 성공을 사이트 "내 예약"에서 확인 |
| 같은 제목 후보 여럿 또는 상·하권 | 1 | 예약 없이 후보 목록이나 권 질문 |
| 없는 책 또는 다른 분관만 소장 | 1 | 예약 없이 "없음"이나 "○○도서관에 있음" |

공통 기대:
  - 요청 하나가 300초 안에 끝난다.
  - 로그·SSE·응답에 비밀번호가 없다.
  - 검증이 끝나면 예약 3건을 사이트에서 직접 취소한다.
  - 단일 일치 3건 중 성공이 2건 미만이면 결과를 기록하고 B안 재검토를 사용자에게 제안한다.

- [ ] **Step 3: 문서 갱신.** `docs/DEVELOPMENT.md`에 단계 수, 걸린 시간, 실패 원인과 조정한 설정을 적는다. `docs/SECURITY.md`에는 쓰기 행동 서버 절을 추가한다.

- [ ] **Step 4: 전체 테스트**
Run: `~/.local/bin/uv run pytest`
Expected: 모두 PASS

- [ ] **Step 5: Commit** — `docs: 도서관 예약 검증 기록과 보안 메모`. 이어서 push하고 `gh pr create`로 PR을 만든다(머지는 사용자 확인 후).
