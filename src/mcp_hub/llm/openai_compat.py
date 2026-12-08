"""OpenAI 호환 엔드포인트(Ollama / vLLM / LM Studio)로 로컬 Qwen 을 호출한다."""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

from openai import AsyncOpenAI

from .base import LLMResponse, StreamItem, TextDelta, ToolCall, Usage
from .textproc import TagStripper, new_call_id, parse_arguments, parse_text_tool_calls, strip_hidden

log = logging.getLogger(__name__)


class OpenAICompatLLM:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "ollama",
        temperature: float = 0.2,
        timeout_s: float = 180,
        max_tokens: int | None = 4096,
        reasoning_effort: str | None = None,
        extra_body: dict[str, Any] | None = None,
    ):
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self.extra_body = extra_body
        self.client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none", timeout=timeout_s, max_retries=1)

    def _kwargs(self, messages, tools, json_mode=False, stream=False) -> dict[str, Any]:
        kw: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature}
        if self.max_tokens:
            kw["max_tokens"] = self.max_tokens
        if self.reasoning_effort:
            kw["reasoning_effort"] = self.reasoning_effort
        if tools:
            kw["tools"] = tools
            kw["tool_choice"] = "auto"
        if json_mode:
            kw["response_format"] = {"type": "json_object"}
        if stream:
            kw["stream"] = True
            kw["stream_options"] = {"include_usage": True}
        if self.extra_body:
            kw["extra_body"] = self.extra_body
        return kw

    @staticmethod
    def _finalize(content: str, raw_calls: list[dict[str, Any]], usage: Usage, stripper: TagStripper | None = None) -> LLMResponse:
        if stripper is None:
            content, stripper = strip_hidden(content)
        calls: list[ToolCall] = []
        for rc in raw_calls:
            args, err = parse_arguments(rc.get("arguments"))
            calls.append(
                ToolCall(
                    id=rc.get("id") or new_call_id(),
                    name=rc.get("name") or "",
                    arguments=args,
                    raw_arguments=rc.get("arguments") if isinstance(rc.get("arguments"), str) else json.dumps(args, ensure_ascii=False),
                    parse_error=err,
                )
            )
        if not calls:
            calls = parse_text_tool_calls(stripper.captured.get("tool_call", []))
        return LLMResponse(content=content.strip(), tool_calls=[c for c in calls if c.name], usage=usage)

    async def chat(self, messages, tools=None, json_mode=False) -> LLMResponse:
        resp = await self.client.chat.completions.create(**self._kwargs(messages, tools, json_mode))
        msg = resp.choices[0].message
        raw_calls = [
            {"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments}
            for tc in (msg.tool_calls or [])
        ]
        usage = Usage(
            prompt_tokens=getattr(resp.usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(resp.usage, "completion_tokens", 0) or 0,
        )
        return self._finalize(msg.content or "", raw_calls, usage)

    async def stream(self, messages, tools=None) -> AsyncIterator[StreamItem]:
        stripper = TagStripper()
        visible: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        usage = Usage()
        stream = await self.client.chat.completions.create(**self._kwargs(messages, tools, stream=True))
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = Usage(chunk.usage.prompt_tokens or 0, chunk.usage.completion_tokens or 0)
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            text = stripper.feed(delta.content) if delta.content else ""
            if text:
                visible.append(text)
            yield TextDelta(text)  # 빈 문자열이어도 보냄: 호출자의 시간 제한 검사용 heartbeat
            for tc in delta.tool_calls or []:
                idx = tc.index if tc.index is not None else len(calls)
                slot = calls.setdefault(idx, {"id": None, "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function:
                    if tc.function.name:
                        slot["name"] += tc.function.name
                    if tc.function.arguments:
                        slot["arguments"] += tc.function.arguments
        tail = stripper.flush()
        if tail:
            visible.append(tail)
            yield TextDelta(tail)
        yield self._finalize("".join(visible), [calls[i] for i in sorted(calls)], usage, stripper)
