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

    @staticmethod
    def _keep_restricted_only(chosen: list[str], restricted: set[str]) -> list[str]:
        # 제한 서버가 다른 서버와 함께 뽑히면 제한 서버만 남긴다(필수 키워드가 있어 의도가 분명함)
        hit = [sid for sid in chosen if sid in restricted]
        return hit if hit and len(hit) != len(chosen) else chosen

    async def route(
        self,
        query: str,
        candidates: list[ServerConfig],
        forced: list[str] | None = None,
    ) -> RouteDecision:
        if forced:
            return RouteDecision([s for s in forced], "요청에서 서버를 지정함", "forced", Usage())
        # 제한 서버: 질의에 필수 키워드가 없으면 후보에서 뺀다(forced 는 위에서 이미 반환)
        q = query.lower()
        candidates = [
            s
            for s in candidates
            if not s.route_requires_keywords or any(kw and kw.lower() in q for kw in s.route_requires_keywords)
        ]
        restricted = {s.id for s in candidates if s.route_requires_keywords}
        ids = [s.id for s in candidates]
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
                chosen = self._keep_restricted_only(chosen, restricted)
                return RouteDecision(chosen, str(obj.get("reason", "")), "llm", usage)
            log.info("router LLM returned no usable servers: %r", resp.content[:200])
        except Exception as exc:  # noqa: BLE001 - 라우팅 실패는 폴백으로 처리
            log.warning("router LLM failed: %s", exc)

        kw = keyword_route(query, candidates)
        if kw:
            return RouteDecision(self._keep_restricted_only(kw, restricted), "키워드 매칭으로 선택", "keyword", usage)
        ids = [sid for sid in ids if sid not in restricted] or ids
        return RouteDecision(ids, "판단이 어려워 사용 가능한 모든 서버를 사용", "all", usage)
