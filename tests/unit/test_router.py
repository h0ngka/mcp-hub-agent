from mcp_hub.agent.router import Router
from mcp_hub.connectors.registry import ServerConfig
from tests.fakes import FakeLLM

LAW = ServerConfig(id="law", name="법령", url="u", keywords=["법"])
KOSIS = ServerConfig(id="kosis", name="통계", url="u", keywords=["통계"])
LIB = ServerConfig(
    id="library", name="도서관", url="u", keywords=["예약", "도서관", "책"], route_requires_keywords=["예약"]
)
LIB_NO_KW_MATCH = ServerConfig(
    id="library", name="도서관", url="u", keywords=["도서관"], route_requires_keywords=["예약"]
)


async def test_lookup_query_does_not_route_to_restricted_server():
    d = await Router(FakeLLM([], route_json='{"servers": ["library"]}')).route("하안도서관에 『불편한 편의점』 있어?", [LAW, LIB])
    assert "library" not in d.servers


async def test_reserve_query_routes_to_restricted_server():
    d = await Router(FakeLLM([], route_json='{"servers": ["library"]}')).route("『불편한 편의점』 예약해줘", [LAW, LIB])
    assert d.servers == ["library"]


async def test_mixed_selection_keeps_only_restricted_server():
    d = await Router(FakeLLM([], route_json='{"servers": ["law", "library"]}')).route("『법의 정신』 예약해줘", [LAW, LIB])
    assert d.servers == ["library"]


async def test_all_fallback_excludes_restricted_server():
    d = await Router(FakeLLM([], route_json="{}")).route("예약 아무거나", [LAW, KOSIS, LIB_NO_KW_MATCH])
    assert d.method == "all"
    assert "library" not in d.servers


async def test_forced_bypasses_restriction():
    d = await Router(FakeLLM([])).route("있어?", [LAW, LIB], forced=["library"])
    assert d.servers == ["library"]


async def test_single_candidate_after_filter_is_used_without_llm():
    d = await Router(FakeLLM([], route_json='{"servers": ["library"]}')).route("있어?", [LAW, LIB])
    assert d.method == "single"
    assert d.servers == ["law"]


async def test_only_restricted_server_without_keyword_gives_none():
    d = await Router(FakeLLM([])).route("있어?", [LIB])
    assert d.method == "none"
    assert d.servers == []
