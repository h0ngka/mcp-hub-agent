"""MCP 게이트웨이: Hub 자체를 MCP 서버(Streamable HTTP, POST /mcp)로 노출한다.

외부 MCP 클라이언트(Claude Desktop/Code, Gemini CLI 등)가 Hub 를 커넥터로 바로 등록할 수 있다.
노출하는 도구 (설정으로 각각 끌 수 있음):
- ask_public_data: Hub 의 Qwen Agent 가 서버 선택·도구 호출·답변 작성까지 처리 (/v1/query 와 같음)
- {server}__{tool}: 등록된 MCP 서버들의 원본 도구를 그대로 중계 (외부 Agent 가 직접 고름)
"""

from __future__ import annotations

import json
import logging
import secrets
from typing import Any, Callable

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.lowlevel.server import request_ctx
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from . import __version__
from .connectors.catalog import clean_schema, split_qualified
from .connectors.client import MCPCallError
from .output.aggregator import aggregate
from .schemas import QueryRequest

log = logging.getLogger(__name__)

ASK_TOOL = "ask_public_data"
ASK_DESCRIPTION = (
    "대한민국 공공데이터 조회(법령·판례, 국가통계 KOSIS, 국회 의안·회의록)와 "
    "도서관 책 예약(실제 예약이 실행됨)에 대한 자연어 요청을 처리한다. "
    "Hub 의 Agent 가 알맞은 서버를 고르고 도구를 호출해 근거와 함께 답변을 만든다. "
    "여러 단계 조사가 필요하면 수십 초~수 분 걸릴 수 있다. 원본 도구를 직접 쓰려면 {server}__{tool} 도구를 사용하라."
)
ASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "자연어 질문"},
        "servers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "사용할 서버 id (예: law, kosis, bill, library). 생략하면 자동 선택",
        },
        "mode": {
            "type": "string",
            "enum": ["answer", "tools_only"],
            "description": "answer: 답변 생성(기본) / tools_only: 답변 없이 도구 결과만",
        },
    },
    "required": ["query"],
}

GATEWAY_INSTRUCTIONS = (
    "MCP Hub Agent: 대한민국 공공데이터 MCP 서버(법령, KOSIS 통계, 열린국회)를 한곳에서 제공한다. "
    "간단히 질문하려면 ask_public_data 를, 직접 조사하려면 {server}__{tool} 원본 도구를 쓴다. "
    "원본 도구 이름의 접두어가 서버 id 다. 도서관 예약 등 직접 중계하지 않는 서버는 ask_public_data 로만 쓴다."
)


def _format_answer(resp: Any) -> str:
    lines = [resp.answer or "(답변 없음)"]
    if resp.sources:
        lines.append("\n[근거 도구 호출]")
        for s in resp.sources:
            lines.append(f"- {s.server}.{s.tool} {json.dumps(s.arguments, ensure_ascii=False)}")
    if resp.errors:
        lines.append("\n[오류]")
        lines += [f"- {e.server or 'hub'}: {e.message}" for e in resp.errors]
    if resp.finish_reason != "stop":
        lines.append(f"\n(종료 사유: {resp.finish_reason})")
    return "\n".join(lines)


def build_mcp_server(get_hub: Callable[[], Any], expose_ask: bool = True, expose_tools: bool = True) -> Server:
    server: Server = Server("mcp-hub-agent", version=__version__, instructions=GATEWAY_INSTRUCTIONS)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        hub = get_hub()
        tools: list[types.Tool] = []
        if expose_ask:
            tools.append(types.Tool(name=ASK_TOOL, description=ASK_DESCRIPTION, inputSchema=ASK_SCHEMA))
        if expose_tools:
            names = {s.id: s.name for s in hub.available_servers() if s.gateway_passthrough}
            entries, _errors = await hub.get_tools(list(names))
            for e in entries:
                tools.append(
                    types.Tool(
                        name=e.qualified_name,
                        description=f"[{names.get(e.server_id, e.server_id)}] {e.description}".strip(),
                        inputSchema=clean_schema(e.input_schema),
                    )
                )
        return tools

    async def _progress(message: str, step: int) -> None:
        """클라이언트가 progressToken 을 보냈으면 진행 상황을 알린다 (긴 Agent 실행 중 타임아웃 방지)."""
        try:
            ctx = request_ctx.get()
        except LookupError:
            return
        token = ctx.meta.progressToken if ctx.meta else None
        if token is not None:
            # related_request_id 가 있어야 stateless 모드에서 이 요청의 응답 스트림으로 전달된다
            await ctx.session.send_progress_notification(
                token, float(step), message=message, related_request_id=str(ctx.request_id)
            )

    async def _ask(arguments: dict[str, Any]) -> types.CallToolResult:
        hub = get_hub()
        req = QueryRequest(
            query=str(arguments.get("query", "")),
            servers=arguments.get("servers") or None,
            mode=arguments.get("mode") or "answer",
        )
        step = 0

        async def events():
            nonlocal step
            async for ev in hub.orchestrator.run(req):
                if ev.type in ("route", "tool_call", "tool_result"):
                    step += 1
                    detail = ev.data.get("servers") or ev.data.get("name") or f"{ev.data.get('server')}.{ev.data.get('tool')}"
                    await _progress(f"{ev.type}: {detail}", step)
                yield ev

        resp = await aggregate(events())
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=_format_answer(resp))],
            structuredContent=resp.model_dump(),
            isError=resp.finish_reason == "error",
        )

    async def _relay(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        hub = get_hub()

        def error(msg: str) -> types.CallToolResult:
            return types.CallToolResult(content=[types.TextContent(type="text", text=msg)], isError=True)

        try:
            server_id, tool = split_qualified(name)
        except ValueError:
            return error(f"알 수 없는 도구: {name}")
        client = hub.clients.get(server_id)
        if client is None:
            return error(f"알 수 없는 서버: {server_id}")
        if not client.config.gateway_passthrough:
            return error(f"서버 {server_id} 의 도구는 직접 호출할 수 없습니다. ask_public_data 로 요청하세요")
        if not client.available:
            return error(f"서버 {server_id} 를 현재 사용할 수 없습니다 ({client.health.status})")
        try:
            result = await client.call_tool(tool, arguments)
        except MCPCallError as exc:
            return error(f"도구 호출 실패: {exc}")
        structured = result.structured if isinstance(result.structured, dict) else None
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=result.text)],
            structuredContent=structured,
            isError=result.is_error,
        )

    # 입력 검증은 원격 MCP 서버가 하므로 여기서는 끈다 (스키마 정리 과정의 차이로 오검증하지 않도록)
    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        if name == ASK_TOOL:
            if not expose_ask:
                return types.CallToolResult(content=[types.TextContent(type="text", text="ask_public_data 비활성")], isError=True)
            return await _ask(arguments)
        if not expose_tools:
            return types.CallToolResult(content=[types.TextContent(type="text", text=f"알 수 없는 도구: {name}")], isError=True)
        return await _relay(name, arguments)

    return server


class MCPGatewayASGI:
    """POST/GET/DELETE /mcp 를 MCP Streamable HTTP 세션 매니저로 넘긴다. Hub API Key 로 인증한다."""

    def __init__(self, manager: StreamableHTTPSessionManager, get_api_keys: Callable[[], dict[str, str]]):
        self.manager = manager
        self.get_api_keys = get_api_keys

    def _authorized(self, scope: Scope) -> bool:
        keys = self.get_api_keys()
        if not keys:
            return True
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else headers.get("x-api-key")
        return bool(token) and any(secrets.compare_digest(token, k) for k in keys)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._authorized(scope):
            resp = JSONResponse({"detail": "invalid or missing API key"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await resp(scope, receive, send)
            return
        await self.manager.handle_request(scope, receive, send)


def create_gateway(get_hub, get_api_keys, expose_ask: bool, expose_tools: bool) -> tuple[StreamableHTTPSessionManager, MCPGatewayASGI]:
    server = build_mcp_server(get_hub, expose_ask=expose_ask, expose_tools=expose_tools)
    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=False)
    return manager, MCPGatewayASGI(manager, get_api_keys)
