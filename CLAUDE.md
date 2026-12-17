# CLAUDE.md

이 저장소는 MCP Hub Agent입니다. 여러 원격 MCP 서버(법령, KOSIS, 열린국회)를 LLM(OpenRouter의 Solar mini 4.5)으로 조합해 JSON 또는 SSE로 답하는 Python FastAPI 서비스이며, 외부 Agent(Claude, Gemini, 모두의 AI 등)가 HTTP로 호출합니다.

## 명령어
시스템 Python은 3.9라서 쓸 수 없습니다. 항상 uv(Python 3.12)를 씁니다. uv가 PATH에 없을 수 있으니 `~/.local/bin/uv`로 부릅니다.

```bash
~/.local/bin/uv sync                          # 의존성 설치
~/.local/bin/uv run mcp-hub                   # 서버 실행 (127.0.0.1:8000, /docs)
~/.local/bin/uv run pytest                    # 단위 테스트 (네트워크 불필요)
~/.local/bin/uv run pytest -m integration     # 실서버: law·kosis·bill MCP + LLM(OpenRouter)
```

- LLM은 OpenRouter(`https://openrouter.ai/api/v1`, 모델 `upstage/solar-mini-4-5`, 유료·저가)입니다. 키는 `.env`의 `LLM_API_KEY`입니다. 호출마다 요금이 나가므로 같은 질의를 불필요하게 반복하지 않습니다.
- Qwen4(`qwen/qwen4-35b-a3b`)는 시험·비교용으로만 씁니다. `.env`와 `.env.example`에 주석 줄로 남아 있고, `LLM_MODEL` 한 줄만 바꾸면 됩니다. Qwen4 답변에 중국어가 섞이던 문제의 후처리(`ANSWER_SCRIPT_FIX`)는 제거했습니다(검증 기록 13차). 두 모델 비교는 `docs/DEVELOPMENT.md` 검증 기록 13차에 있습니다.
- 로컬 Ollama(`http://localhost:11434/v1`, `qwen4:35b-a3b`)로 되돌리려면 `.env`의 `LLM_BASE_URL`·`LLM_MODEL`·`LLM_API_KEY` 세 줄만 바꿉니다(`.env.example` 주석). 코드 기본값(`settings.py`)은 키 없이 도는 Ollama입니다.
- Ollama를 쓸 때 응답하지 않으면 사용자에게 재시작을 요청합니다. 임의로 종료하지 않습니다.

## 구조
```
src/mcp_hub/
  connectors/  registry(servers.yaml) · client(MCP Streamable HTTP) · catalog · auth_providers · resilience
  llm/         openai_compat(Qwen) · textproc(<think>/<tool_call> 보정)
  agent/       orchestrator(루프) · router(서버 선택) · executor · prompts · events
  api/         routes_query(JSON/SSE) · routes_tools · routes_admin · deps(인증)
  output/      aggregator(JSON) · sse
  hub.py       구성요소 묶음, reload
  gateway.py   MCP 게이트웨이: Hub 자체를 MCP 서버로 노출 (/mcp, ask_public_data + {server}__{tool} 중계)
```

- 외부 진입점은 REST(`/v1/query` 등)와 MCP 게이트웨이(`/mcp`) 두 가지이고, 둘 다 같은 Hub/Orchestrator를 씁니다. 인증도 같은 Hub API Key입니다.
- 처리 흐름: Orchestrator가 `AgentEvent` 스트림을 냅니다. SSE는 이 스트림을 그대로 보내고, JSON은 `done` 이벤트를 집계해 만듭니다. 두 응답 방식의 로직이 따로 갈라지지 않게 유지합니다.
- 상세 설계는 `docs/PLAN.md`, API 계약은 `docs/API.md`, 설치·운영·진행 현황은 `docs/DEVELOPMENT.md`, 보안 포인트는 `docs/SECURITY.md`에 있습니다.

## 작업 규칙
- 기획·계획·개발 문서는 `docs/`에 둡니다. 기능을 추가하거나 검증하면 `docs/DEVELOPMENT.md`의 진행 현황과 검증 기록을 갱신합니다.
- **MCP 서버 추가는 코드 수정 없이 `config/servers.yaml`에** 합니다(id, url, description, keywords, auth, agent_hint). 비밀값은 `${VAR}`로 참조하고 실제 값은 `.env`에 둡니다.
- 서버별 검색 요령은 프롬프트 코드에 하드코딩하지 않고 `servers.yaml`에 적습니다.
  - `agent_hint`: 시스템 프롬프트에 들어가는 안내
  - `result_hints`: 특정 도구 결과 바로 뒤에 붙는 안내. 작은 모델에는 이쪽이 더 효과적입니다
  - `heavy_tools` / `heavy_tool_keywords`: 느린 도구를 키워드가 있는 질의에서만 노출
  - `result_drop_fields`: JSON 결과에서 답에 쓰지 않는 필드를 지우고 압축(잘림 방지). 다른 도구가 쓰는 필드는 넣지 않습니다
  - `tool_call_limits`: 한 요청에서 도구별 최대 호출 횟수. 안내로 막히지 않는 반복 호출의 안전장치
- API 응답 형식(`schemas.py`, SSE 이벤트)을 바꾸면 외부 Agent 계약이 바뀝니다. `docs/API.md`도 함께 고칩니다.
- 기능을 바꾸면 단위 테스트(`tests/unit`, 가짜 LLM/MCP는 `tests/fakes.py`)를 추가하고 `uv run pytest`를 통과시킵니다. 단위 테스트는 `tests/conftest.py`가 설정용 환경변수를 지워 실제 `.env`와 격리합니다. 테스트에서는 `Settings(_env_file=None, ...)`로 설정을 직접 만듭니다.

## 브랜치와 머지
- `main`에 직접 커밋하거나 push하지 않습니다. 작업마다 `main`에서 브랜치를 만들고(`feat/…`, `fix/…`, `docs/…`, `chore/…`), push한 뒤 `gh pr create`로 PR을 만들어 머지합니다.
- `.githooks/`의 pre-commit·pre-push 훅이 `main` 커밋과 원격 `main` push를 막습니다. 클론마다 한 번 `git config core.hooksPath .githooks`를 실행해야 켜집니다.
- 훅을 `--no-verify`로 우회하지 않습니다. PR 머지는 사용자가 확인한 뒤에만 합니다.
- GitHub `main` 브랜치 보호 규칙도 켜져 있습니다: PR 필수(승인 0명), 관리자 포함 적용, 강제 push·삭제 금지. 로컬 훅은 push 전에 미리 알려 주는 역할입니다.

## 비밀값
- `.env`(LLM_API_KEY, LAW_OC, BILL_MCP_TOKEN, BILL_MCP_URL, HUB_API_KEYS)는 커밋하지 않습니다(`.gitignore` 처리됨).
- `BILL_MCP_URL`은 경로에 연결 토큰이 들어 있는 개인 링크입니다. 로그·출력·테스트 코드·커밋에 실제 값이나 그 일부를 남기지 않습니다. 테스트에는 가짜 값을 씁니다.
- 로그는 `main.RedactSecrets`가 URL 경로 속 긴 토큰을 가리고, httpx 계열 로그는 WARNING으로 올려 둡니다. 이 설정을 풀지 않습니다.
- `.env` 값을 확인할 때는 값 자체를 출력하지 말고 설정 여부와 길이만 봅니다.
- 새 설정(`settings.py` 필드나 `servers.yaml`의 `${VAR}`)을 추가하면 `.env.example`(설명 주석과 자리표시자)과 로컬 `.env`(기본값)를 **함께** 갱신합니다. 두 파일의 변수 이름 목록이 일치하는지 값은 출력하지 말고 이름만 비교해 확인합니다.

## 알려진 동작과 주의점
- **생각(reasoning) 모드**: 기본값은 `LLM_REASONING_EFFORT=none`입니다. 켜면 생성이 끝없이 길어져 Ollama가 멈춘 적이 있습니다(OpenRouter에서는 멈추는 대신 토큰 요금이 늘어납니다). `LLM_MAX_TOKENS`(4096) 상한과 스트리밍 중 시간 제한(`AGENT_TIMEOUT_S`, 마무리 답변 90초)을 없애지 않습니다.
- **열린국회(bill)**: Bearer 토큰은 401로 거부됩니다. "호환용 개인 링크"(`BILL_MCP_URL`)로만 연결됩니다. `explore_issue`와 `start_research`는 1분 넘게 걸릴 수 있습니다.
- **법령(law)**: `LAW_OC`는 URL 쿼리(`https://mcp.gomdori.app/law?oc=${LAW_OC}`)로 보냅니다. 키가 없거나 잘못돼도 서버가 똑같이 응답하므로, 실제로 적용되는지는 결과로 확인할 수 없습니다. 키가 URL에 들어가므로 `/v1/servers` 응답과 로그에서는 쿼리를 가립니다.
- **MCP 연결 방식**: 호출마다 새로 연결하고 initialize 합니다. 도구 목록은 TTL로 캐시합니다.
