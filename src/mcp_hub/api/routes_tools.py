from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Query

from ..connectors.catalog import clean_schema
from ..connectors.client import MCPCallError
from ..hub import Hub
from ..schemas import DirectToolCall, DirectToolResult
from .deps import get_hub, require_client

router = APIRouter(prefix="/v1", tags=["servers & tools"], dependencies=[Depends(require_client)])


@router.get("/servers", summary="MCP 서버 목록과 상태")
async def list_servers(hub: Hub = Depends(get_hub)):
    return {"servers": hub.server_status()}


@router.get("/tools", summary="도구 목록 (이름은 {server}__{tool})")
async def list_tools(server: str | None = Query(None, description="서버 id. 없으면 사용 가능한 전체"), hub: Hub = Depends(get_hub)):
    if server is not None and server not in hub.clients:
        raise HTTPException(404, f"unknown server: {server}")
    ids = [server] if server else [s.id for s in hub.available_servers()]
    entries, errors = await hub.get_tools(ids)
    return {
        "tools": [
            {
                "name": e.qualified_name,
                "server": e.server_id,
                "tool": e.name,
                "description": e.description,
                "input_schema": clean_schema(e.input_schema),
            }
            for e in entries
        ],
        "errors": [{"server": sid, "message": msg} for sid, msg in errors.items()],
    }


@router.post("/tools/call", response_model=DirectToolResult, summary="LLM 없이 MCP 도구 직접 호출")
async def call_tool(body: DirectToolCall, hub: Hub = Depends(get_hub)):
    client = hub.clients.get(body.server)
    if client is None:
        raise HTTPException(404, f"unknown server: {body.server}")
    if not client.config.gateway_passthrough:
        raise HTTPException(403, f"server {body.server} 는 직접 호출할 수 없습니다. /v1/query (ask_public_data) 로 요청하세요")
    if not client.available:
        raise HTTPException(503, f"server unavailable: {body.server} ({client.health.status}: {client.health.last_error})")
    started = time.monotonic()
    try:
        result = await client.call_tool(body.tool, body.arguments)
    except MCPCallError as exc:
        raise HTTPException(502, f"MCP call failed: {exc}") from exc
    return DirectToolResult(
        server=body.server,
        tool=body.tool,
        is_error=result.is_error,
        text=result.text,
        structured=result.structured,
        latency_ms=int((time.monotonic() - started) * 1000),
    )
