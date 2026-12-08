"""1단계 라우팅: 질문 → 사용할 MCP 서버 선택 (LLM, 실패하면 키워드 폴백)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ..connectors.registry import ServerConfig
from ..llm.base import LLMClient, Usage
from ..llm.textproc import extract_json_object
from .prompts import router_system

log = logging.getLogger(__name__)


@dataclass
class RouteDecision:
    servers: list[str]
    reason: str
    method: str  # forced | single | llm | keyword | all
    usage: Usage


def keyword_route(query: str, servers: list[ServerConfig]) -> list[str]:
    q = query.lower()
    scored = []
    for s in servers:
        score = sum(1 for kw in s.keywords if kw and kw.lower() in q)
        if score:
            scored.append((score, s.id))
    scored.sort(key=lambda x: -x[0])
    return [sid for _, sid in scored]


class Router:
    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def route(
        self,
        query: str,
        candidates: list[ServerConfig],
        forced: list[str] | None = None,
    ) -> RouteDecision:
        ids = [s.id for s in candidates]
        if forced:
            return RouteDecision([s for s in forced], "요청에서 서버를 지정함", "forced", Usage())
        if not candidates:
            return RouteDecision([], "사용 가능한 서버가 없음", "none", Usage())
        if len(candidates) == 1:
            return RouteDecision(ids, "사용 가능한 서버가 하나뿐임", "single", Usage())

        usage = Usage()
        try:
            resp = await self.llm.chat(
                [
                    {"role": "system", "content": router_system([s.model_dump() for s in candidates])},
                    {"role": "user", "content": query},
                ],
                json_mode=True,
            )
            usage = resp.usage
            obj = extract_json_object(resp.content) or {}
            chosen = [sid for sid in obj.get("servers", []) if sid in ids]
            chosen = list(dict.fromkeys(chosen))
            if chosen:
                return RouteDecision(chosen, str(obj.get("reason", "")), "llm", usage)
            log.info("router LLM returned no usable servers: %r", resp.content[:200])
        except Exception as exc:  # noqa: BLE001 - 라우팅 실패는 폴백으로 처리
            log.warning("router LLM failed: %s", exc)

        kw = keyword_route(query, candidates)
        if kw:
            return RouteDecision(kw, "키워드 매칭으로 선택", "keyword", usage)
        return RouteDecision(ids, "판단이 어려워 사용 가능한 모든 서버를 사용", "all", usage)
