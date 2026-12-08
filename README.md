# MCP Hub Agent

여러 원격 MCP 서버(법령, KOSIS, 열린국회 등)를 관리하고, 로컬 Qwen으로 질의를 처리해 **JSON 또는 SSE 스트리밍**으로 답하는 Python Agent입니다. Claude, Gemini, 모두의 AI 같은 외부 Agent가 HTTP API로 호출합니다.

```bash
uv sync && cp .env.example .env
uv run mcp-hub                      # http://127.0.0.1:8000/docs
```

문서:
- [docs/PLAN.md](docs/PLAN.md): 개발 계획과 아키텍처
- [docs/API.md](docs/API.md): API 명세와 외부 Agent 연동 방법
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): 설치, 실행, 테스트, MCP 서버 추가 방법, 진행 현황
