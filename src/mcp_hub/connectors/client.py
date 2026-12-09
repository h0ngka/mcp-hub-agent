"""단일 원격 MCP 서버(Streamable HTTP) 클라이언트.

연결 방식: 작업(list_tools / call_tool)마다 세션을 열고 initialize 후 닫는다.
- Vercel 같은 stateless 서버의 세션 만료 문제를 피할 수 있다.
- anyio 태스크그룹 수명 문제 없이 FastAPI 요청 단위로 안전하게 쓸 수 있다.
도구 목록은 ToolCatalog 가 캐시하므로 연결 비용은 tool 호출에만 든다.
"""

from __future__ import annotations

import json
import logging
import math
import time
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from ..agent.secrets import redact_secrets
from .auth_providers import MissingCredentials, build_headers
from .registry import ServerConfig, mask_url
from .resilience import CircuitBreaker

log = logging.getLogger(__name__)


class MCPCallError(Exception):
    pass


@dataclass
class ToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolResult:
    text: str
    structured: Any = None
    is_error: bool = False


@dataclass
class ServerHealth:
    status: str = "unknown"  # unknown | healthy | degraded | missing_credentials | disabled
    last_error: str | None = None
    last_ok_at: float | None = None
    server_name: str | None = None
    server_version: str | None = None
    instructions: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def describe_exception(exc: BaseException) -> str:
    """ExceptionGroup 을 펼쳐 사람이 읽을 수 있는 메시지로 만든다."""
    if isinstance(exc, BaseExceptionGroup):
        parts = [describe_exception(e) for e in exc.exceptions]
        return "; ".join(dict.fromkeys(p for p in parts if p)) or type(exc).__name__
    if isinstance(exc, TimeoutError):
        return "timeout"
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _content_to_text(content: list[Any]) -> str:
    parts: list[str] = []
    for item in content or []:
        ctype = getattr(item, "type", None)
        if ctype == "text":
            parts.append(item.text)
        elif ctype == "resource":
            res = getattr(item, "resource", None)
            parts.append(getattr(res, "text", None) or f"[resource {getattr(res, 'uri', '')}]")
        elif ctype == "image":
            parts.append(f"[image {getattr(item, 'mimeType', '')}]")
        else:
            parts.append(str(item))
    return "\n".join(parts)


def to_tool_result(result: Any) -> ToolResult:
    structured = getattr(result, "structuredContent", None)
    text = _content_to_text(result.content)
    if not text and structured is not None:
        text = json.dumps(structured, ensure_ascii=False)
    return ToolResult(text=text, structured=structured, is_error=bool(result.isError))


class BoundSession:
    """열린 MCP 세션에 묶인 도구 호출기. MCPServerClient.call_tool 과 같은 검사·처리를 한다."""

    def __init__(self, client: "MCPServerClient", session: ClientSession):
        self._client = client
        self._session = session

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        client = self._client
        if not client.config.tool_allowed(name):
            raise MCPCallError(f"tool not allowed: {name}")
        try:
            with anyio.fail_after(client.config.timeout_s):
                result = await self._session.call_tool(name, arguments)
        except Exception as exc:  # noqa: BLE001
            raise client._fail(exc) from exc
        client._ok()
        return to_tool_result(result)


class MCPServerClient:
    def __init__(self, config: ServerConfig, breaker: CircuitBreaker | None = None):
        self.config = config
        self.breaker = breaker or CircuitBreaker()
        self.health = ServerHealth(status="disabled" if not config.enabled else "unknown")

    @property
    def id(self) -> str:
        return self.config.id

    @property
    def available(self) -> bool:
        return (
            self.config.enabled
            and self.health.status not in ("missing_credentials", "disabled")
            and self.breaker.allow()
        )

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        if not self.config.url:
            raise MissingCredentials("server url is empty")
        headers = build_headers(self.config.auth)
        timeout = httpx.Timeout(self.config.timeout_s, read=max(self.config.timeout_s, 60))
        async with create_mcp_http_client(headers=headers, timeout=timeout) as http_client:
            async with streamable_http_client(self.config.url, http_client=http_client) as (read, write, _sid):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    self.health.instructions = init.instructions
                    self.health.server_name = init.serverInfo.name
                    self.health.server_version = init.serverInfo.version
                    yield session

    def _ok(self) -> None:
        self.breaker.record_success()
        self.health.status = "healthy"
        self.health.last_error = None
        self.health.last_ok_at = time.time()

    def _fail(self, exc: BaseException) -> MCPCallError:
        msg = describe_exception(exc)
        if self.config.url:  # httpx 오류 메시지에 들어간 URL(토큰 포함 가능)을 가린다
            msg = msg.replace(self.config.url, mask_url(self.config.url))
        msg = redact_secrets(msg, self.config.secrets)  # 서버·전송 오류가 인자(비밀번호)를 되풀이해도 로그·health 에 남기지 않는다
        if isinstance(exc, MissingCredentials):
            self.health.status = "missing_credentials"
        else:
            self.breaker.record_failure()
            self.health.status = "degraded"
        self.health.last_error = msg
        log.warning("mcp server %s failed: %s", self.id, msg)
        return MCPCallError(msg)

    async def list_tools(self) -> list[ToolInfo]:
        try:
            with anyio.fail_after(self.config.timeout_s):
                async with self._session() as session:
                    tools: list[ToolInfo] = []
                    cursor = None
                    while True:
                        result = await session.list_tools(cursor=cursor) if cursor else await session.list_tools()
                        for t in result.tools:
                            if self.config.tool_allowed(t.name):
                                tools.append(ToolInfo(t.name, t.description or "", t.inputSchema or {}))
                        cursor = getattr(result, "nextCursor", None)
                        if not cursor:
                            break
        except Exception as exc:  # noqa: BLE001 - ExceptionGroup 포함
            raise self._fail(exc) from exc
        self._ok()
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        if not self.config.tool_allowed(name):
            raise MCPCallError(f"tool not allowed: {name}")
        try:
            with anyio.fail_after(self.config.timeout_s):
                async with self._session() as session:
                    result = await session.call_tool(name, arguments)
        except Exception as exc:  # noqa: BLE001
            raise self._fail(exc) from exc
        self._ok()
        return to_tool_result(result)

    @asynccontextmanager
    async def open_session(self) -> AsyncIterator[BoundSession]:
        """요청 단위로 유지할 세션. RequestSessions 의 소유 태스크 안에서 열고 닫아야 한다.

        열기(연결+initialize)에만 timeout_s 를 적용하고, 열린 뒤에는 호출마다 BoundSession 이 적용한다.
        """
        opened = False
        try:
            with anyio.fail_after(self.config.timeout_s) as scope:
                async with self._session() as session:
                    scope.deadline = math.inf
                    opened = True
                    yield BoundSession(self, session)
        except Exception as exc:  # noqa: BLE001
            if opened:
                raise
            raise self._fail(exc) from exc
