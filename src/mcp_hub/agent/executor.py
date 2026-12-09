"""LLM 이 요청한 tool call 을 MCP 서버에 병렬로 실행한다."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

from ..connectors.catalog import split_qualified
from ..connectors.client import MCPCallError, ToolResult
from ..connectors.session_pool import RequestSessions
from ..llm.base import ToolCall
from .secrets import inject_secrets, redact_secrets

PREVIEW_CHARS = 300


class ToolCaller(Protocol):
    @property
    def available(self) -> bool: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...

    def open_session(self) -> Any: ...


@dataclass
class ToolExecution:
    call_id: str
    qualified_name: str
    server: str
    tool: str
    arguments: dict[str, Any]
    ok: bool
    text: str  # LLM 에 돌려줄 내용 (잘린 결과 또는 오류 메시지)
    latency_ms: int
    error: str | None = None

    @property
    def preview(self) -> str:
        return self.text if len(self.text) <= PREVIEW_CHARS else self.text[:PREVIEW_CHARS] + "…"


def truncate(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    # "다시 조회하라"고 쓰면 모델이 검색어만 바꿔 반복 검색했다(2026-12-09, bill search_bills). 받은 부분으로 답하도록 둔다
    return text[:limit] + f"\n…(결과가 길어 {len(text) - limit}자 생략됨. 앞부분으로 답할 수 있으면 그대로 답하세요)"


def compact_json(text: str, drop: list[str] | frozenset[str]) -> str:
    """JSON 결과면 drop 필드를 (중첩까지) 지우고 공백 없이 다시 쓴다. JSON 이 아니면 그대로 둔다."""
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return text
    if not isinstance(obj, (dict, list)):
        return text
    drop = frozenset(drop)

    def strip(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: strip(v) for k, v in x.items() if k not in drop}
        if isinstance(x, list):
            return [strip(v) for v in x]
        return x

    return json.dumps(strip(obj), ensure_ascii=False, separators=(",", ":"))


def drop_lines(text: str, patterns: list[re.Pattern]) -> str:
    """패턴 중 하나라도 매치되는 줄을 지운다. 남은 줄의 순서는 유지한다."""
    if not patterns:
        return text
    return "\n".join(line for line in text.split("\n") if not any(p.search(line) for p in patterns))


class StopState:
    """요청 하나의 stop_on_result 상태. 서버별 락으로 같은 서버 호출을 순서대로 검사·실행한다."""

    def __init__(self) -> None:
        self.stopped: dict[str, str] = {}  # server → reason
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, server: str) -> asyncio.Lock:
        return self._locks.setdefault(server, asyncio.Lock())


def stop_notice(reason: str) -> str:
    return f"[Hub 중단] {reason} 이 서버의 도구는 이번 요청에서 더 쓸 수 없습니다. 지금까지의 결과로 답하세요."


class ToolExecutor:
    def __init__(
        self,
        clients: dict[str, ToolCaller],
        max_result_chars: dict[str, int] | None = None,
        result_hints: dict[str, Any] | None = None,
        result_drop_fields: dict[str, list[str]] | None = None,
        per_request_servers: set[str] | None = None,
        secrets: dict[str, dict[str, str]] | None = None,
        result_drop_lines: dict[str, list[str]] | None = None,
        stop_on_result: dict[str, list[Any]] | None = None,
    ):
        self.clients = clients
        # session_mode: per_request 서버: 한 요청 안에서 같은 MCP 세션을 공유한다
        self.per_request_servers = per_request_servers or set()
        self.max_result_chars = max_result_chars or {}
        self.result_drop_fields = {sid: frozenset(f) for sid, f in (result_drop_fields or {}).items() if f}
        self.secrets = {sid: s for sid, s in (secrets or {}).items() if s}
        self.result_drop_lines = {sid: [re.compile(p) for p in pats] for sid, pats in (result_drop_lines or {}).items() if pats}
        self.stop_rules = {
            sid: [(re.compile(r.pattern, re.M), r.reason) for r in rules] for sid, rules in (stop_on_result or {}).items() if rules
        }
        # {server_id: callable(tool_name, result_text) -> list[str]}
        self.result_hints = result_hints or {}

    async def _one(
        self, call: ToolCall, allowed: set[str], sessions: RequestSessions | None = None, stop: StopState | None = None
    ) -> ToolExecution:
        server = call.name.partition("__")[0]
        if stop is not None and server in self.stop_rules:
            # 검사→실행→매치 확인을 한 덩어리로 직렬화해, 매치 뒤에 줄 선 같은 서버 호출이 실행되지 않게 한다
            async with stop.lock(server):
                return await self._execute(call, allowed, sessions, stop)
        return await self._execute(call, allowed, sessions, None)

    async def _execute(
        self, call: ToolCall, allowed: set[str], sessions: RequestSessions | None, stop: StopState | None
    ) -> ToolExecution:
        started = time.monotonic()

        def done(server: str, tool: str, ok: bool, text: str, error: str | None = None) -> ToolExecution:
            return ToolExecution(
                call_id=call.id,
                qualified_name=call.name,
                server=server,
                tool=tool,
                arguments=call.arguments,
                ok=ok,
                text=text,
                latency_ms=int((time.monotonic() - started) * 1000),
                error=error,
            )

        try:
            server, tool = split_qualified(call.name)
        except ValueError:
            return done("", call.name, False, f"알 수 없는 도구 이름: {call.name}", "unknown tool")
        if call.name not in allowed:
            return done(server, tool, False, f"이번 요청에서 사용할 수 없는 도구: {call.name}", "tool not exposed")
        if call.parse_error:
            return done(server, tool, False, f"도구 인자 오류: {call.parse_error}. 올바른 JSON 객체로 다시 호출하세요.", call.parse_error)
        client = self.clients.get(server)
        if client is None or not client.available:
            return done(server, tool, False, f"서버 {server} 를 현재 사용할 수 없습니다.", "server unavailable")
        if stop is not None and server in stop.stopped:
            return done(server, tool, False, stop_notice(stop.stopped[server]), f"stopped: {stop.stopped[server]}")
        secrets = self.secrets.get(server, {})
        args = inject_secrets(call.arguments, secrets)  # 실제 값은 MCP 로 나가는 사본에만 있다. call.arguments 는 자리표시자 그대로
        try:
            if sessions is not None and server in self.per_request_servers:
                result = await sessions.call(server, client.open_session, tool, args)
            else:
                result = await client.call_tool(tool, args)
        except MCPCallError as exc:
            msg = redact_secrets(str(exc), secrets)
            return done(server, tool, False, f"도구 호출 실패: {msg}", msg)
        raw = redact_secrets(result.text or "", secrets)
        text = raw or "(빈 결과)"
        if server in self.result_drop_lines:
            text = drop_lines(text, self.result_drop_lines[server]) or "(빈 결과)"
        if server in self.result_drop_fields:
            text = compact_json(text, self.result_drop_fields[server])
        text = truncate(text, self.max_result_chars.get(server, 6000))
        hint_fn = self.result_hints.get(server)
        if hint_fn:
            hints = hint_fn(tool, raw)
            if hints:
                text += "\n\n[Hub 안내] " + "\n[Hub 안내] ".join(hints)
        if stop is not None:
            for pattern, reason in self.stop_rules.get(server, []):
                if pattern.search(raw):
                    stop.stopped[server] = reason
                    text += "\n\n" + stop_notice(reason)
                    break
        if result.is_error:
            return done(server, tool, False, text, text[:300])
        return done(server, tool, True, text)

    async def run(
        self,
        calls: list[ToolCall],
        allowed: set[str],
        sessions: RequestSessions | None = None,
        stop: StopState | None = None,
    ) -> list[ToolExecution]:
        # 같은 세션 호출은 RequestSessions 가 서버별 큐로 순서대로 처리한다
        return list(await asyncio.gather(*(self._one(c, allowed, sessions, stop) for c in calls)))
