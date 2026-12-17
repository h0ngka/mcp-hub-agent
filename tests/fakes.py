"""테스트용 가짜 LLM / MCP 서버."""

from __future__ import annotations

from typing import Any

from mcp_hub.connectors.client import MCPCallError, ToolInfo, ToolResult
from mcp_hub.llm.base import LLMResponse, TextDelta, ToolCall, Usage


class FakeLLM:
    """미리 정한 응답을 차례로 돌려준다. chat(json_mode) 는 라우터용."""

    def __init__(
        self,
        steps: list[LLMResponse],
        route_json: str = '{"servers": ["law"], "reason": "법령 질문"}',
    ):
        self.steps = list(steps)
        self.route_json = route_json
        self.stream_calls: list[dict[str, Any]] = []
        self.chat_calls = 0

    async def chat(self, messages, tools=None, json_mode=False) -> LLMResponse:
        self.chat_calls += 1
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
        self.calls: list[tuple[str, dict]] = []
        self.fail_tools: set[str] = set()  # 이 도구는 연결 실패(MCPCallError)를 낸다
        self.error_tools: set[str] = set()  # 이 도구는 오류 결과(is_error)를 돌려준다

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
        if name in self.fail_tools:
            raise MCPCallError("timeout")
        if name in self.error_tools:
            return ToolResult(text="잘못된 인자", is_error=True)
        return ToolResult(text=self._tools[name])
