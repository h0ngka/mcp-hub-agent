from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..connectors.registry import RegistryError
from ..hub import Hub
from .deps import get_hub, require_client

router = APIRouter(tags=["admin"])


@router.get("/healthz", summary="프로세스 생존 확인")
async def healthz():
    return {"status": "ok"}


@router.get("/readyz", summary="사용 가능한 MCP 서버가 하나 이상 있는지")
async def readyz(hub: Hub = Depends(get_hub)):
    available = [s.id for s in hub.available_servers()]
    if not available:
        raise HTTPException(503, "no MCP server available")
    return {"status": "ready", "available_servers": available}


@router.post("/v1/admin/servers/reload", summary="servers.yaml 다시 읽기 (무중단)", dependencies=[Depends(require_client)])
async def reload_servers(hub: Hub = Depends(get_hub)):
    try:
        changes = await hub.reload()
    except (RegistryError, ValueError) as exc:
        raise HTTPException(400, f"invalid servers config: {exc}") from exc
    return {"changes": changes, "servers": hub.server_status()}
