"""AgentEvent → SSE 메시지 (sse-starlette 형식)."""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

from ..agent.events import AgentEvent


def to_sse(event: AgentEvent) -> dict[str, Any]:
    return {"event": event.type, "data": json.dumps(event.data, ensure_ascii=False)}


async def sse_stream(events: AsyncIterator[AgentEvent]) -> AsyncIterator[dict[str, Any]]:
    async for event in events:
        yield to_sse(event)
