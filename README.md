# MCP Hub Agent

여러 원격 MCP 서버(법령, 국가통계, 열린국회)를 LLM(OpenRouter의 Solar mini 4.5, Qwen4나 로컬 Ollama로도 가능)으로 조합해 질문에 답하는 Python 서비스입니다. Claude, Gemini, 모두의 AI 같은 외부 Agent가 두 가지 방식으로 호출합니다.

- **MCP 서버로 등록**: `http://<주소>:8000/mcp`
- **REST API**: `POST /v1/query`, 응답은 JSON 또는 SSE 스트리밍

```
외부 Agent ──(MCP /mcp 또는 REST /v1/query)──▶ MCP Hub Agent ──▶ LLM (OpenRouter Solar mini 4.5)
                                                    │
                                                    ├──▶ law   (법령)
                                                    ├──▶ kosis (국가통계)
                                                    └──▶ bill  (열린국회)
```

이 문서만 따라 하면 설치부터 첫 질문까지 해 볼 수 있습니다. 자세한 내용은 맨 아래 [더 읽을 문서](#8-더-읽을-문서)를 보세요.

---

## 1. LLM 준비 (OpenRouter 또는 로컬 Ollama)

Hub는 OpenAI 호환 API로 LLM을 부릅니다. 기본은 OpenRouter의 `upstage/solar-mini-4-5`(Solar mini 4.5)이며, 설치할 것이 없습니다. `qwen/qwen4-35b-a3b`는 시험용으로 `.env.example`에 주석 줄로 있습니다. 쓸 때는 `LLM_MODEL` 한 줄만 바꿉니다. 두 모델 비교는 [DEVELOPMENT.md](docs/DEVELOPMENT.md) 검증 기록 13차를 보세요.

1. https://openrouter.ai/keys 에서 키를 발급합니다. 키에 사용 한도를 걸어 두기를 권합니다.
2. 다음 절에서 만드는 `.env`의 `LLM_API_KEY`에 키를 넣습니다. `LLM_BASE_URL`·`LLM_MODEL`은 `.env.example` 값 그대로 둡니다.

- 유료 모델입니다. 질문 하나에 약 $0.001이 듭니다(2026-12-17 기준).
- 질문 원문과 MCP 도구 결과가 OpenRouter로 갑니다. 민감한 내용은 질문에 넣지 않습니다([SECURITY.md](docs/SECURITY.md) 4절).
- 키는 비밀값입니다. 커밋하거나 공유하지 않습니다.

### 로컬 Ollama로 돌리기 (선택)

질문을 밖으로 보내지 않으려면 로컬 Ollama를 씁니다. `.env`의 세 줄을 `.env.example` 주석대로 `LLM_BASE_URL=http://localhost:11434/v1`, `LLM_MODEL=qwen4:35b-a3b`, `LLM_API_KEY=ollama`로 바꿉니다. 모델은 내려받는 용량이 약 35GB이고, 메모리에 올리면 약 23GiB를 씁니다.

```bash
# 1) Ollama 설치 (macOS). 또는 https://ollama.com 에서 앱을 내려받아 설치
brew install ollama

# 2) Ollama 실행 (앱으로 설치했다면 앱을 켜 두면 됩니다)
ollama serve

# 3) 모델 내려받기 (다른 터미널에서, 최초 1회. 용량이 커서 시간이 걸립니다)
ollama pull qwen4:35b-a3b

# 4) 확인: 모델 목록에 qwen4:35b-a3b 가 보이면 준비 완료
ollama list
curl -s http://localhost:11434/v1/models
```

- 다른 모델을 쓰려면 `.env`에서 `LLM_MODEL`을 바꿉니다. Ollama가 아닌 OpenAI 호환 서버라면 `LLM_BASE_URL`도 바꿉니다.
- `LLM_REASONING_EFFORT=none`(생각 모드 끔)은 그대로 두세요. 켜면 생성이 끝없이 길어져 Ollama가 멈춘 적이 있습니다.
- Ollama가 응답하지 않으면 Ollama를 다시 시작합니다.

#### Ollama 상태 확인과 로그

```bash
# 지금 메모리에 올라가 있는 모델 (이름, 크기, CPU/GPU, 언제 내려가는지)
ollama ps

# Ollama 서버 로그를 실시간으로 보기 (macOS 앱으로 실행한 경우. Ctrl+C 로 종료)
tail -f ~/.ollama/logs/server.log
```

- `ollama ps`가 비어 있으면 아직 모델이 올라가지 않은 것입니다. Hub에 첫 질문이 들어오면 그때 올라가며, 이 때문에 첫 질문은 조금 더 걸립니다. 한동안 요청이 없으면 다시 내려갑니다.
- 질문이 오래 걸리거나 응답이 없을 때 로그를 보면 요청이 Ollama까지 왔는지(`POST "/v1/chat/completions"` 줄), 모델을 올리는 중인지, 오류가 났는지 알 수 있습니다.
- 터미널에서 `ollama serve`로 직접 실행했다면 로그는 그 터미널 창에 나옵니다.

## 2. Hub 설치와 실행

Python 3.11 이상이 필요합니다. 패키지 관리는 [uv](https://docs.astral.sh/uv/)를 씁니다.

```bash
# uv 설치 (최초 1회). 설치 후 새 터미널을 열거나 ~/.local/bin 을 PATH 에 넣습니다
curl -LsSf https://astral.sh/uv/install.sh | sh

cd _mcp-hub-agent
uv python install 3.12
uv sync                      # .venv 생성 + 의존성 설치
cp .env.example .env         # 설정 파일 만들기
```

`.env`에서 확인할 항목은 다음과 같습니다. 나머지는 기본값으로 두면 됩니다.

| 변수 | 설명 |
|---|---|
| `LLM_API_KEY` | OpenRouter 키입니다([1절](#1-llm-준비-openrouter-또는-로컬-ollama)). 로컬 Ollama를 쓰면 `ollama` |
| `HUB_API_KEYS` | 외부 Agent가 쓸 API Key. `이름:키,이름:키` 형식입니다. 혼자 테스트할 때는 견본 값(`claude:change-me-claude` 등)을 그대로 써도 됩니다. 다른 PC에 공개할 때는 반드시 무작위 키로 바꿉니다(`python3 -c "import secrets; print('hub_' + secrets.token_urlsafe(24))"`) |
| `HUB_HOST` | `127.0.0.1`이면 이 PC에서만, `0.0.0.0`이면 내부망의 다른 PC에서도 접속할 수 있습니다 |
| `HUB_AUTH_ENABLED` | `false`이면 키 없이 접속할 수 있습니다. 신뢰할 수 있는 내부망 테스트에서만 씁니다 |
| `BILL_MCP_URL` | 열린국회(bill) 서버의 개인 링크입니다. 비워 두면 bill 서버만 꺼지고 나머지는 동작합니다. 발급 방법은 [5절](#5-연결된-mcp-서버) |
| `LAW_OC` | 국가법령정보 OC 키입니다(선택). 비워 둬도 법령 서버는 동작합니다 |

> `.env`에는 비밀값(`LLM_API_KEY` 등)이 들어가므로 커밋하지 않습니다(`.gitignore` 처리됨). `BILL_MCP_URL`은 개인 토큰이 담긴 링크라 다른 사람과 공유하지 말고 각자 발급합니다.

서버를 실행하고 확인합니다.

```bash
uv run mcp-hub
# → http://127.0.0.1:8000 (Swagger UI: http://127.0.0.1:8000/docs)

# 다른 터미널에서 확인
curl -s http://127.0.0.1:8000/healthz      # {"status":"ok"}
curl -s http://127.0.0.1:8000/v1/servers -H "Authorization: Bearer change-me-claude"
```

`/v1/servers`에서 각 서버의 `status`가 `healthy`이면 정상입니다. `BILL_MCP_URL`을 비워 뒀다면 bill은 `missing_credentials`로 나옵니다.

단위 테스트는 네트워크 없이 돌아갑니다: `uv run pytest`

## 3. MCP 서버로 등록하기

Hub 자체가 MCP 서버(Streamable HTTP)로 동작합니다. MCP를 지원하는 클라이언트에 아래 주소를 등록하면 별도 코드 없이 쓸 수 있습니다.

- 주소: `http://127.0.0.1:8000/mcp` (다른 PC에서는 `http://<Hub PC IP>:8000/mcp`)
- 인증: `Authorization: Bearer <HUB_API_KEY>` 헤더. `HUB_AUTH_ENABLED=false`이면 헤더를 빼도 됩니다.
- 노출되는 도구:
  - `ask_public_data(query, servers?, mode?)`: Hub의 LLM이 서버 선택, 도구 호출, 답변 작성까지 처리합니다. 보통은 이것만 쓰면 됩니다.
  - `{server}__{tool}`: 연결된 MCP 서버의 원본 도구를 그대로 중계합니다(예: `law__search_law`). 외부 Agent가 직접 도구를 고르고 싶을 때 씁니다.

**Claude Code**
```bash
claude mcp add --transport http MCP-HUB-AGENT http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer <HUB_API_KEY>"
```

**Gemini CLI** (`~/.gemini/settings.json`)
```json
{
  "mcpServers": {
    "MCP-HUB-AGENT": {
      "httpUrl": "http://127.0.0.1:8000/mcp",
      "headers": { "Authorization": "Bearer <HUB_API_KEY>" },
      "timeout": 400000
    }
  }
}
```

**Claude Desktop** (`claude_desktop_config.json`). 설정 파일로는 stdio 서버만 등록되므로 `mcp-remote` 브리지를 씁니다(Node.js 필요).
```json
{
  "mcpServers": {
    "MCP-HUB-AGENT": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8000/mcp", "--allow-http",
               "--header", "Authorization:Bearer ${HUB_API_KEY}"],
      "env": { "HUB_API_KEY": "<HUB_API_KEY>" }
    }
  }
}
```

등록한 뒤 클라이언트에서 "MCP-HUB-AGENT로 근로기준법 제60조 요약해줘"처럼 물어보면 됩니다.

주의할 점:
- `ask_public_data`는 수십 초에서 몇 분이 걸릴 수 있습니다. 클라이언트의 도구 호출 타임아웃을 넉넉히 잡으세요.
- **다른 PC에서 접속하려면** Hub PC의 `.env`에서 `HUB_HOST=0.0.0.0`으로 바꾸고 서버를 다시 시작합니다. Hub PC의 IP는 macOS에서 `ipconfig getifaddr en0`로 확인합니다. 다른 PC에서 `curl http://<Hub PC IP>:8000/healthz`가 응답하면 연결할 수 있습니다.
- 통신은 암호화되지 않은 HTTP입니다. 신뢰할 수 있는 내부망에서만 쓰세요.
- Claude Desktop 설정 화면의 "커스텀 커넥터"는 Anthropic 클라우드에서 접속하는 방식이라 내부망 주소에는 닿지 않습니다.

## 4. REST API 사용법

API 전체 명세는 [docs/API.md](docs/API.md)에 있습니다.

### Swagger UI로 브라우저에서 호출해 보기

서버를 실행하면 브라우저에서 바로 API를 호출해 볼 수 있습니다. curl 없이 테스트하기에 가장 쉬운 방법입니다.

| 주소 | 내용 |
|---|---|
| http://127.0.0.1:8000/docs | Swagger UI. 요청을 직접 보내 볼 수 있습니다 |
| http://127.0.0.1:8000/redoc | ReDoc. 읽기 전용 문서입니다 |
| http://127.0.0.1:8000/openapi.json | OpenAPI 스펙. 외부 Agent에 function(tool)으로 등록할 때 씁니다 |

![Swagger UI: admin, query, servers & tools 엔드포인트 목록](docs/images/swagger-ui.png)

1. 오른쪽 위 **Authorize** 버튼을 누르고 `HUB_API_KEYS`의 키(예: `change-me-claude`)를 입력합니다. `Bearer `는 붙이지 않습니다. `HUB_AUTH_ENABLED=false`이면 이 단계는 건너뜁니다.
2. `POST /v1/query`를 펼치고 **Try it out**을 누릅니다.
3. 요청 본문을 `{"query": "근로기준법 제60조 연차휴가 내용 알려줘"}`로 바꾸고 **Execute**를 누릅니다.

Swagger UI는 SSE 스트리밍을 조각조각 보여 주지 못합니다. 그래서 여기서는 `stream: false`로 호출하고, 스트리밍은 아래 curl 예시로 확인하세요. 다른 PC에서 열 때는 `127.0.0.1` 대신 Hub PC의 IP를 씁니다.

### curl로 자연어 질문하기: `POST /v1/query`

```bash
# JSON 응답: 처리가 끝나면 한 번에 받습니다
curl -s http://127.0.0.1:8000/v1/query \
  -H "Authorization: Bearer change-me-claude" -H "Content-Type: application/json" \
  -d '{"query":"근로기준법 제60조 연차휴가 내용 알려줘"}'

# SSE 스트리밍: 진행 상황과 답변을 조각으로 받습니다
curl -N http://127.0.0.1:8000/v1/query \
  -H "Authorization: Bearer change-me-claude" -H "Content-Type: application/json" \
  -d '{"query":"최근 5년 합계출산율 추이","stream":true}'
```

주요 요청 필드:

| 필드 | 설명 |
|---|---|
| `query` | 질문 (필수) |
| `stream` | `false`(기본)이면 JSON, `true`이면 SSE |
| `servers` | 쓸 서버를 지정합니다(예: `["law"]`). 생략하면 LLM이 고릅니다 |
| `mode` | `answer`(기본)이면 답변까지, `tools_only`이면 도구 결과만 돌려줍니다 |
| `session_id` | 같은 값을 보내면 이전 문답을 이어서 처리합니다 |

JSON 응답에서 주로 보는 필드는 `answer`(답변), `routed_servers`(선택된 서버), `tool_calls`(호출한 도구와 소요 시간), `sources`(근거), `finish_reason`(`stop`이면 정상, `max_steps`나 `timeout`이면 반복·도구 호출·시간 한도에 걸려 중간 결과로 답함)입니다.

SSE는 `start` → `route` → `tool_call`/`tool_result` → `token` … → `done` 순서로 이벤트가 옵니다. 최종 답변은 `done` 이벤트의 `answer`를 기준으로 삼습니다. `answer_reset`이 오면 그때까지 받은 `token`을 지웁니다.

### 그 밖의 엔드포인트

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/v1/servers` | 서버 목록과 상태 |
| GET | `/v1/tools?server=law` | 도구 목록(이름, 설명, 입력 스키마) |
| POST | `/v1/tools/call` | LLM 없이 MCP 도구를 직접 호출. 본문은 `{"server", "tool", "arguments"}` |
| POST | `/v1/admin/servers/reload` | `config/servers.yaml`을 다시 읽어 서버 재시작 없이 반영 |
| GET | `/healthz`, `/readyz` | 생존·준비 확인(인증 없음) |

## 5. 연결된 MCP 서버

서버 목록은 `config/servers.yaml`에서 관리합니다. 새 서버는 코드 수정 없이 이 파일에 항목을 추가하고 `POST /v1/admin/servers/reload`를 부르면 반영됩니다([docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) 4절).

| id | 이름 | 다루는 데이터 | 인증 |
|---|---|---|---|
| `law` | Korean Law MCP (`mcp.gomdori.app/law`) | 법령·시행령·조례·행정규칙 검색과 조문 본문, 판례·해석례, 신구조문 대비, 벌칙·과태료, 생활법령 해설 | 없음. `LAW_OC`는 선택이며 URL 쿼리로 보냅니다 |
| `kosis` | 국가통계포털 KOSIS (`kosismcp2026.vercel.app`) | 인구·가구·고용·실업률·물가·소득·GDP 등 국가승인통계, 시계열, 시도·시군구별 지표 | 없음 |
| `bill` | 열린국회정보 (`korean-bill-debate-mcp.vercel.app`) | 의안(법률안) 발의·심사·처리 현황, 국회의원 정보, 본회의·위원회 회의록과 토론 | 개인 링크 `BILL_MCP_URL` 필요 |

- **bill 개인 링크 발급**: https://korean-bill-debate-mcp.vercel.app 에서 열린국회 API 키를 입력하고 "호환용 링크 만들기"로 만든 URL을 `.env`의 `BILL_MCP_URL`에 넣습니다. Bearer 토큰 방식은 401로 거부되므로 이 링크로만 연결됩니다.
- bill의 `explore_issue`, `start_research`는 1분 넘게 걸리는 조사 도구입니다. 그래서 질문에 "논의", "토론", "쟁점", "심사" 같은 단어가 있을 때만 LLM에게 보여 줍니다.
- 서버 3개를 모두 쓰는 복합 질문은 단계 한도나 시간 제한에 걸리기 쉽고, 실행할 때마다 결과가 조금씩 다를 수 있습니다.

## 6. 테스트용 질문

서버별, 서버 조합별 예시 질문은 **[docs/QUESTIONS.md](docs/QUESTIONS.md)** 에 정리돼 있습니다. 처음에는 서버 하나짜리 질문으로 동작을 확인하고, 그다음 2개, 3개 조합으로 넘어가길 권합니다.

빠르게 해 보기:
- 법령: `근로기준법 제60조 연차휴가 규정을 요약해줘`
- 통계: `최근 5년 우리나라 합계출산율 추이를 알려줘`
- 국회: `이번 국회에서 발의된 저출산 관련 법률안 목록을 보여줘`

## 7. 함께 작업하는 방법 (브랜치와 PR)

`main`에는 직접 커밋하거나 push하지 않습니다. 작업 브랜치를 만들고 PR로 머지합니다.

```bash
# 클론한 뒤 한 번: main 직접 커밋·push 를 막는 훅 켜기
git config core.hooksPath .githooks

# 작업할 때마다
git switch main && git pull
git switch -c feat/<작업이름>        # fix/…, docs/…, chore/… 도 씁니다
# … 수정, 테스트(uv run pytest) …
git commit -m "변경 내용"
git push -u origin feat/<작업이름>
gh pr create --fill                   # GitHub 웹에서 PR을 만들어도 됩니다
# 리뷰 후 GitHub에서 머지 → 로컬 정리
git switch main && git pull && git branch -d feat/<작업이름>
```

훅을 켜면 `main`에서 커밋하거나 원격 `main`으로 push할 때 안내 메시지와 함께 막힙니다. GitHub에도 `main` 브랜치 보호 규칙이 걸려 있어(PR 필수, 강제 push·삭제 금지, 관리자 포함), 훅을 켜지 않아도 원격 `main`으로 직접 push하면 GitHub가 거부합니다.

## 8. 더 읽을 문서

- [docs/API.md](docs/API.md): API 명세 전체, SSE 이벤트, MCP 게이트웨이, 외부 Agent별 연동 요령
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): 개발 환경, 테스트, MCP 서버 추가 방법, 코드 구조, 진행 현황과 검증 기록
- [docs/PLAN.md](docs/PLAN.md): 개발 계획과 아키텍처
- [docs/QUESTIONS.md](docs/QUESTIONS.md): 테스트용 예시 질문
- [docs/SECURITY.md](docs/SECURITY.md): 보안 메모. 비밀값, 인증, 외부로 나가는 데이터, 설정을 풀기 전에 읽을 것
