"""OpenAI 호환 엔드포인트(OpenRouter / Ollama / vLLM / LM Studio)로 LLM(Solar·Qwen 등)을 호출한다."""

from __future__ import annotations

import itertools
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from openai import AsyncOpenAI

from .base import LLMResponse, StreamItem, TextDelta, ToolCall, Usage
from .textproc import TagStripper, new_call_id, parse_arguments, parse_text_tool_calls, strip_hidden

log = logging.getLogger(__name__)

REQUEST_LOG_MODES = ("off", "summary", "full")
DEFAULT_REQUEST_LOG_PATH = "logs/llm_requests.jsonl"
PREVIEW_CHARS = 200


def _preview(text: Any, limit: int = PREVIEW_CHARS) -> str:
    s = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit] + "…"


class RequestLogger:
    """LLM 에 보낸 요청과 받은 응답을 남긴다(LLM_REQUEST_LOG).

    summary: 서버 로그에 호출마다 요청·응답 한 줄씩. full: 그에 더해 메시지 전체를 JSONL 파일에 한 줄씩.
    redact 는 파일에 쓰는 줄에도 적용한다(서버 로그는 main.RedactSecrets 필터가 가린다).
    """

    def __init__(self, mode: str = "off", path: str | Path = DEFAULT_REQUEST_LOG_PATH, redact: Callable[[str], str] | None = None):
        mode = (mode or "off").strip().lower()
        if mode not in REQUEST_LOG_MODES:
            raise ValueError(f"LLM_REQUEST_LOG must be one of {REQUEST_LOG_MODES}: {mode!r}")
        self.mode = mode
        self.path = Path(path)
        self.redact = redact or (lambda s: s)
        self._seq = itertools.count(1)

    @property
    def enabled(self) -> bool:
        return self.mode != "off"

    def request(self, kw: dict[str, Any]) -> int:
        n = next(self._seq)
        if self.enabled:
            msgs = kw.get("messages") or []
            last = msgs[-1] if msgs else {}
            log.info(
                "LLM 요청 #%d model=%s messages=%d tools=%d stream=%s last[%s]=%s",
                n, kw.get("model"), len(msgs), len(kw.get("tools") or []), bool(kw.get("stream")),
                last.get("role", "-"), _preview(last.get("content") or last.get("tool_calls") or ""),
            )
        return n

    def response(self, n: int, kw: dict[str, Any], started: float, resp: LLMResponse | None = None, error: BaseException | None = None) -> None:
        if not self.enabled:
            return
        elapsed = round(time.monotonic() - started, 2)
        if error is not None:
            log.info("LLM 응답 #%d 실패 %.1fs %s: %s", n, elapsed, type(error).__name__, _preview(str(error)))
        else:
            assert resp is not None
            log.info(
                "LLM 응답 #%d %.1fs tokens=%d/%d tool_calls=%s content=%s",
                n, elapsed, resp.usage.prompt_tokens, resp.usage.completion_tokens,
                [c.name for c in resp.tool_calls], _preview(resp.content),
            )
        if self.mode != "full":
            return
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "n": n,
            "model": kw.get("model"),
            "params": {k: v for k, v in kw.items() if k not in ("messages", "tools", "model")},
            "messages": kw.get("messages"),
            "tools": [t.get("function", {}).get("name") for t in kw.get("tools") or []],
            "elapsed_s": elapsed,
        }
        if error is not None:
            record["error"] = f"{type(error).__name__}: {error}"
        else:
            assert resp is not None
            record["response"] = {
                "content": resp.content,
                "tool_calls": [{"name": c.name, "arguments": c.arguments} for c in resp.tool_calls],
            }
            record["usage"] = {"prompt_tokens": resp.usage.prompt_tokens, "completion_tokens": resp.usage.completion_tokens}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(self.redact(json.dumps(record, ensure_ascii=False, default=str)) + "\n")
        except OSError as exc:  # 기록 실패가 질의를 막지 않게 한다
            log.warning("LLM 요청 기록 실패: %s", exc)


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
        request_logger: RequestLogger | None = None,
    ):
        self.request_logger = request_logger or RequestLogger()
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
        kw = self._kwargs(messages, tools, json_mode)
        n, started = self.request_logger.request(kw), time.monotonic()
        try:
            result = await self._chat(kw)
        except Exception as exc:
            self.request_logger.response(n, kw, started, error=exc)
            raise
        self.request_logger.response(n, kw, started, result)
        return result

    async def _chat(self, kw: dict[str, Any]) -> LLMResponse:
        resp = await self.client.chat.completions.create(**kw)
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
        kw = self._kwargs(messages, tools, stream=True)
        n, started = self.request_logger.request(kw), time.monotonic()
        try:
            async for item in self._stream(kw):
                if isinstance(item, LLMResponse):
                    self.request_logger.response(n, kw, started, item)
                yield item
        except Exception as exc:
            self.request_logger.response(n, kw, started, error=exc)
            raise

    async def _stream(self, kw: dict[str, Any]) -> AsyncIterator[StreamItem]:
        stripper = TagStripper()
        visible: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        usage = Usage()
        stream = await self.client.chat.completions.create(**kw)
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
