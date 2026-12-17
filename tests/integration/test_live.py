"""실서버 통합 테스트: pytest -m integration

- law / kosis: 원격 MCP 서버에 실제 접속
- bill: BILL_MCP_TOKEN 이 있을 때만
- agent: LLM_BASE_URL(OpenRouter 또는 로컬 Ollama) 에 닿을 때만
"""

import os

import httpx
import pytest
from dotenv import load_dotenv

from mcp_hub.agent.executor import ToolExecutor  # noqa: F401
from mcp_hub.connectors.client import MCPServerClient
from mcp_hub.connectors.registry import load_servers
from mcp_hub.hub import Hub
from mcp_hub.main import build_llm
from mcp_hub.output.aggregator import aggregate
from mcp_hub.schemas import QueryRequest
from mcp_hub.settings import Settings

pytestmark = pytest.mark.integration
load_dotenv(".env", override=False)


def server(sid: str) -> MCPServerClient:
    cfg = {s.id: s for s in load_servers("config/servers.yaml")}[sid]
    return MCPServerClient(cfg)


async def test_law_list_and_call():
    c = server("law")
    tools = {t.name for t in await c.list_tools()}
    assert "search_law" in tools
    assert c.health.instructions
    result = await c.call_tool("search_law", {"query": "근로기준법"})
    assert not result.is_error and "근로기준법" in result.text


async def test_kosis_sse_server():
    c = server("kosis")
    tools = {t.name for t in await c.list_tools()}
    assert "kosis_search" in tools


@pytest.mark.skipif(not os.getenv("BILL_MCP_URL"), reason="BILL_MCP_URL not set")
async def test_bill_with_token():
    tools = await server("bill").list_tools()
    assert tools


def _llm_up(settings: Settings) -> bool:
    # OpenRouter 는 /models 가 수백 개 모델을 돌려줘 느리다. 인증 헤더는 Ollama 에서 무시된다
    headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}
    try:
        return httpx.get(settings.llm_base_url.rstrip("/") + "/models", headers=headers, timeout=20).status_code == 200
    except httpx.HTTPError:
        return False


async def test_agent_end_to_end_with_llm():
    settings = Settings()
    if not _llm_up(settings):
        pytest.skip("LLM (LLM_BASE_URL) not reachable")
    hub = Hub(settings, build_llm(settings))
    await hub.start()
    resp = await aggregate(hub.orchestrator.run(QueryRequest(query="근로기준법 제60조 연차 유급휴가 내용을 알려줘")))
    assert resp.finish_reason in ("stop", "max_steps"), resp.errors
    assert "law" in resp.routed_servers
    assert resp.answer
    assert any(tc.server == "law" and tc.status == "ok" for tc in resp.tool_calls)
