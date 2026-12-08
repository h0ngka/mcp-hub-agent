from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends
from sse_starlette.sse import EventSourceResponse

from ..hub import Hub
from ..output.aggregator import aggregate
from ..output.sse import sse_stream
from ..schemas import QueryRequest, QueryResponse
from .deps import get_hub, require_client

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["query"])


@router.post(
    "/query",
    response_model=QueryResponse,
    summary="자연어 질의 (stream=false: JSON, stream=true: SSE)",
    responses={200: {"content": {"text/event-stream": {}}, "description": "stream=true 이면 SSE 이벤트 스트림"}},
)
async def query(req: QueryRequest, hub: Hub = Depends(get_hub), client: str = Depends(require_client)):
    request_id = f"req_{uuid.uuid4().hex[:16]}"
    log.info("query %s from=%s stream=%s mode=%s", request_id, client, req.stream, req.mode)
    events = hub.orchestrator.run(req, request_id=request_id)
    if req.stream:
        # 클라이언트 연결이 끊기면 sse-starlette 가 제너레이터를 취소한다.
        return EventSourceResponse(sse_stream(events), ping=15, headers={"X-Request-ID": request_id})
    return await aggregate(events)
