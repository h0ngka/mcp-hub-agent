"""Agent 루프: 라우팅 → (LLM tool-call ↔ MCP 실행)* → 최종 답변. 결과는 AgentEvent 스트림으로 낸다."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections import OrderedDict
from typing import Any, AsyncIterator, Protocol

from ..connectors.catalog import ToolEntry, to_openai_tools
from ..connectors.registry import ServerConfig
from ..llm.base import LLMClient, LLMResponse, TextDelta, ToolCall, Usage
from ..schemas import QueryRequest
from .events import AgentEvent
from .executor import ToolExecution, ToolExecutor
from .prompts import FORCE_FINAL, agent_system, tool_message_content
from .router import Router

log = logging.getLogger(__name__)


class HubView(Protocol):
    """Orchestrator 가 Hub 에서 필요로 하는 것만 정의 (테스트에서 쉽게 대체)."""

    def available_servers(self) -> list[ServerConfig]: ...

    def server_instructions(self, server_id: str) -> str | None: ...

    async def get_tools(self, server_ids: list[str]) -> tuple[list[ToolEntry], dict[str, str]]: ...

    @property
    def executor(self) -> ToolExecutor: ...


class SessionStore:
    """session_id 별 대화 히스토리(user/assistant 만). 인메모리 LRU."""

    def __init__(self, max_sessions: int = 500, max_turns: int = 10):
        self.max_sessions = max_sessions
        self.max_turns = max_turns
        self._data: OrderedDict[str, list[dict[str, str]]] = OrderedDict()

    def get(self, session_id: str) -> list[dict[str, str]]:
        if session_id in self._data:
            self._data.move_to_end(session_id)
        return list(self._data.get(session_id, []))

    def append(self, session_id: str, user: str, assistant: str) -> None:
        history = self._data.setdefault(session_id, [])
        history += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
        del history[: max(0, len(history) - self.max_turns * 2)]
        self._data.move_to_end(session_id)
        while len(self._data) > self.max_sessions:
            self._data.popitem(last=False)


DUPLICATE = "duplicate call"


# 결과 개수만 정하는 인자. 이것만 바꾼 재호출은 같은 검색의 반복으로 본다
# (예: 같은 검색어로 limit 20 → 100. 결과는 어차피 max_result_chars 로 잘린다).
# offset·page·cursor 처럼 다른 구간을 가져오는 인자는 여기에 넣지 않는다.
RESULT_SIZE_ARGS = frozenset({"limit", "max_results", "page_size", "per_page", "top_k", "num_results", "display"})


def _call_key(call: ToolCall, ignore: frozenset[str] = frozenset()) -> str:
    args = {k: v for k, v in call.arguments.items() if k not in ignore}
    return call.name + "|" + json.dumps(args, ensure_ascii=False, sort_keys=True)


def _duplicate_execution(call: ToolCall, first_call_id: str, size_only: bool = False) -> ToolExecution:
    server, _, tool = call.name.partition("__")
    if size_only:
        text = (
            f"이 요청에서 같은 도구를 결과 개수(limit 등)만 바꿔 이미 호출했습니다(call_id {first_call_id}). "
            "결과 개수를 늘려도 결과 길이 제한 때문에 더 보이지 않습니다. 앞의 결과로 답하거나, 검색어·조건을 바꿔 좁히세요."
        )
    else:
        text = (
            f"이 요청에서 같은 도구를 같은 인자로 이미 호출했습니다(call_id {first_call_id}). 결과는 앞의 도구 결과와 같습니다. "
            "검색어·정식 명칭·기간 등 인자를 바꾸거나 다른 도구를 쓰고, 더 찾을 방법이 없으면 지금까지의 결과로 답하세요."
        )
    return ToolExecution(
        call_id=call.id,
        qualified_name=call.name,
        server=server,
        tool=tool,
        arguments=call.arguments,
        ok=False,
        text=text,
        latency_ms=0,
        error=DUPLICATE,
    )


CALL_LIMIT = "call limit"


def _limit_execution(call: ToolCall, limit: int) -> ToolExecution:
    server, _, tool = call.name.partition("__")
    return ToolExecution(
        call_id=call.id,
        qualified_name=call.name,
        server=server,
        tool=tool,
        arguments=call.arguments,
        ok=False,
        text=(
            f"이 요청에서 {tool} 호출 한도({limit}회)에 도달해 실행하지 않았습니다. "
            "검색어만 바꿔 같은 주제를 더 찾지 말고, 지금까지의 결과로 답하세요. 결과가 전체가 아닐 수 있으면 그 점을 밝히세요."
        ),
        latency_ms=0,
        error=CALL_LIMIT,
    )


TOTAL_LIMIT = "total call limit"
TOOL_BLOCKED = "tool blocked"


def _skipped_execution(call: ToolCall, error: str, text: str) -> ToolExecution:
    server, _, tool = call.name.partition("__")
    return ToolExecution(
        call_id=call.id,
        qualified_name=call.name,
        server=server,
        tool=tool,
        arguments=call.arguments,
        ok=False,
        text=text,
        latency_ms=0,
        error=error,
    )


def _total_limit_execution(call: ToolCall, limit: int) -> ToolExecution:
    return _skipped_execution(
        call,
        TOTAL_LIMIT,
        f"이 요청의 전체 도구 호출 한도({limit}회)에 도달해 실행하지 않았습니다. "
        "더 이상 도구를 부르지 말고 지금까지의 결과로 답하세요. 확인하지 못한 부분은 밝히세요.",
    )


def _blocked_execution(call: ToolCall, failures: int) -> ToolExecution:
    return _skipped_execution(
        call,
        TOOL_BLOCKED,
        f"이 도구는 이 요청에서 {failures}번 연속 응답하지 않아(시간 초과·연결 오류) 일시적으로 사용할 수 없습니다. "
        "이 도구 없이 답하거나 다른 도구를 쓰세요. 이 도구로 확인하지 못한 부분은 답변에 밝히세요.",
    )


class _StreamOutcome:
    def __init__(self) -> None:
        self.response: LLMResponse | None = None
        self.text = ""
        self.emitted = False
        self.timed_out = False


def _assistant_tool_message(content: str, calls: list[ToolCall]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": c.raw_arguments or json.dumps(c.arguments, ensure_ascii=False)},
            }
            for c in calls
        ],
    }


class Orchestrator:
    def __init__(
        self,
        hub: HubView,
        llm: LLMClient,
        default_max_steps: int = 6,
        timeout_s: float = 180,
        sessions: SessionStore | None = None,
        final_grace_s: float = 90,
        steps_per_extra_server: int = 1,
        timeout_per_extra_server_s: float = 60,
        max_tool_calls: int = 10,
        tool_calls_per_extra_server: int = 5,
        max_consecutive_tool_errors: int = 2,
    ):
        self.hub = hub
        self.steps_per_extra_server = steps_per_extra_server
        self.max_tool_calls = max_tool_calls  # 한 요청에서 실제로 실행하는 도구 호출 수 상한(0 이하면 끔)
        self.tool_calls_per_extra_server = tool_calls_per_extra_server  # 라우팅된 서버가 1개를 넘을 때 서버당 더하는 횟수
        self.max_consecutive_tool_errors = max_consecutive_tool_errors  # 도구별 연속 연결 실패 허용 횟수(0 이하면 끔)
        self.timeout_per_extra_server_s = timeout_per_extra_server_s
        self.llm = llm
        self.router = Router(llm)
        self.default_max_steps = default_max_steps
        self.timeout_s = timeout_s
        self.sessions = sessions or SessionStore()
        self.final_grace_s = final_grace_s

    async def _consume(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        deadline: float,
        step: int,
        emit_tokens: bool,
        out: "_StreamOutcome",
    ) -> AsyncIterator[AgentEvent]:
        """LLM 스트림을 읽으며 token 이벤트를 내고, 마감 시간이 지나면 스트림을 끊는다."""
        stream = self.llm.stream(messages, tools)
        parts: list[str] = []
        try:
            async for item in stream:
                if isinstance(item, TextDelta):
                    if item.text:
                        parts.append(item.text)
                        if emit_tokens:
                            out.emitted = True
                            yield AgentEvent("token", {"text": item.text, "step": step})
                else:
                    out.response = item
                if out.response is None and time.monotonic() > deadline:
                    out.timed_out = True
                    break
        finally:
            await stream.aclose()
            out.text = "".join(parts).strip()

    async def run(self, req: QueryRequest, request_id: str | None = None) -> AsyncIterator[AgentEvent]:
        request_id = request_id or f"req_{uuid.uuid4().hex[:16]}"
        started = time.monotonic()
        deadline = started + self.timeout_s
        usage = Usage()
        steps = 0
        executions: list[ToolExecution] = []
        errors: list[dict[str, Any]] = []
        answer: str | None = None
        finish = "stop"
        routed: list[str] = []
        route_reason: str | None = None

        def final_event() -> AgentEvent:
            include = req.options.include_tool_results
            return AgentEvent(
                "done",
                {
                    "request_id": request_id,
                    "session_id": req.session_id,
                    "answer": answer,
                    "routed_servers": routed,
                    "route_reason": route_reason,
                    "tool_calls": [
                        {
                            "call_id": e.call_id,
                            "server": e.server,
                            "tool": e.tool,
                            "arguments": e.arguments,
                            "status": "ok" if e.ok else "error",
                            "latency_ms": e.latency_ms,
                            "result_preview": e.preview if include else None,
                            "error": e.error,
                        }
                        for e in executions
                    ],
                    "sources": [
                        {"server": e.server, "tool": e.tool, "arguments": e.arguments}
                        for e in executions
                        if e.ok and e.error != DUPLICATE
                    ],
                    "errors": errors,
                    "usage": {
                        "prompt_tokens": usage.prompt_tokens,
                        "completion_tokens": usage.completion_tokens,
                        "steps": steps,
                    },
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "finish_reason": finish,
                },
            )

        yield AgentEvent("start", {"request_id": request_id})

        try:
            # ── 1) 라우팅 ──
            available = self.hub.available_servers()
            available_ids = {s.id for s in available}
            forced = None
            if req.servers:
                forced = [s for s in req.servers if s in available_ids]
                for s in req.servers:
                    if s not in available_ids:
                        errors.append({"server": s, "message": "unknown or unavailable server"})
            decision = await self.router.route(req.query, available, forced)
            usage.add(decision.usage)
            routed, route_reason = decision.servers, decision.reason
            extra = max(0, len(routed) - 1)
            deadline += extra * self.timeout_per_extra_server_s
            yield AgentEvent(
                "route",
                {"servers": routed, "reason": route_reason, "method": decision.method, "max_steps": req.max_steps or self.default_max_steps + extra * self.steps_per_extra_server},
            )

            # ── 2) 도구 준비 ──
            entries, tool_errors = await self.hub.get_tools(routed)
            for sid, msg in tool_errors.items():
                errors.append({"server": sid, "message": msg})
                yield AgentEvent("error", {"server": sid, "message": msg, "fatal": False})
            configs = {s.id: s for s in available}
            entries = [
                e for e in entries
                if e.server_id not in configs or configs[e.server_id].heavy_tool_enabled(e.name, req.query)
            ]
            tools = to_openai_tools(entries)
            allowed = {e.qualified_name for e in entries}

            guides = {sid: self.hub.server_instructions(sid) or "" for sid in routed if sid not in tool_errors}
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": agent_system(guides, req.options.language)}
            ]
            if req.session_id:
                messages += self.sessions.get(req.session_id)
            messages.append({"role": "user", "content": req.query})

            stream_tokens = req.mode == "answer"
            max_steps = req.max_steps or self.default_max_steps + extra * self.steps_per_extra_server
            # 전체 도구 호출 한도도 서버 수에 따라 늘린다(서버 3개 질문에서 마지막 서버를 못 부르는 일 방지)
            max_tool_calls = self.max_tool_calls + extra * self.tool_calls_per_extra_server if self.max_tool_calls > 0 else 0

            # ── 3) Agent 루프 ──
            final: LLMResponse | None = None
            seen_calls: dict[str, str] = {}  # 호출 키 → 처음 호출한 call_id
            # servers.yaml tool_call_limits: {server}__{tool} → 한 요청에서 허용하는 최대 실행 횟수
            call_limits = {
                f"{cfg.id}__{tool}": n for cfg in available if cfg.id in routed for tool, n in cfg.tool_call_limits.items()
            }
            call_counts: dict[str, int] = {}
            total_calls = 0  # 실제로 실행한 도구 호출 수 (중복·한도로 건너뛴 호출은 세지 않음)
            consecutive_errors: dict[str, int] = {}  # 도구 → 연속 연결 실패 수 (성공하면 0)
            while True:
                if time.monotonic() > deadline:
                    finish = "timeout"
                    break
                if steps >= max_steps:
                    finish = "max_steps"
                    break
                if max_tool_calls > 0 and total_calls >= max_tool_calls:
                    # 전체 도구 호출 한도: 반복 한도와 같은 방식으로 도구 없이 마무리한다
                    finish = "max_steps"
                    break
                steps += 1
                out = _StreamOutcome()
                async for ev in self._consume(messages, tools or None, deadline, steps, stream_tokens, out):
                    yield ev
                if out.timed_out:
                    finish = "timeout"
                    if out.text:
                        # 생성 중 시간 초과: 지금까지 나온 텍스트를 부분 답변으로 쓴다
                        final = LLMResponse(content=out.text)
                    break
                resp = out.response
                assert resp is not None
                usage.add(resp.usage)
                emitted = out.emitted

                if not resp.tool_calls:
                    final = resp
                    break

                if emitted:
                    yield AgentEvent("answer_reset", {"step": steps})
                messages.append(_assistant_tool_message(resp.content, resp.tool_calls))
                for c in resp.tool_calls:
                    yield AgentEvent(
                        "tool_call",
                        {"call_id": c.id, "name": c.name, "arguments": c.arguments, "step": steps},
                    )
                # 같은 도구·같은 인자(또는 결과 개수 인자만 다른) 재호출은 실제로 실행하지 않고 안내만 돌려준다
                # 막힌 도구·전체 한도·도구별 한도에 걸린 호출도 실행하지 않고 안내만 돌려준다
                fresh, skipped = [], {}
                for c in resp.tool_calls:
                    key, loose = _call_key(c), "~" + _call_key(c, RESULT_SIZE_ARGS)
                    limit = call_limits.get(c.name)
                    fail_streak = consecutive_errors.get(c.name, 0)
                    if key in seen_calls:
                        skipped[c.id] = _duplicate_execution(c, seen_calls[key], False)
                    elif loose in seen_calls:
                        skipped[c.id] = _duplicate_execution(c, seen_calls[loose], True)
                    elif self.max_consecutive_tool_errors > 0 and fail_streak >= self.max_consecutive_tool_errors:
                        skipped[c.id] = _blocked_execution(c, fail_streak)
                    elif max_tool_calls > 0 and total_calls >= max_tool_calls:
                        skipped[c.id] = _total_limit_execution(c, max_tool_calls)
                    elif limit is not None and call_counts.get(c.name, 0) >= limit:
                        skipped[c.id] = _limit_execution(c, limit)
                    else:
                        seen_calls[key] = seen_calls[loose] = c.id
                        call_counts[c.name] = call_counts.get(c.name, 0) + 1
                        total_calls += 1
                        fresh.append(c)
                done_map = {r.call_id: r for r in await self.hub.executor.run(fresh, allowed)}
                for r in done_map.values():
                    if r.ok:
                        consecutive_errors[r.qualified_name] = 0
                    elif r.transport_error:
                        consecutive_errors[r.qualified_name] = consecutive_errors.get(r.qualified_name, 0) + 1
                results = [done_map[c.id] if c.id in done_map else skipped[c.id] for c in resp.tool_calls]
                for r in results:
                    executions.append(r)
                    yield AgentEvent(
                        "tool_result",
                        {
                            "call_id": r.call_id,
                            "server": r.server,
                            "tool": r.tool,
                            "status": "ok" if r.ok else "error",
                            "latency_ms": r.latency_ms,
                            "preview": r.preview,
                        },
                    )
                    messages.append(
                        {"role": "tool", "tool_call_id": r.call_id, "content": tool_message_content(r.text, not r.ok)}
                    )

            # ── 4) 최종 답변 ──
            if req.mode == "tools_only":
                answer = None
            elif final is not None:
                answer = final.content
            else:
                # 한도 도달: 도구 없이 지금까지 결과로 답하게 한다
                messages.append({"role": "user", "content": FORCE_FINAL})
                out = _StreamOutcome()
                final_deadline = time.monotonic() + self.final_grace_s
                async for ev in self._consume(messages, None, final_deadline, steps + 1, True, out):
                    yield ev
                if out.response is not None:
                    usage.add(out.response.usage)
                    answer = out.response.content
                else:
                    answer = out.text or None
                    finish = "timeout"

            if req.session_id and answer:
                self.sessions.append(req.session_id, req.query, answer)

        except Exception as exc:  # noqa: BLE001 - 어떤 오류든 done 으로 마무리
            log.exception("agent run failed (%s)", request_id)
            finish = "error"
            msg = f"{type(exc).__name__}: {exc}"
            errors.append({"server": None, "message": msg})
            yield AgentEvent("error", {"server": None, "message": msg, "fatal": True})

        yield final_event()
