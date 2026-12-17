"""LLM_REQUEST_LOG: LLM 에 보낸 요청·응답 기록 (가짜 OpenAI 클라이언트, 네트워크 없음)."""

import json
import logging
from types import SimpleNamespace

import pytest

from mcp_hub.llm.base import LLMResponse, TextDelta
from mcp_hub.llm.openai_compat import OpenAICompatLLM, RequestLogger
from mcp_hub.main import _llm_log_redactor, build_llm
from mcp_hub.settings import Settings

QUESTION = "근로기준법 제60조 연차 유급휴가 내용을 알려줘"
TOOLS = [{"type": "function", "function": {"name": "law__search_law", "description": "", "parameters": {"type": "object"}}}]


def _completion(content="", tool_calls=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=SimpleNamespace(prompt_tokens=120, completion_tokens=7))


class FakeCompletions:
    def __init__(self, result=None, error=None, chunks=None):
        self.result, self.error, self.chunks = result, error, chunks
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        if kw.get("stream"):
            async def gen():
                for c in self.chunks:
                    yield c
            return gen()
        return self.result


def _llm(tmp_path, mode, completions, redact=None):
    llm = OpenAICompatLLM(
        base_url="http://example.invalid/v1", model="qwen/test", api_key="k",
        request_logger=RequestLogger(mode, tmp_path / "llm.jsonl", redact=redact),
    )
    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return llm


def _records(tmp_path):
    path = tmp_path / "llm.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


async def test_off_logs_nothing(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="mcp_hub.llm.openai_compat")
    llm = _llm(tmp_path, "off", FakeCompletions(_completion("서울")))
    await llm.chat([{"role": "user", "content": QUESTION}])
    assert not [r for r in caplog.records if "LLM 요청" in r.getMessage()]
    assert _records(tmp_path) == []


async def test_summary_logs_request_and_response_lines(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="mcp_hub.llm.openai_compat")
    tc = SimpleNamespace(id="c1", function=SimpleNamespace(name="law__search_law", arguments='{"query": "근로기준법"}'))
    llm = _llm(tmp_path, "summary", FakeCompletions(_completion("", [tc])))
    await llm.chat([{"role": "system", "content": "sys"}, {"role": "user", "content": QUESTION}], tools=TOOLS)
    msgs = [r.getMessage() for r in caplog.records]
    req = next(m for m in msgs if m.startswith("LLM 요청 #1"))
    assert "model=qwen/test" in req and "messages=2" in req and "tools=1" in req and QUESTION in req
    res = next(m for m in msgs if m.startswith("LLM 응답 #1"))
    assert "tokens=120/7" in res and "law__search_law" in res
    assert _records(tmp_path) == []  # summary 는 파일을 쓰지 않는다


async def test_full_writes_messages_and_response_with_redaction(tmp_path):
    secret_link = "https://example.invalid/mcp/" + "A" * 40
    messages = [{"role": "user", "content": QUESTION}, {"role": "tool", "content": f"출처 {secret_link}"}]
    llm = _llm(tmp_path, "full", FakeCompletions(_completion("제60조는 …")), redact=_llm_log_redactor(Settings(_env_file=None)))
    await llm.chat(messages, tools=TOOLS)
    (rec,) = _records(tmp_path)
    assert rec["n"] == 1 and rec["model"] == "qwen/test"
    assert rec["messages"][0]["content"] == QUESTION
    assert rec["tools"] == ["law__search_law"]
    assert rec["response"]["content"] == "제60조는 …"
    assert rec["usage"] == {"prompt_tokens": 120, "completion_tokens": 7}
    raw = (tmp_path / "llm.jsonl").read_text(encoding="utf-8")
    assert "A" * 40 not in raw and "/***" in raw


async def test_full_redacts_llm_api_key(tmp_path):
    key = "sk-or-v1-" + "x" * 40
    redact = _llm_log_redactor(Settings(_env_file=None, llm_api_key=key))
    llm = _llm(tmp_path, "full", FakeCompletions(_completion("ok")), redact=redact)
    await llm.chat([{"role": "user", "content": f"키는 {key} 야"}])
    assert key not in (tmp_path / "llm.jsonl").read_text(encoding="utf-8")


async def test_full_records_error_and_reraises(tmp_path):
    llm = _llm(tmp_path, "full", FakeCompletions(error=RuntimeError("402 Payment Required")))
    with pytest.raises(RuntimeError):
        await llm.chat([{"role": "user", "content": QUESTION}])
    (rec,) = _records(tmp_path)
    assert "402" in rec["error"] and "response" not in rec


async def test_stream_is_logged_once_after_final_response(tmp_path):
    def chunk(text):
        delta = SimpleNamespace(content=text, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)

    usage_chunk = SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=50, completion_tokens=2))
    llm = _llm(tmp_path, "full", FakeCompletions(chunks=[chunk("서"), chunk("울"), usage_chunk]))
    items = [i async for i in llm.stream([{"role": "user", "content": "수도?"}])]
    assert isinstance(items[-1], LLMResponse) and any(isinstance(i, TextDelta) for i in items)
    (rec,) = _records(tmp_path)
    assert rec["params"]["stream"] is True and rec["response"]["content"] == "서울"
    assert rec["usage"] == {"prompt_tokens": 50, "completion_tokens": 2}


def test_invalid_mode_rejected():
    with pytest.raises(ValueError):
        build_llm(Settings(_env_file=None, llm_request_log="verbose"))
