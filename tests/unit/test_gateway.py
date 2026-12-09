"""MCP 게이트웨이: 실제 MCP 클라이언트(SDK)로 앱(ASGI)에 접속해 검증."""

from contextlib import asynccontextmanager

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from mcp_hub.main import create_app
from tests.fakes import FakeLLM, text_step, tool_step
from tests.unit.test_orchestrator_api import make_hub


@asynccontextmanager
async def mcp_session(app, key="secret"):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://hub", headers=headers, timeout=30) as http:
            async with streamable_http_client("http://hub/mcp", http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session


def build(steps=(), **settings_overrides):
    hub = make_hub(FakeLLM(list(steps)))
    for k, v in settings_overrides.items():
        setattr(hub.settings, k, v)
    return create_app(hub.settings, hub=hub, warm_up=False), hub


async def test_lists_ask_and_relayed_tools():
    app, _ = build()
    async with mcp_session(app) as s:
        names = [t.name for t in (await s.list_tools()).tools]
    assert names[0] == "ask_public_data"
    assert {"law__search_law", "kosis__kosis_search"} <= set(names)


async def test_relay_tool_call():
    app, hub = build()
    async with mcp_session(app) as s:
        r = await s.call_tool("kosis__kosis_search", {"keyword": "실업률"})
    assert not r.isError
    assert r.content[0].text == "청년 실업률 6.0%"
    assert hub.clients["kosis"].calls == [("kosis_search", {"keyword": "실업률"})]


async def test_relay_unknown_tool_is_error():
    app, _ = build()
    async with mcp_session(app) as s:
        r = await s.call_tool("ghost__x", {})
    assert r.isError and "알 수 없는 서버" in r.content[0].text


async def test_ask_public_data_runs_agent():
    app, _ = build([tool_step("law__search_law", {"query": "근로기준법"}), text_step("연차는 15일입니다.")])
    async with mcp_session(app) as s:
        r = await s.call_tool("ask_public_data", {"query": "연차 며칠?"})
    assert not r.isError
    assert r.content[0].text.startswith("연차는 15일입니다.")
    assert "law.search_law" in r.content[0].text
    assert r.structuredContent["routed_servers"] == ["law"]


async def test_expose_flags():
    app, _ = build(gateway_expose_tools=False)
    async with mcp_session(app) as s:
        names = [t.name for t in (await s.list_tools()).tools]
        relay = await s.call_tool("law__search_law", {})
    assert names == ["ask_public_data"]
    assert relay.isError


@pytest.mark.parametrize("key", [None, "wrong"])
async def test_gateway_requires_api_key(key):
    app, _ = build()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        async with httpx.AsyncClient(transport=transport, base_url="http://hub", headers=headers) as http:
            r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401


async def test_ask_sends_progress_notifications():
    app, _ = build([tool_step("law__search_law", {"query": "근로기준법"}), text_step("답")])
    progress = []

    async def on_progress(p, total, msg):
        progress.append(msg)

    async with mcp_session(app) as s:
        r = await s.call_tool("ask_public_data", {"query": "q"}, progress_callback=on_progress)
    assert not r.isError
    assert progress[0].startswith("route:")
    assert any(m.startswith("tool_call: law__search_law") for m in progress)


def _add_library(hub):
    from mcp_hub.connectors.client import ServerHealth
    from mcp_hub.connectors.registry import ServerConfig
    from mcp_hub.connectors.resilience import CircuitBreaker
    from mcp_hub.agent.executor import ToolExecutor
    from tests.fakes import FakeMCPClient

    c = FakeMCPClient("library", {"browser_click": "클릭함"})
    c.config = ServerConfig(id="library", name="library", url="https://x", gateway_passthrough=False)
    c.health = ServerHealth(status="healthy")
    c.breaker = CircuitBreaker()
    hub.clients["library"] = c
    hub.catalog.set_sources(hub.clients)
    hub._executor = ToolExecutor(hub.clients)
    return c


async def test_gateway_hides_and_refuses_non_passthrough_tools():
    app, hub = build()
    lib = _add_library(hub)
    async with mcp_session(app) as s:
        names = [t.name for t in (await s.list_tools()).tools]
        r = await s.call_tool("library__browser_click", {})
    assert not any(n.startswith("library__") for n in names)
    assert "law__search_law" in names
    assert r.isError and "ask_public_data" in r.content[0].text
    assert lib.calls == []


async def test_ask_description_mentions_reservation():
    from mcp_hub.gateway import ASK_DESCRIPTION

    assert "공공데이터 조회" in ASK_DESCRIPTION and "도서관 책 예약(실제 예약이 실행됨)" in ASK_DESCRIPTION
