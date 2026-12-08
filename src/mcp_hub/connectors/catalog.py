"""모든 MCP 서버의 도구 목록 캐시 + 네임스페이스({server}__{tool}) + OpenAI tools 변환."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

from .client import MCPCallError, ToolInfo

log = logging.getLogger(__name__)

SEP = "__"


class ToolSource(Protocol):
    id: str

    @property
    def available(self) -> bool: ...

    async def list_tools(self) -> list[ToolInfo]: ...


@dataclass
class ToolEntry:
    server_id: str
    name: str
    description: str
    input_schema: dict[str, Any]

    @property
    def qualified_name(self) -> str:
        return f"{self.server_id}{SEP}{self.name}"


def qualify(server_id: str, tool: str) -> str:
    return f"{server_id}{SEP}{tool}"


def split_qualified(qualified: str) -> tuple[str, str]:
    server_id, sep, tool = qualified.partition(SEP)
    if not sep or not server_id or not tool:
        raise ValueError(f"not a qualified tool name: {qualified!r}")
    return server_id, tool


_DROP_KEYS = {"$schema", "$id", "additionalProperties", "examples"}


def clean_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    """LLM(OpenAI 호환) 함수 파라미터로 쓰기 좋게 스키마를 정리한다."""
    if not schema:
        return {"type": "object", "properties": {}}

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items() if k not in _DROP_KEYS}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    cleaned = walk(copy.deepcopy(schema))
    cleaned.setdefault("type", "object")
    if cleaned.get("type") == "object":
        cleaned.setdefault("properties", {})
    return cleaned


def to_openai_tools(entries: list[ToolEntry], desc_limit: int = 400) -> list[dict[str, Any]]:
    tools = []
    for e in entries:
        desc = e.description.strip()
        if len(desc) > desc_limit:
            desc = desc[: desc_limit - 1] + "…"
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": e.qualified_name,
                    "description": desc,
                    "parameters": clean_schema(e.input_schema),
                },
            }
        )
    return tools


class ToolCatalog:
    def __init__(self, ttl_s: float = 600, clock=time.monotonic):
        self.ttl_s = ttl_s
        self._clock = clock
        self._sources: dict[str, ToolSource] = {}
        self._entries: dict[str, list[ToolEntry]] = {}
        self._fetched_at: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def set_sources(self, sources: dict[str, ToolSource]) -> None:
        removed = set(self._sources) - set(sources)
        self._sources = dict(sources)
        for sid in removed:
            self.invalidate(sid)

    def invalidate(self, server_id: str | None = None) -> None:
        ids = [server_id] if server_id else list(self._entries)
        for sid in ids:
            self._entries.pop(sid, None)
            self._fetched_at.pop(sid, None)

    def _stale(self, server_id: str) -> bool:
        at = self._fetched_at.get(server_id)
        return at is None or self._clock() - at > self.ttl_s

    async def refresh(self, server_id: str) -> list[ToolEntry]:
        source = self._sources[server_id]
        lock = self._locks.setdefault(server_id, asyncio.Lock())
        async with lock:
            if not self._stale(server_id):
                return self._entries[server_id]
            infos = await source.list_tools()
            entries = [ToolEntry(server_id, t.name, t.description, t.input_schema) for t in infos]
            self._entries[server_id] = entries
            self._fetched_at[server_id] = self._clock()
            return entries

    async def get_tools(self, server_ids: list[str] | None = None) -> tuple[list[ToolEntry], dict[str, str]]:
        """요청한 서버들의 도구 목록과 {server_id: 오류} 를 돌려준다. 실패한 서버는 건너뛴다."""
        ids = server_ids if server_ids is not None else list(self._sources)
        errors: dict[str, str] = {}

        async def one(sid: str) -> list[ToolEntry]:
            source = self._sources.get(sid)
            if source is None:
                errors[sid] = "unknown server"
                return []
            if not source.available:
                errors[sid] = "server unavailable"
                return []
            if not self._stale(sid):
                return self._entries[sid]
            try:
                return await self.refresh(sid)
            except MCPCallError as exc:
                errors[sid] = str(exc)
                return self._entries.get(sid, [])  # 만료된 캐시라도 있으면 사용

        results = await asyncio.gather(*(one(sid) for sid in ids))
        return [e for group in results for e in group], errors

    def cached_count(self, server_id: str) -> int | None:
        entries = self._entries.get(server_id)
        return None if entries is None else len(entries)
