import json
import pytest
from fastapi.testclient import TestClient

from mcp_hub.agent.executor import ToolExecutor
from mcp_hub.connectors.client import ServerHealth
from mcp_hub.connectors.registry import ServerConfig
from mcp_hub.connectors.resilience import CircuitBreaker
from mcp_hub.hub import Hub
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


MIXED_ANSWER = "근로기준법 요약\n### 📌立法目的 (제1조)\n끝."
FIX_JSON = json.dumps({"replacements": {"立法目的": "입법 목적"}}, ensure_ascii=False)


async def test_mixed_chinese_answer_is_fixed_and_streamed_again():
    llm = FakeLLM([text_step(MIXED_ANSWER)], fix_json=FIX_JSON)
    hub = make_hub(llm)
    events = await collect(hub, QueryRequest(query="q", servers=["law"]))
    done = events[-1].data
    assert done["answer"] == "근로기준법 요약\n### 📌입법 목적 (제1조)\n끝."
    # SSE: 섞인 답을 이미 token 으로 보냈으므로 answer_reset 뒤에 고친 답 전체를 다시 보낸다
    kinds = [e.type for e in events]
    i = kinds.index("answer_reset", kinds.index("token"))
    assert events[i + 1].type == "token" and events[i + 1].data["text"] == done["answer"]
    assert done["usage"]["prompt_tokens"] >= 30  # 교정 호출 사용량 포함


async def test_script_fix_skipped_for_other_language_and_when_disabled():
    for req_kw, settings_kw in (({"options": {"language": "en"}}, {}), ({}, {"answer_script_fix": False})):
        llm = FakeLLM([text_step(MIXED_ANSWER)], fix_json=FIX_JSON)
        hub = make_hub(llm, **settings_kw)
        events = await collect(hub, QueryRequest(query="q", servers=["law"], **req_kw))
        assert events[-1].data["answer"] == MIXED_ANSWER
        assert llm.fix_calls == []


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


def make_library_hub(llm, **settings_kw):
    hub = make_hub(llm, **settings_kw)
    lib = FakeMCPClient("library", {"browser_click": "클릭됨"})
    lib.config = ServerConfig(id="library", name="library", url="https://x", description="도서관", keywords=["도서관"], session_mode="per_request")
    lib.health = ServerHealth(status="healthy", instructions="library 사용법")
    lib.breaker = CircuitBreaker()
    hub.clients["library"] = lib
    hub.catalog.set_sources(hub.clients)
    hub._executor = ToolExecutor(hub.clients, per_request_servers={"library"})
    return hub, lib


def _library_req():
    return QueryRequest(query="도서관 책 예약", servers=["library"])


async def test_orchestrator_closes_request_session_on_done():
    llm = FakeLLM([
        tool_step("library__browser_click", {"ref": "a"}, "c1"),
        tool_step("library__browser_click", {"ref": "b"}, "c2"),
        text_step("완료"),
    ])
    hub, lib = make_library_hub(llm)
    seen_closed_at_done = []
    async for ev in hub.orchestrator.run(_library_req(), request_id="r"):
        if ev.type == "done":
            seen_closed_at_done.append(lib.closed)
    assert lib.opened == 1 and lib.closed == 1 and lib.direct_calls == 0
    assert len(lib.session_calls) == 2
    assert seen_closed_at_done == [1]  # done 이전에 이미 닫혔다


async def test_orchestrator_closes_request_session_when_consumer_stops_early():
    llm = FakeLLM([tool_step("library__browser_click", {"ref": "a"}), text_step("완료")])
    hub, lib = make_library_hub(llm)
    gen = hub.orchestrator.run(_library_req(), request_id="r")
    async for ev in gen:
        if ev.type == "tool_result":
            break
    await gen.aclose()
    assert lib.opened == 1 and lib.closed == 1


async def test_orchestrator_closes_request_session_on_timeout():
    import asyncio

    llm = FakeLLM([tool_step("library__browser_click", {"ref": "a"}), text_step("unused"), text_step("마무리")])
    hub, lib = make_library_hub(llm)
    lib.session_delay = 0.2
    hub.orchestrator.timeout_s = 0.1
    events = await asyncio.wait_for(collect(hub, _library_req()), timeout=5)
    assert events[-1].data["finish_reason"] == "timeout"
    assert lib.opened == 1 and lib.closed == 1


async def test_orchestrator_closes_request_session_on_exception():
    llm = FakeLLM([tool_step("library__browser_click", {"ref": "a"})])  # 두 번째 LLM 호출에서 IndexError
    hub, lib = make_library_hub(llm)
    events = await collect(hub, _library_req())
    assert events[-1].data["finish_reason"] == "error"
    assert lib.opened == 1 and lib.closed == 1


async def test_done_and_events_have_no_secret():
    secret = "pw-fake-1234"
    llm = FakeLLM([tool_step("law__search_law", {"query": "{{GMLIB_PW}}"}), text_step("끝")])
    hub = make_hub(llm)
    hub.clients["law"]._tools["search_law"] = f"결과 {secret}"
    hub._executor = ToolExecutor(hub.clients, secrets={"law": {"GMLIB_PW": secret}})
    events = await collect(hub, QueryRequest(query="연차휴가 규정?"))
    blob = json.dumps([e.data for e in events], ensure_ascii=False)
    assert secret not in blob and "{{GMLIB_PW}}" in blob
    assert hub.clients["law"].calls[0][1]["query"] == secret
    assert secret not in json.dumps(llm.stream_calls[1]["messages"], ensure_ascii=False)


async def test_server_max_steps_overrides_default():
    steps = [tool_step("library__browser_click", {"ref": f"r{i}"}, f"c{i}") for i in range(6)] + [text_step("완료")]
    hub, lib = make_library_hub(FakeLLM(steps), max_steps=4)
    lib.config.max_steps = 20
    events = await collect(hub, _library_req())
    route = next(e for e in events if e.type == "route").data
    assert route["max_steps"] == 20
    done = events[-1].data
    assert done["finish_reason"] == "stop" and len(lib.session_calls) == 6


async def test_server_max_steps_not_applied_when_not_routed():
    hub, lib = make_library_hub(FakeLLM([text_step("끝")]), max_steps=4)
    lib.config.max_steps = 20
    events = await collect(hub, QueryRequest(query="q", servers=["law"]))
    assert next(e for e in events if e.type == "route").data["max_steps"] == 4


async def test_server_agent_timeout_extends_deadline():
    import time

    hub, lib = make_library_hub(FakeLLM([text_step("끝")]), max_steps=4)
    hub.orchestrator.timeout_s = 10
    lib.config.agent_timeout_s = 500
    t0 = time.monotonic()
    captured = {}
    orig = hub.orchestrator._consume

    async def spy(messages, tools, deadline, *a, **kw):
        captured["d"] = deadline - t0
        async for ev in orig(messages, tools, deadline, *a, **kw):
            yield ev

    hub.orchestrator._consume = spy
    await collect(hub, _library_req())
    assert 480 < captured["d"] < 520


async def test_repeat_guard_off_allows_same_args_twice():
    hub, lib = make_library_hub(
        FakeLLM([
            tool_step("library__browser_snapshot", {}, "c1"),
            tool_step("library__browser_snapshot", {}, "c2"),
            text_step("끝"),
        ])
    )
    lib._tools["browser_snapshot"] = "스냅샷"
    lib.config.repeat_call_guard = False
    events = await collect(hub, _library_req())
    assert len(lib.session_calls) == 2
    assert all(t["error"] is None for t in events[-1].data["tool_calls"])


async def test_repeat_guard_default_blocks_same_args():
    hub, lib = make_library_hub(
        FakeLLM([
            tool_step("library__browser_snapshot", {}, "c1"),
            tool_step("library__browser_snapshot", {}, "c2"),
            text_step("끝"),
        ])
    )
    lib._tools["browser_snapshot"] = "스냅샷"
    await collect(hub, _library_req())
    assert len(lib.session_calls) == 1


async def test_repeat_guard_off_still_respects_tool_call_limits():
    hub, lib = make_library_hub(
        FakeLLM([tool_step("library__browser_click", {"ref": "a"}, f"c{i}") for i in range(3)] + [text_step("끝")])
    )
    lib.config.repeat_call_guard = False
    lib.config.tool_call_limits = {"browser_click": 2}
    events = await collect(hub, _library_req())
    assert len(lib.session_calls) == 2
    assert [t["error"] for t in events[-1].data["tool_calls"]] == [None, None, "call limit"]


def test_tools_call_endpoint_refuses_non_passthrough_server():
    from tests.unit.test_gateway import _add_library

    hub = make_hub(FakeLLM([]))
    lib = _add_library(hub)
    with TestClient(create_app(hub.settings, hub=hub, warm_up=False)) as client:
        r = client.post("/v1/tools/call", json={"server": "library", "tool": "browser_click", "arguments": {}}, headers=AUTH)
    assert r.status_code == 403 and "ask_public_data" in r.json()["detail"]
    assert lib.calls == []


# ── stop_on_result ──
from mcp_hub.connectors.registry import StopRule  # noqa: E402
from mcp_hub.llm.base import LLMResponse, ToolCall, Usage  # noqa: E402

_STOP = [StopRule(pattern=r"^- Page URL: (?!https://ok\.example/)", reason="허용되지 않은 페이지")]
_BAD = "### Page\n- Page URL: https://x.example/detail\n"


def make_stop_hub(llm, click_text, rules=None, drop_lines=None, delay=0.0):
    hub, lib = make_library_hub(llm)
    lib._tools["browser_click"] = click_text
    lib.session_delay = delay
    hub._executor = ToolExecutor(
        hub.clients,
        per_request_servers={"library"},
        result_drop_lines={"library": drop_lines} if drop_lines else None,
        stop_on_result={"library": rules or _STOP},
    )
    return hub, lib


def _multi(*calls):
    return LLMResponse(content="", tool_calls=[ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(calls)], usage=Usage(100, 20))


def _tool_msgs(llm):
    return [m["content"] for m in llm.stream_calls[-1]["messages"] if m.get("role") == "tool"]


async def test_stop_on_result_blocks_further_calls_to_server():
    llm = FakeLLM([
        tool_step("library__browser_click", {"ref": "a"}, "c1"),
        tool_step("library__browser_click", {"ref": "b"}, "c2"),
        text_step("멈춤"),
    ])
    hub, lib = make_stop_hub(llm, _BAD)
    events = await collect(hub, _library_req())
    assert len(lib.session_calls) == 1
    msgs = _tool_msgs(llm)
    assert len(msgs) == 2 and all("[Hub 중단] 허용되지 않은 페이지" in m for m in msgs)
    assert "더 쓸 수 없습니다" in msgs[1]
    assert events[-1].type == "done"


async def test_stop_on_result_blocks_rest_of_same_step():
    llm = FakeLLM([
        _multi(*[("library__browser_click", {"ref": r}) for r in "abc"]),
        text_step("멈춤"),
    ])
    hub, lib = make_stop_hub(llm, _BAD, delay=0.05)
    await collect(hub, _library_req())
    assert len(lib.session_calls) == 1
    assert sum("[Hub 중단]" in m for m in _tool_msgs(llm)) == 3


async def test_stop_on_result_other_servers_continue():
    llm = FakeLLM([
        tool_step("library__browser_click", {"ref": "a"}, "c1"),
        _multi(("library__browser_click", {"ref": "b"}), ("law__search_law", {"query": "법"})),
        text_step("완료"),
    ])
    hub, lib = make_stop_hub(llm, _BAD)
    law = hub.clients["law"]
    events = await collect(hub, QueryRequest(query="도서관 책 예약", servers=["library", "law"]))
    assert len(lib.session_calls) == 1
    assert len(law.calls) == 1
    assert events[-1].data["finish_reason"] == "stop"


async def test_stop_on_result_checks_raw_text_before_drop_lines():
    import re

    llm = FakeLLM([tool_step("library__browser_click", {"ref": "a"}), text_step("멈춤")])
    hub, lib = make_stop_hub(llm, _BAD + "본문", drop_lines=[re.escape("- Page URL: ") ])
    await collect(hub, _library_req())
    msg = _tool_msgs(llm)[0]
    assert "Page URL" not in msg and "[Hub 중단]" in msg  # 줄은 지워졌지만 원문으로 매치됐다


async def test_stop_on_result_done_has_error_once():
    llm = FakeLLM([
        tool_step("library__browser_click", {"ref": "a"}, "c1"),
        tool_step("library__browser_click", {"ref": "b"}, "c2"),
        text_step("멈춤"),
    ])
    hub, _ = make_stop_hub(llm, _BAD)
    events = await collect(hub, _library_req())
    errs = [e for e in events[-1].data["errors"] if e["message"].startswith("stopped:")]
    assert errs == [{"server": "library", "message": "stopped: 허용되지 않은 페이지"}]


async def test_stop_on_result_no_match_runs_normally():
    llm = FakeLLM([
        tool_step("library__browser_click", {"ref": "a"}, "c1"),
        tool_step("library__browser_click", {"ref": "b"}, "c2"),
        text_step("완료"),
    ])
    hub, lib = make_stop_hub(llm, "### Page\n- Page URL: https://ok.example/x\n")
    events = await collect(hub, _library_req())
    assert len(lib.session_calls) == 2
    assert not any(e["message"].startswith("stopped:") for e in events[-1].data["errors"])


def test_invalid_stop_pattern_rejected():
    with pytest.raises(ValueError, match="stop_on_result"):
        ServerConfig(id="x", name="x", url="https://x", stop_on_result=[{"pattern": "(", "reason": "r"}])
