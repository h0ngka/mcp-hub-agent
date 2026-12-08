"""AgentEvent 스트림 → 최종 JSON 응답 하나로 집계."""

from __future__ import annotations

from typing import AsyncIterator

from ..agent.events import AgentEvent
from ..schemas import QueryResponse


async def aggregate(events: AsyncIterator[AgentEvent]) -> QueryResponse:
    done: dict | None = None
    async for event in events:
        if event.type == "done":
            done = event.data
    if done is None:
        raise RuntimeError("agent finished without a 'done' event")
    return QueryResponse.model_validate(done)
