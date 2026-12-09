"""테스트용 가짜 LLM / MCP 서버."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from mcp_hub.connectors.client import MCPCallError, ToolInfo, ToolResult
from mcp_hub.llm.base import LLMResponse, TextDelta, ToolCall, Usage


class FakeLLM:
    """미리 정한 응답을 차례로 돌려준다. chat(json_mode) 는 라우터용."""

    def __init__(
        self,
        steps: list[LLMResponse],
        route_json: str = '{"servers": ["law"], "reason": "법령 질문"}',
        fix_json: str | list[str] | None = None,
    ):
        self.steps = list(steps)
        self.route_json = route_json
        # 답변 표기 교정(script_fix) 요청에 돌려줄 JSON. 목록이면 호출마다 차례로 쓴다
        self.fix_json = list(fix_json) if isinstance(fix_json, list) else fix_json
        self.stream_calls: list[dict[str, Any]] = []
        self.fix_calls: list[list[dict[str, Any]]] = []

    async def chat(self, messages, tools=None, json_mode=False) -> LLMResponse:
        if "replacements" in messages[0]["content"]:
            self.fix_calls.append(list(messages))
            reply = self.fix_json.pop(0) if isinstance(self.fix_json, list) else self.fix_json
            return LLMResponse(content=reply or '{"replacements": {}}', usage=Usage(30, 10))
        return LLMResponse(content=self.route_json, usage=Usage(10, 5))

    async def stream(self, messages, tools=None):
        self.stream_calls.append({"messages": list(messages), "tools": tools})
        resp = self.steps.pop(0)
        if resp.content:
            mid = len(resp.content) // 2
            for part in (resp.content[:mid], resp.content[mid:]):
                if part:
                    yield TextDelta(part)
        yield resp


def tool_step(name: str, args: dict[str, Any], call_id: str = "call_1", content: str = "") -> LLMResponse:
    return LLMResponse(content=content, tool_calls=[ToolCall(call_id, name, args)], usage=Usage(100, 20))


def text_step(text: str) -> LLMResponse:
    return LLMResponse(content=text, usage=Usage(200, 50))


class FakeMCPClient:
    def __init__(self, server_id: str, tools: dict[str, str], fail: bool = False, available: bool = True):
        self.id = server_id
        self._tools = tools  # name -> canned result text
        self.fail = fail
        self._available = available
        self.calls: list[tuple[str, dict]] = []  # call_tool 직접 호출(per_call)
        self.session_calls: list[tuple[str, dict]] = []  # open_session 으로 연 공유 세션 안의 호출
        self.opened = 0
        self.closed = 0
        self.session_delay = 0.0  # 공유 세션 호출 한 건이 걸리는 시간
        self.max_concurrent = 0  # 공유 세션 안에서 동시에 실행된 호출 수의 최댓값
        self._running = 0

    @property
    def direct_calls(self) -> int:
        return len(self.calls)

    @property
    def available(self) -> bool:
        return self._available

    async def list_tools(self) -> list[ToolInfo]:
        if self.fail:
            raise MCPCallError("connection refused")
        return [ToolInfo(n, f"{n} 도구", {"type": "object", "properties": {"query": {"type": "string"}}}) for n in self._tools]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, arguments))
        if self.fail:
            raise MCPCallError("connection refused")
        return ToolResult(text=self._tools[name])

    @asynccontextmanager
    async def open_session(self):
        self.opened += 1
        client = self

        class _Session:
            async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
                client.session_calls.append((name, arguments))
                client._running += 1
                client.max_concurrent = max(client.max_concurrent, client._running)
                try:
                    if client.session_delay:
                        await asyncio.sleep(client.session_delay)
                finally:
                    client._running -= 1
                if client.fail:
                    raise MCPCallError("connection refused")
                return ToolResult(text=client._tools[name])

        try:
            yield _Session()
        finally:
            self.closed += 1
