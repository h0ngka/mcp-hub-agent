"""요청 단위 MCP 세션 풀.

한 에이전트 요청 안에서 같은 서버로 가는 도구 호출이 하나의 MCP 세션을 공유하게 한다
(예: Playwright 브라우저 상태 유지). MCP SDK 의 streamable_http_client/ClientSession 은
anyio 태스크그룹을 쓰므로 세션을 연 태스크와 닫는 태스크가 같아야 한다. 그래서 서버마다
소유 태스크 하나가 세션을 열고, 큐로 들어온 호출을 하나씩 처리하고, 같은 태스크에서 닫는다.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol

from .client import MCPCallError, ToolResult, describe_exception

log = logging.getLogger(__name__)


class SessionLike(Protocol):
    def call_tool(self, name: str, arguments: dict[str, Any]) -> Awaitable[ToolResult]: ...


@dataclass
class _Owner:
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None
    error: MCPCallError | None = None


class RequestSessions:
    def __init__(self) -> None:
        self._owners: dict[str, _Owner] = {}
        self._closed = False

    async def call(
        self,
        server_id: str,
        opener: Callable[[], AbstractAsyncContextManager[SessionLike]],
        tool: str,
        arguments: dict[str, Any],
    ) -> ToolResult:
        if self._closed:
            raise MCPCallError("session pool is closed")
        owner = self._owners.get(server_id)
        if owner is None:
            owner = _Owner()
            owner.task = asyncio.create_task(self._run(owner, opener), name=f"mcp-session-{server_id}")
            self._owners[server_id] = owner
        if owner.error is not None:
            raise owner.error
        if owner.task.done():
            raise MCPCallError("session ended")
        fut: asyncio.Future[ToolResult] = asyncio.get_running_loop().create_future()
        owner.queue.put_nowait((tool, arguments, fut))
        try:
            await asyncio.wait({fut, owner.task}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            fut.cancel()
            raise
        if fut.done():
            return fut.result()
        fut.cancel()  # 소유 태스크가 죽었다: 무한 대기하지 않는다
        raise owner.error or MCPCallError("session ended")

    @staticmethod
    def _fail_pending(owner: _Owner, err: MCPCallError) -> None:
        while not owner.queue.empty():
            item = owner.queue.get_nowait()
            if item is not None and not item[2].done():
                item[2].set_exception(err)

    async def _run(self, owner: _Owner, opener: Callable[[], AbstractAsyncContextManager[SessionLike]]) -> None:
        try:
            async with opener() as session:
                while True:
                    item = await owner.queue.get()
                    if item is None:
                        return
                    tool, arguments, fut = item
                    if fut.done():  # 호출자가 취소함
                        continue
                    try:
                        result = await session.call_tool(tool, arguments)
                    except MCPCallError as exc:
                        if not fut.done():  # 호출 중 호출자가 취소했을 수 있다
                            fut.set_exception(exc)
                    except Exception as exc:  # noqa: BLE001
                        if not fut.done():
                            fut.set_exception(MCPCallError(describe_exception(exc)))
                    else:
                        if not fut.done():
                            fut.set_result(result)
        except Exception as exc:  # noqa: BLE001 - 열기/닫기 실패(ExceptionGroup 포함)
            owner.error = exc if isinstance(exc, MCPCallError) else MCPCallError(describe_exception(exc))
            log.warning("mcp request session failed: %s", owner.error)
        finally:
            err = owner.error or MCPCallError("session ended")
            self._fail_pending(owner, err)

    async def aclose(self) -> None:
        self._closed = True
        owners, self._owners = list(self._owners.values()), {}
        for owner in owners:
            owner.queue.put_nowait(None)
        tasks = [o.task for o in owners]
        if tasks:
            # asyncio.wait 는 aclose 가 취소돼도 소유 태스크를 취소하지 않는다.
            # 소유 태스크는 센티널을 받아 스스로 세션을 닫고, CancelledError 는 그대로 전파된다.
            await asyncio.wait(tasks)
        for task in tasks:
            if not task.cancelled() and task.exception() is not None:
                log.debug("session owner ended with %r", task.exception())
