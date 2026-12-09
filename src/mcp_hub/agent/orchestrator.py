"""Agent 루프: 라우팅 → (Qwen tool-call ↔ MCP 실행)* → 최종 답변. 결과는 AgentEvent 스트림으로 낸다."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import OrderedDict
from typing import Any, AsyncIterator, Protocol

from ..connectors.catalog import ToolEntry, to_openai_tools
from ..connectors.registry import ServerConfig
from ..connectors.session_pool import RequestSessions
from ..llm.base import LLMClient, LLMResponse, TextDelta, ToolCall, Usage
from ..schemas import QueryRequest
from .events import AgentEvent
from .executor import StopState, ToolExecution, ToolExecutor
from .prompts import FORCE_FINAL, agent_system, tool_message_content
from .script_fix import fix_answer_script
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
        script_fix: bool = True,
        script_fix_timeout_s: float = 30,
    ):
        self.hub = hub
        self.script_fix = script_fix
        self.script_fix_timeout_s = script_fix_timeout_s
        self.steps_per_extra_server = steps_per_extra_server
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

        # per_request 서버의 MCP 세션은 이 요청 안에서만 산다. 어떻게 끝나든 done 보다 먼저 닫는다
        sessions = RequestSessions()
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
            routed_cfgs = [cfg for cfg in available if cfg.id in routed]
            server_steps = [c.max_steps for c in routed_cfgs if c.max_steps is not None]
            server_timeouts = [c.agent_timeout_s for c in routed_cfgs if c.agent_timeout_s is not None]
            deadline = started + max([self.timeout_s, *server_timeouts]) + extra * self.timeout_per_extra_server_s
            max_steps = req.max_steps or max(
                [self.default_max_steps + extra * self.steps_per_extra_server, *server_steps]
            )
            no_repeat_guard = tuple(f"{c.id}__" for c in routed_cfgs if not c.repeat_call_guard)
            yield AgentEvent(
                "route",
                {"servers": routed, "reason": route_reason, "method": decision.method, "max_steps": max_steps},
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

            # ── 3) Agent 루프 ──
            final: LLMResponse | None = None
            seen_calls: dict[str, str] = {}  # 호출 키 → 처음 호출한 call_id
            # servers.yaml tool_call_limits: {server}__{tool} → 한 요청에서 허용하는 최대 실행 횟수
            call_limits = {
                f"{cfg.id}__{tool}": n for cfg in available if cfg.id in routed for tool, n in cfg.tool_call_limits.items()
            }
            call_counts: dict[str, int] = {}
            stop = StopState()  # servers.yaml stop_on_result: 매치된 서버는 이 요청에서 더 실행하지 않는다
            stop_reported: set[str] = set()
            while True:
                if time.monotonic() > deadline:
                    finish = "timeout"
                    break
                if steps >= max_steps:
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
                fresh, dup_of, limited = [], {}, {}
                for c in resp.tool_calls:
                    key, loose = _call_key(c), "~" + _call_key(c, RESULT_SIZE_ARGS)
                    limit = call_limits.get(c.name)
                    unguarded = c.name.startswith(no_repeat_guard) if no_repeat_guard else False
                    if unguarded:
                        if limit is not None and call_counts.get(c.name, 0) >= limit:
                            limited[c.id] = limit
                        else:
                            call_counts[c.name] = call_counts.get(c.name, 0) + 1
                            fresh.append(c)
                    elif key in seen_calls:
                        dup_of[c.id] = (seen_calls[key], False)
                    elif loose in seen_calls:
                        dup_of[c.id] = (seen_calls[loose], True)
                    elif limit is not None and call_counts.get(c.name, 0) >= limit:
                        limited[c.id] = limit
                    else:
                        seen_calls[key] = seen_calls[loose] = c.id
                        call_counts[c.name] = call_counts.get(c.name, 0) + 1
                        fresh.append(c)
                done_map = {r.call_id: r for r in await self.hub.executor.run(fresh, allowed, sessions, stop)}
                for sid, reason in stop.stopped.items():
                    if sid not in stop_reported:
                        stop_reported.add(sid)
                        errors.append({"server": sid, "message": f"stopped: {reason}"})
                results = [
                    done_map[c.id]
                    if c.id in done_map
                    else _limit_execution(c, limited[c.id])
                    if c.id in limited
                    else _duplicate_execution(c, *dup_of[c.id])
                    for c in resp.tool_calls
                ]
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

            # ── 5) 한국어 답변에 섞인 중국어 표현 교정 ──
            if answer and self.script_fix and req.options.language == "ko":
                try:
                    fixed, fix_usage = await asyncio.wait_for(
                        fix_answer_script(self.llm, answer), timeout=self.script_fix_timeout_s
                    )
                    usage.add(fix_usage)
                    if fixed != answer:
                        answer = fixed
                        # 섞인 답을 이미 token 으로 보냈으므로 지우고 고친 답 전체를 다시 보낸다
                        yield AgentEvent("answer_reset", {"step": steps + 1})
                        yield AgentEvent("token", {"text": answer, "step": steps + 1})
                except Exception as exc:  # noqa: BLE001 - 교정 실패는 원래 답으로 마무리
                    log.warning("script fix failed (%s): %s", request_id, exc)

            if req.session_id and answer:
                self.sessions.append(req.session_id, req.query, answer)

        except Exception as exc:  # noqa: BLE001 - 어떤 오류든 done 으로 마무리
            log.exception("agent run failed (%s)", request_id)
            finish = "error"
            msg = f"{type(exc).__name__}: {exc}"
            errors.append({"server": None, "message": msg})
            yield AgentEvent("error", {"server": None, "message": msg, "fatal": True})
        finally:
            # 소비자가 중간에 멈춰 제너레이터가 닫힐 때(GeneratorExit)도 여기서 await 만 하고 yield 하지 않는다
            await sessions.aclose()

        yield final_event()
