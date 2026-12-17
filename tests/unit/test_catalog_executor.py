import json

from mcp_hub.agent.executor import ToolExecutor, truncate
from mcp_hub.connectors.catalog import ToolCatalog, clean_schema, split_qualified, to_openai_tools
from mcp_hub.llm.base import ToolCall
from tests.fakes import FakeMCPClient


async def test_catalog_namespaces_and_errors():
    now = [0.0]
    cat = ToolCatalog(ttl_s=10, clock=lambda: now[0])
    law = FakeMCPClient("law", {"search_law": "r"})
    bad = FakeMCPClient("bad", {"x": "r"}, fail=True)
    cat.set_sources({"law": law, "bad": bad})

    entries, errors = await cat.get_tools(["law", "bad", "ghost"])
    assert [e.qualified_name for e in entries] == ["law__search_law"]
    assert errors == {"bad": "connection refused", "ghost": "unknown server"}
    assert cat.cached_count("law") == 1

    law._tools["get_law_text"] = "t"
    entries, _ = await cat.get_tools(["law"])
    assert len(entries) == 1  # 캐시 사용
    now[0] = 11
    entries, _ = await cat.get_tools(["law"])
    assert len(entries) == 2  # TTL 만료 후 갱신


def test_schema_and_openai_tools():
    schema = {"$schema": "x", "type": "object", "additionalProperties": False, "properties": {"q": {"type": "string"}}}
    assert clean_schema(schema) == {"type": "object", "properties": {"q": {"type": "string"}}}
    assert clean_schema(None) == {"type": "object", "properties": {}}
    assert split_qualified("law__search_law") == ("law", "search_law")
    assert split_qualified("a__b__c") == ("a", "b__c")


async def test_executor_parallel_and_guards():
    law = FakeMCPClient("law", {"search_law": "결과" * 10})
    down = FakeMCPClient("down", {"t": "x"}, fail=True)
    ex = ToolExecutor({"law": law, "down": down}, {"law": 5})
    allowed = {"law__search_law", "down__t"}
    calls = [
        ToolCall("1", "law__search_law", {"query": "근로기준법"}),
        ToolCall("2", "law__not_exposed", {}),
        ToolCall("3", "down__t", {}),
        ToolCall("4", "noseparator", {}),
        ToolCall("5", "law__search_law", {}, parse_error="invalid JSON"),
    ]
    r = await ex.run(calls, allowed)
    assert r[0].ok and r[0].text.startswith("결과결과결") and "생략" in r[0].text
    assert not r[1].ok and r[1].error == "tool not exposed"
    assert not r[2].ok and "connection refused" in r[2].error and r[2].transport_error
    assert not any(x.transport_error for x in (r[0], r[1], r[3], r[4]))  # 연결 실패만 연속 실패로 센다
    assert not r[3].ok and r[3].error == "unknown tool"
    assert not r[4].ok and "인자 오류" in r[4].text
    assert law.calls == [("search_law", {"query": "근로기준법"})]


def test_truncate():
    assert truncate("abc", 10) == "abc"
    assert truncate("abcdef", 3).startswith("abc\n…")


async def test_result_hints_appended():
    from mcp_hub.connectors.registry import ResultHint, ServerConfig

    cfg = ServerConfig(
        id="bill", name="b", url="u",
        result_hints=[ResultHint(tool="search_bills", contains='"returned_count": 0', hint="띄어쓰기 확인")],
    )
    bill = FakeMCPClient("bill", {"search_bills": '{"returned_count": 0}', "other": '{"returned_count": 0}'})
    ex = ToolExecutor({"bill": bill}, None, {"bill": cfg.hints_for})
    allowed = {"bill__search_bills", "bill__other"}
    r = await ex.run([ToolCall("1", "bill__search_bills", {}), ToolCall("2", "bill__other", {})], allowed)
    assert r[0].text.endswith("[Hub 안내] 띄어쓰기 확인")
    assert "Hub 안내" not in r[1].text


async def test_drop_fields_compacts_json_result_before_truncation():
    # bill search_bills: 들여쓰기된 JSON + 답에 쓰지 않는 필드 때문에 8000자에서 잘려 끝의 selection 안내가 사라졌다
    raw = json.dumps(
        {
            "results": [{"bill_no": str(i), "name": "법안", "source_hash": "f" * 64, "retrieved_at": "2026-12-09"} for i in range(30)],
            "selection": {"instruction": "not a completeness claim"},
        },
        ensure_ascii=False,
        indent=2,
    )
    bill = FakeMCPClient("bill", {"search_bills": raw})
    ex = ToolExecutor({"bill": bill}, {"bill": 2000}, result_drop_fields={"bill": ["source_hash", "retrieved_at"]})
    (r,) = await ex.run([ToolCall("1", "bill__search_bills", {})], {"bill__search_bills"})
    assert "source_hash" not in r.text and "retrieved_at" not in r.text
    assert "\n" not in r.text and r.text.count('"bill_no"') == 30  # 압축되어 잘리지 않음
    assert "selection" in r.text


async def test_drop_fields_leaves_non_json_text_alone():
    law = FakeMCPClient("law", {"get_law_text": "제1조(목적) source_hash 라는 글자"})
    ex = ToolExecutor({"law": law}, result_drop_fields={"law": ["source_hash"]})
    (r,) = await ex.run([ToolCall("1", "law__get_law_text", {})], {"law__get_law_text"})
    assert r.text == "제1조(목적) source_hash 라는 글자"


def test_truncate_message_does_not_push_requery():
    msg = truncate("가" * 50, 10)
    assert "생략" in msg and "다시 조회하세요" not in msg
