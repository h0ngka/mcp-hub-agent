import json
import pytest
from fastapi.testclient import TestClient

from mcp_hub.agent.executor import ToolExecutor
from mcp_hub.connectors.client import MCPCallError, ServerHealth
from mcp_hub.connectors.registry import ServerConfig
from mcp_hub.connectors.resilience import CircuitBreaker
from mcp_hub.hub import Hub
from mcp_hub.llm.base import LLMResponse, ToolCall, Usage
from mcp_hub.main import create_app
from mcp_hub.output.aggregator import aggregate
from mcp_hub.schemas import QueryRequest
from mcp_hub.settings import Settings
from tests.fakes import FakeLLM, FakeMCPClient, text_step, tool_step


def make_hub(llm, max_steps=4, law_fail=False, **settings_kw) -> Hub:
    settings = Settings(_env_file=None, agent_max_steps=max_steps, hub_api_keys="claude:secret", **settings_kw)
    hub = Hub(settings, llm)
    clients = {}
    for sid, tools, fail in (
        ("law", {"search_law": "근로기준법 제60조(연차 유급휴가) ..."}, law_fail),
        ("kosis", {"kosis_search": "청년 실업률 6.0%"}, False),
    ):
        c = FakeMCPClient(sid, tools, fail=fail)
        c.config = ServerConfig(id=sid, name=sid, url="https://x", description=f"{sid} 서버", keywords=["법"] if sid == "law" else ["통계"])
        c.health = ServerHealth(status="healthy", instructions=f"{sid} 사용법")
        c.breaker = CircuitBreaker()
        clients[sid] = c
    hub.clients = clients
    hub.catalog.set_sources(clients)
    hub._executor = ToolExecutor(clients)
    return hub


async def collect(hub, req):
    return [e async for e in hub.orchestrator.run(req, request_id="req_test")]


async def test_full_agent_loop_event_order():
    llm = FakeLLM([tool_step("law__search_law", {"query": "근로기준법"}), text_step("연차휴가는 제60조에 규정됩니다.")])
    hub = make_hub(llm)
    events = await collect(hub, QueryRequest(query="연차휴가 규정?"))
    types = [e.type for e in events]
    assert types[:4] == ["start", "route", "tool_call", "tool_result"]
    assert types[-1] == "done" and "token" in types
    done = events[-1].data
    assert done["answer"] == "연차휴가는 제60조에 규정됩니다."
    assert done["routed_servers"] == ["law"]
    assert done["tool_calls"][0]["status"] == "ok"
    assert done["sources"] == [{"server": "law", "tool": "search_law", "arguments": {"query": "근로기준법"}}]
    assert done["usage"]["steps"] == 2
    assert done["finish_reason"] == "stop"
    # 2단계 라우팅: law 도구만 LLM 에 노출, 서버 안내문이 시스템 프롬프트에 포함
    tools = llm.stream_calls[0]["tools"]
    assert [t["function"]["name"] for t in tools] == ["law__search_law"]
    assert "law 사용법" in llm.stream_calls[0]["messages"][0]["content"]
    # tool 결과가 다음 LLM 호출 메시지에 들어감
    assert llm.stream_calls[1]["messages"][-1]["role"] == "tool"


async def test_answer_reset_when_text_precedes_tool_call():
    llm = FakeLLM([tool_step("law__search_law", {}, content="찾아볼게요"), text_step("끝")])
    events = await collect(make_hub(llm), QueryRequest(query="q"))
    types = [e.type for e in events]
    assert types.index("answer_reset") < types.index("tool_call")


async def test_max_steps_forces_final_answer():
    llm = FakeLLM([tool_step("law__search_law", {}, "c1"), tool_step("law__search_law", {}, "c2"), text_step("부분 답변")])
    events = await collect(make_hub(llm, max_steps=2), QueryRequest(query="q"))
    done = events[-1].data
    assert done["finish_reason"] == "max_steps"
    assert done["answer"] == "부분 답변"
    assert llm.stream_calls[-1]["tools"] is None


async def test_forced_servers_and_tools_only():
    llm = FakeLLM([tool_step("kosis__kosis_search", {"keyword": "실업률"}), text_step("무시됨")])
    events = await collect(make_hub(llm), QueryRequest(query="q", servers=["kosis", "ghost"], mode="tools_only"))
    done = events[-1].data
    assert done["routed_servers"] == ["kosis"]
    assert done["answer"] is None
    assert not any(e.type == "token" for e in events)
    assert {"server": "ghost", "message": "unknown or unavailable server"} in done["errors"]


async def test_failed_server_is_reported_not_fatal():
    llm = FakeLLM([text_step("법령 서버에 접속하지 못했습니다.")], route_json='{"servers": ["law"]}')
    events = await collect(make_hub(llm, law_fail=True), QueryRequest(query="q"))
    done = events[-1].data
    assert done["finish_reason"] == "stop"
    assert done["errors"][0]["server"] == "law"


async def test_llm_crash_yields_error_done():
    class Boom(FakeLLM):
        async def stream(self, messages, tools=None):
            raise RuntimeError("ollama down")
            yield  # pragma: no cover

    events = await collect(make_hub(Boom([])), QueryRequest(query="q"))
    assert events[-1].data["finish_reason"] == "error"
    assert any(e.type == "error" and e.data["fatal"] for e in events)


async def test_session_history_is_reused():
    llm = FakeLLM([text_step("첫 답"), text_step("둘째 답")])
    hub = make_hub(llm)
    await collect(hub, QueryRequest(query="첫 질문", session_id="s1"))
    await collect(hub, QueryRequest(query="둘째 질문", session_id="s1"))
    roles = [m["role"] for m in llm.stream_calls[1]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


async def test_aggregate_matches_done():
    llm = FakeLLM([text_step("답")])
    resp = await aggregate(make_hub(llm).orchestrator.run(QueryRequest(query="q")))
    assert resp.answer == "답" and resp.finish_reason == "stop"


# ── HTTP API ──

@pytest.fixture
def api():
    def _make(steps):
        llm = FakeLLM(steps)
        hub = make_hub(llm)
        app = create_app(hub.settings, hub=hub, warm_up=False)
        return TestClient(app)

    return _make


AUTH = {"Authorization": "Bearer secret"}


def test_api_requires_key(api):
    with api([]) as client:
        assert client.get("/healthz").status_code == 200
        assert client.post("/v1/query", json={"query": "q"}).status_code == 401
        assert client.get("/v1/servers", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_api_json_query(api):
    with api([tool_step("law__search_law", {"query": "근로기준법"}), text_step("답변")]) as client:
        r = client.post("/v1/query", json={"query": "연차?"}, headers=AUTH)
        assert r.status_code == 200
        body = r.json()
        assert body["answer"] == "답변"
        assert body["tool_calls"][0]["tool"] == "search_law"


def test_api_sse_query(api):
    with api([tool_step("law__search_law", {}), text_step("스트림 답변")]) as client:
        with client.stream("POST", "/v1/query", json={"query": "q", "stream": True}, headers=AUTH) as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            raw = "".join(r.iter_text())
    events = [line[len("event: "):].strip() for line in raw.splitlines() if line.startswith("event: ")]
    assert events[0] == "start" and events[-1] == "done"
    assert {"route", "tool_call", "tool_result", "token"} <= set(events)
    data_lines = [line[len("data: "):] for line in raw.splitlines() if line.startswith("data: ")]
    assert json.loads(data_lines[-1])["answer"] == "스트림 답변"


def test_api_servers_tools_and_direct_call(api):
    with api([]) as client:
        servers = client.get("/v1/servers", headers=AUTH)
        assert servers.status_code == 200
        assert [s["id"] for s in servers.json()["servers"]] == ["law", "kosis"]
        tools = client.get("/v1/tools?server=law", headers=AUTH).json()
        assert tools["tools"][0]["name"] == "law__search_law"
        assert client.get("/v1/tools?server=ghost", headers=AUTH).status_code == 404
        r = client.post("/v1/tools/call", json={"server": "kosis", "tool": "kosis_search", "arguments": {}}, headers=AUTH)
        assert r.status_code == 200 and r.json()["text"] == "청년 실업률 6.0%"
        assert client.get("/readyz").json()["available_servers"] == ["law", "kosis"]


async def test_deadline_enforced_during_slow_stream():
    import asyncio

    from mcp_hub.llm.base import LLMResponse, TextDelta

    class SlowLLM(FakeLLM):
        """첫 단계는 끝없이 생각만 하는(빈 heartbeat) 스트림, 강제 최종 답변은 정상."""

        def __init__(self):
            super().__init__([])
            self.calls = 0

        async def stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                while True:
                    await asyncio.sleep(0.01)
                    yield TextDelta("")
            yield TextDelta("모은 결과로 답함")
            yield LLMResponse(content="모은 결과로 답함")

    hub = make_hub(SlowLLM())
    hub.orchestrator.timeout_s = 0.2
    events = await asyncio.wait_for(collect(hub, QueryRequest(query="q")), timeout=5)
    done = events[-1].data
    assert done["finish_reason"] == "timeout"
    assert done["answer"] == "모은 결과로 답함"


def test_log_redaction():
    import logging

    from mcp_hub.main import RedactSecrets

    rec = logging.LogRecord("httpx", logging.INFO, "", 0, "POST %s 200", ("https://h.app/mcp/t/FAKEtoken0123456789abcdefghijklmnopqrstuv",), None)
    RedactSecrets().filter(rec)
    assert rec.getMessage() == "POST https://h.app/mcp/t/*** 200"

    rec = logging.LogRecord("x", logging.INFO, "", 0, "GET https://mcp.gomdori.app/law?oc=myoc123&q=1 failed", None, None)
    RedactSecrets().filter(rec)
    assert rec.getMessage() == "GET https://mcp.gomdori.app/law?oc=***&q=1 failed"


async def test_duplicate_tool_call_is_not_executed_again():
    from mcp_hub.llm.base import LLMResponse, ToolCall, Usage

    same = {"query": "청년고용특별법"}
    llm = FakeLLM(
        [
            tool_step("law__search_law", same, "c1"),
            LLMResponse(content="", tool_calls=[ToolCall("c2", "law__search_law", dict(same))], usage=Usage()),
            text_step("끝"),
        ]
    )
    hub = make_hub(llm)
    events = await collect(hub, QueryRequest(query="q"))
    done = events[-1].data
    assert hub.clients["law"].calls == [("search_law", same)]  # 실제 호출은 한 번
    assert [t["error"] for t in done["tool_calls"]] == [None, "duplicate call"]
    assert len(done["sources"]) == 1
    dup_msg = llm.stream_calls[2]["messages"][-1]
    assert dup_msg["role"] == "tool" and "이미 호출" in dup_msg["content"]


async def test_call_differing_only_in_result_size_is_duplicate():
    # 같은 검색어로 limit 만 바꾼 재호출(20 → 100)은 실행하지 않는다. 다른 인자가 바뀌면 실행한다.
    from mcp_hub.llm.base import LLMResponse, ToolCall, Usage

    first = {"query": "근로시간", "limit": 20}
    llm = FakeLLM(
        [
            tool_step("law__search_law", first, "c1"),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall("c2", "law__search_law", {"query": "근로시간", "limit": 100}),
                    ToolCall("c3", "law__search_law", {"query": "연장근로", "limit": 100}),
                ],
                usage=Usage(),
            ),
            text_step("끝"),
        ]
    )
    hub = make_hub(llm)
    events = await collect(hub, QueryRequest(query="q", servers=["law"]))
    done = events[-1].data
    assert hub.clients["law"].calls == [("search_law", first), ("search_law", {"query": "연장근로", "limit": 100})]
    assert [t["error"] for t in done["tool_calls"]] == [None, "duplicate call", None]
    dup_msg = next(m for m in llm.stream_calls[2]["messages"] if m.get("tool_call_id") == "c2")
    assert "결과 개수" in dup_msg["content"]


async def test_steps_and_timeout_scale_with_routed_servers():
    # 서버 2개로 라우팅 → 기본 4 + 1 = 5단계까지 허용
    steps = [tool_step("law__search_law", {"query": f"q{i}"}, f"c{i}") for i in range(5)] + [text_step("마무리")]
    llm = FakeLLM(steps, route_json='{"servers": ["law", "kosis"], "reason": "복합"}')
    hub = make_hub(llm, max_steps=4)
    events = await collect(hub, QueryRequest(query="q"))
    route = next(e for e in events if e.type == "route").data
    assert route["max_steps"] == 5
    done = events[-1].data
    assert done["usage"]["steps"] == 5 and done["finish_reason"] == "max_steps"


async def test_heavy_tools_only_exposed_for_matching_queries():
    llm = FakeLLM([text_step("a"), text_step("b")], route_json='{"servers": ["law"]}')
    hub = make_hub(llm)
    law = hub.clients["law"]
    law._tools["explore_issue"] = "무거운 결과"
    law.config = law.config.model_copy(update={"heavy_tools": ["explore_issue"], "heavy_tool_keywords": ["경과"]})
    hub.catalog.invalidate("law")

    await collect(hub, QueryRequest(query="청년고용 법안 현황"))
    names = [t["function"]["name"] for t in llm.stream_calls[0]["tools"]]
    assert "law__explore_issue" not in names and "law__search_law" in names

    await collect(hub, QueryRequest(query="청년고용 법안 심사 경과"))
    names = [t["function"]["name"] for t in llm.stream_calls[1]["tools"]]
    assert "law__explore_issue" in names


async def test_answer_is_not_post_processed():
    # 한자 교정 단계(script_fix)는 제거했다: 답은 모델이 쓴 그대로 나가고 마무리 LLM 호출이 없다
    answer = "근로기준법 요약\n### 📌立法目的 (제1조)\n끝."
    llm = FakeLLM([text_step(answer)])
    hub = make_hub(llm)
    events = await collect(hub, QueryRequest(query="q", servers=["law"]))
    assert events[-1].data["answer"] == answer
    assert "answer_reset" not in [e.type for e in events]
    assert llm.chat_calls == 0  # 서버를 지정했으므로 라우팅 호출도 없음


async def test_tool_call_limit_per_request():
    # 같은 도구를 검색어만 바꿔 계속 부르는 것을 servers.yaml 의 tool_call_limits 로 막는다
    llm = FakeLLM(
        [
            tool_step("law__search_law", {"query": "저출산"}, "c1"),
            tool_step("law__search_law", {"query": "저출산 대응"}, "c2"),
            tool_step("law__search_law", {"query": "저출산 정책"}, "c3"),
            text_step("끝"),
        ]
    )
    hub = make_hub(llm)
    hub.clients["law"].config.tool_call_limits = {"search_law": 2}
    events = await collect(hub, QueryRequest(query="q", servers=["law"]))
    done = events[-1].data
    assert [q for _, q in hub.clients["law"].calls] == [{"query": "저출산"}, {"query": "저출산 대응"}]
    assert [t["error"] for t in done["tool_calls"]] == [None, None, "call limit"]
    limit_msg = next(m for m in llm.stream_calls[3]["messages"] if m.get("tool_call_id") == "c3")
    assert "2회" in limit_msg["content"] and "지금까지의 결과" in limit_msg["content"]


def multi_step(*calls: tuple[str, dict, str]) -> LLMResponse:
    return LLMResponse(content="", tool_calls=[ToolCall(cid, name, args) for name, args, cid in calls], usage=Usage())


async def test_total_tool_call_limit_skips_extra_parallel_calls_and_finishes():
    # 한 단계에 여러 도구를 한꺼번에 불러도 요청 전체에서 실제 실행은 max_tool_calls 회까지
    llm = FakeLLM(
        [
            multi_step(("law__search_law", {"query": "a"}, "c1"), ("law__search_law", {"query": "b"}, "c2")),
            multi_step(("law__search_law", {"query": "c"}, "c3"), ("law__search_law", {"query": "d"}, "c4")),
            text_step("모은 결과로 답함"),
        ]
    )
    hub = make_hub(llm, max_steps=6, agent_max_tool_calls=3)
    events = await collect(hub, QueryRequest(query="q", servers=["law"]))
    done = events[-1].data
    assert len(hub.clients["law"].calls) == 3
    assert [t["error"] for t in done["tool_calls"]] == [None, None, None, "total call limit"]
    # 한도에 닿으면 다음 단계에서 도구 없이 마무리한다(정상 답변, 예외 없음)
    assert done["finish_reason"] == "max_steps" and done["answer"] == "모은 결과로 답함"
    assert llm.stream_calls[-1]["tools"] is None
    assert "전체 도구 호출 한도" in next(m for m in llm.stream_calls[-1]["messages"] if m.get("tool_call_id") == "c4")["content"]


async def test_tool_blocked_after_consecutive_transport_errors():
    llm = FakeLLM(
        [
            tool_step("law__search_law", {"query": "a"}, "c1"),
            tool_step("law__search_law", {"query": "b"}, "c2"),
            multi_step(("law__search_law", {"query": "c"}, "c3"), ("kosis__kosis_search", {"query": "x"}, "c4")),
            text_step("법령 없이 답함"),
        ],
        route_json='{"servers": ["law", "kosis"]}',
    )
    hub = make_hub(llm, max_steps=6)
    hub.clients["law"].fail_tools = {"search_law"}
    events = await collect(hub, QueryRequest(query="q"))
    done = events[-1].data
    assert [t["error"] for t in done["tool_calls"]] == ["timeout", "timeout", "tool blocked", None]
    assert len(hub.clients["law"].calls) == 2  # 세 번째는 서버로 보내지 않음
    assert hub.clients["kosis"].calls == [("kosis_search", {"query": "x"})]  # 다른 도구는 그대로
    assert done["finish_reason"] == "stop"


async def test_error_counter_resets_on_success_and_ignores_tool_error_results():
    llm = FakeLLM(
        [
            tool_step("law__search_law", {"query": "a"}, "c1"),  # 연결 실패 1
            tool_step("law__search_law", {"query": "b"}, "c2"),  # 성공 → 0
            tool_step("law__search_law", {"query": "c"}, "c3"),  # 연결 실패 1
            tool_step("kosis__kosis_search", {"query": "x"}, "c4"),  # 오류 결과(인자 문제)는 세지 않음
            tool_step("kosis__kosis_search", {"query": "y"}, "c5"),
            tool_step("kosis__kosis_search", {"query": "z"}, "c6"),
            text_step("끝"),
        ],
        route_json='{"servers": ["law", "kosis"]}',
    )
    hub = make_hub(llm, max_steps=8)
    law, kosis = hub.clients["law"], hub.clients["kosis"]
    real_call = law.call_tool

    async def flaky(name, arguments):
        if arguments["query"] in ("a", "c"):
            law.calls.append((name, arguments))
            raise MCPCallError("timeout")
        return await real_call(name, arguments)

    law.call_tool = flaky
    kosis.error_tools = {"kosis_search"}
    events = await collect(hub, QueryRequest(query="q"))
    errors = [t["error"] for t in events[-1].data["tool_calls"]]
    assert "tool blocked" not in errors
    assert len(law.calls) == 3 and len(kosis.calls) == 3


async def test_guardrails_can_be_disabled():
    llm = FakeLLM(
        [
            multi_step(*[("law__search_law", {"query": q}, f"c{i}") for i, q in enumerate("abcd")]),
            text_step("끝"),
        ]
    )
    hub = make_hub(llm, agent_max_tool_calls=0, agent_max_consecutive_tool_errors=0)
    hub.clients["law"].fail_tools = {"search_law"}
    events = await collect(hub, QueryRequest(query="q", servers=["law"]))
    assert len(hub.clients["law"].calls) == 4


async def test_total_tool_call_limit_scales_with_routed_servers():
    # 서버 2개로 라우팅 → 3 + 1×2 = 5회까지 실행
    calls = [("law__search_law", {"query": q}, f"c{i}") for i, q in enumerate("abcdef")]
    llm = FakeLLM([multi_step(*calls), text_step("끝")], route_json='{"servers": ["law", "kosis"]}')
    hub = make_hub(llm, agent_max_tool_calls=3, agent_tool_calls_per_extra_server=2)
    events = await collect(hub, QueryRequest(query="q"))
    errors = [t["error"] for t in events[-1].data["tool_calls"]]
    assert errors == [None] * 5 + ["total call limit"]
    assert "한도(5회)" in next(m for m in llm.stream_calls[-1]["messages"] if m.get("tool_call_id") == "c5")["content"]
