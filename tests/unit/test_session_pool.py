import asyncio
from contextlib import asynccontextmanager

import pytest

from mcp_hub.connectors.client import MCPCallError, ToolResult
from mcp_hub.connectors.session_pool import RequestSessions


class FakeOpener:
    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.opened = 0
        self.closed = 0
        self.enter_task = None
        self.exit_task = None
        self.running = 0
        self.max_concurrent = 0
        self.order: list[str] = []

    @asynccontextmanager
    async def __call__(self):
        self.opened += 1
        self.enter_task = asyncio.current_task()
        opener = self

        class Session:
            async def call_tool(self, name, arguments):
                opener.running += 1
                opener.max_concurrent = max(opener.max_concurrent, opener.running)
                opener.order.append(name)
                try:
                    await asyncio.sleep(opener.delay)
                finally:
                    opener.running -= 1
                return ToolResult(text=name)

        try:
            yield Session()
        finally:
            self.closed += 1
            self.exit_task = asyncio.current_task()


class FailingOpener:
    @asynccontextmanager
    async def __call__(self):
        raise RuntimeError("cannot open")
        yield


class DyingOpener:
    """첫 호출 뒤 세션이 죽는다(연결 끊김)."""

    @asynccontextmanager
    async def __call__(self):
        class Session:
            async def call_tool(self, name, arguments):
                raise RuntimeError("connection lost")

        yield Session()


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
    assert opener.enter_task is not asyncio.current_task()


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
    with pytest.raises(MCPCallError):
        await asyncio.wait_for(pool.call("library", FailingOpener(), "b", {}), 2)
    await asyncio.wait_for(pool.aclose(), 2)


async def test_aclose_without_calls_and_twice_is_safe():
    pool = RequestSessions(); await pool.aclose(); await pool.aclose()


async def test_call_error_is_mcp_call_error_and_pool_still_closes():
    pool = RequestSessions()
    with pytest.raises(MCPCallError):
        await asyncio.wait_for(pool.call("library", DyingOpener(), "a", {}), 2)
    await asyncio.wait_for(pool.aclose(), 2)


async def test_owner_task_death_does_not_hang_callers():
    pool = RequestSessions(); opener = FakeOpener(delay=10)
    t = asyncio.create_task(pool.call("library", opener, "slow", {}))
    await asyncio.sleep(0.05)
    pool._owners["library"].task.cancel()  # 소유 태스크가 죽음
    with pytest.raises(MCPCallError):
        await asyncio.wait_for(t, 2)
    with pytest.raises(MCPCallError):
        await asyncio.wait_for(pool.call("library", opener, "next", {}), 2)
    await asyncio.wait_for(pool.aclose(), 2)


async def test_call_after_aclose_raises():
    pool = RequestSessions(); await pool.aclose()
    with pytest.raises(MCPCallError):
        await pool.call("library", FakeOpener(), "a", {})


async def test_client_open_session_connect_failure_maps_to_mcp_call_error():
    from mcp_hub.connectors.client import MCPServerClient
    from mcp_hub.connectors.registry import ServerConfig

    client = MCPServerClient(
        ServerConfig(id="x", name="x", url="http://127.0.0.1:1/mcp", description="d", timeout_s=3)
    )
    pool = RequestSessions()
    with pytest.raises(MCPCallError):
        await asyncio.wait_for(pool.call("x", client.open_session, "t", {}), 10)
    await asyncio.wait_for(pool.aclose(), 5)


async def test_cancelled_call_does_not_kill_session():
    pool = RequestSessions(); opener = FakeOpener(delay=0.2)
    t = asyncio.create_task(pool.call("library", opener, "slow", {}))
    await asyncio.sleep(0.05)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    opener.delay = 0
    res = await asyncio.wait_for(pool.call("library", opener, "next", {}), 2)
    assert res.text == "next"
    assert opener.opened == 1
    await pool.aclose()
    assert opener.closed == 1


async def test_cancelling_aclose_propagates_and_session_still_closes_in_owner_task():
    pool = RequestSessions(); opener = FakeOpener(delay=0.2)
    call = asyncio.create_task(pool.call("library", opener, "slow", {}))
    await asyncio.sleep(0.05)
    owner_task = pool._owners["library"].task
    closer = asyncio.create_task(pool.aclose())
    await asyncio.sleep(0.01)
    closer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closer
    await asyncio.wait_for(asyncio.wait([owner_task]), 2)
    assert not owner_task.cancelled()
    assert opener.closed == 1
    assert opener.exit_task is owner_task
    await call
