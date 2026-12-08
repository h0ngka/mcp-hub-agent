from mcp_hub.llm.openai_compat import OpenAICompatLLM
from mcp_hub.llm.base import Usage
from mcp_hub.llm.textproc import TagStripper, extract_json_object, parse_arguments, strip_hidden


def test_strip_think_in_one_chunk():
    visible, s = strip_hidden("<think>고민</think>답변입니다")
    assert visible == "답변입니다"
    assert s.captured["think"] == ["고민"]


def test_strip_tags_split_across_chunks():
    s = TagStripper()
    chunks = ["안녕", "<thi", "nk>생각", "중</th", "ink>결", "과 <b>굵게</b>", "<tool_", 'call>{"name":"x"}</tool_call>끝']
    out = "".join(s.feed(c) for c in chunks) + s.flush()
    assert out == "안녕결과 <b>굵게</b>끝"
    assert s.captured["think"] == ["생각중"]
    assert s.captured["tool_call"] == ['{"name":"x"}']


def test_unclosed_think_is_hidden():
    visible, s = strip_hidden("<think>끝나지 않은 생각")
    assert visible == ""
    assert s.captured["think"] == ["끝나지 않은 생각"]


def test_lone_angle_bracket_passes_through():
    visible, _ = strip_hidden("a < b 그리고 x<y")
    assert visible == "a < b 그리고 x<y"


def test_extract_json_object():
    assert extract_json_object('설명\n```json\n{"servers": ["law"]}\n```') == {"servers": ["law"]}
    assert extract_json_object('앞말 {"a": {"b": "}"}} 뒷말') == {"a": {"b": "}"}}
    assert extract_json_object("없음") is None


def test_parse_arguments():
    assert parse_arguments('{"q": 1}') == ({"q": 1}, None)
    assert parse_arguments('"{\\"q\\": 1}"') == ({"q": 1}, None)
    assert parse_arguments("") == ({}, None)
    args, err = parse_arguments("{broken")
    assert args == {} and err


def test_finalize_parses_text_tool_calls():
    content = '<think>도구가 필요</think><tool_call>{"name": "law__search_law", "arguments": {"query": "근로기준법"}}</tool_call>'
    resp = OpenAICompatLLM._finalize(content, [], Usage())
    assert resp.content == ""
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "law__search_law"
    assert resp.tool_calls[0].arguments == {"query": "근로기준법"}


def test_finalize_native_tool_calls():
    resp = OpenAICompatLLM._finalize("", [{"id": "c1", "name": "kosis__kosis_search", "arguments": '{"keyword":"실업률"}'}], Usage())
    assert resp.tool_calls[0].id == "c1"
    assert resp.tool_calls[0].arguments == {"keyword": "실업률"}
