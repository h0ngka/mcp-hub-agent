"""Hub: 레지스트리·MCP 클라이언트·카탈로그·LLM·Orchestrator 를 묶는 애플리케이션 상태."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .agent.executor import ToolExecutor
from .agent.orchestrator import Orchestrator, SessionStore
from .connectors.auth_providers import MissingCredentials, build_headers
from .connectors.catalog import ToolCatalog, ToolEntry
from .connectors.client import MCPServerClient
from .connectors.registry import ServerConfig, load_servers, mask_url
from .llm.base import LLMClient
from .settings import Settings

log = logging.getLogger(__name__)


class Hub:
    def __init__(self, settings: Settings, llm: LLMClient):
        self.settings = settings
        self.llm = llm
        self.clients: dict[str, MCPServerClient] = {}
        self.catalog = ToolCatalog(ttl_s=settings.catalog_ttl_s)
        self._executor = ToolExecutor({})
        self.sessions = SessionStore()
        self.orchestrator = Orchestrator(
            self,
            llm,
            default_max_steps=settings.agent_max_steps,
            timeout_s=settings.agent_timeout_s,
            sessions=self.sessions,
            steps_per_extra_server=settings.agent_steps_per_extra_server,
            timeout_per_extra_server_s=settings.agent_timeout_per_extra_server_s,
            script_fix=settings.answer_script_fix,
        )
        self._reload_lock = asyncio.Lock()

    # ── HubView ──
    @property
    def executor(self) -> ToolExecutor:
        return self._executor

    def available_servers(self) -> list[ServerConfig]:
        return [c.config for c in self.clients.values() if c.available]

    def server_instructions(self, server_id: str) -> str | None:
        c = self.clients.get(server_id)
        if c is None:
            return None
        parts = [c.config.agent_hint.strip(), (c.health.instructions or "").strip()]
        return "\n".join(p for p in parts if p) or None

    async def get_tools(self, server_ids: list[str]) -> tuple[list[ToolEntry], dict[str, str]]:
        return await self.catalog.get_tools(server_ids)

    # ── 수명 주기 ──
    def _apply(self, configs: list[ServerConfig]) -> dict[str, list[str]]:
        new: dict[str, MCPServerClient] = {}
        changes = {"added": [], "updated": [], "removed": [], "unchanged": []}
        for cfg in configs:
            old = self.clients.get(cfg.id)
            if old is not None and old.config == cfg:
                new[cfg.id] = old
                changes["unchanged"].append(cfg.id)
                continue
            client = MCPServerClient(cfg)
            if cfg.enabled:
                try:
                    if not cfg.url:
                        raise MissingCredentials("server url is empty")
                    build_headers(cfg.auth)
                    if cfg.requires_api_key and not self.settings.api_key_map():
                        raise MissingCredentials("HUB_API_KEYS 가 설정돼야 사용할 수 있는 서버")
                except MissingCredentials as exc:
                    client.health.status = "missing_credentials"
                    client.health.last_error = str(exc)
            new[cfg.id] = client
            changes["updated" if old else "added"].append(cfg.id)
            self.catalog.invalidate(cfg.id)
        changes["removed"] = [sid for sid in self.clients if sid not in new]
        self.clients = new
        self.catalog.set_sources(new)
        self._executor = ToolExecutor(
            new,
            {sid: c.config.max_result_chars for sid, c in new.items()},
            {sid: c.config.hints_for for sid, c in new.items() if c.config.result_hints},
            {sid: c.config.result_drop_fields for sid, c in new.items() if c.config.result_drop_fields},
            {sid for sid, c in new.items() if c.config.session_mode == "per_request"},
            {sid: c.config.secrets for sid, c in new.items() if c.config.secrets},
            {sid: c.config.result_drop_lines for sid, c in new.items() if c.config.result_drop_lines},
            {sid: c.config.stop_on_result for sid, c in new.items() if c.config.stop_on_result},
        )
        return changes

    async def warm_up(self, server_ids: list[str] | None = None) -> None:
        """도구 목록을 미리 받아 둔다(서버 instructions 도 함께 채워진다)."""
        ids = server_ids if server_ids is not None else [c.id for c in self.clients.values() if c.available]
        if not ids:
            return
        _, errors = await self.catalog.get_tools(ids)
        for sid, msg in errors.items():
            log.warning("warm-up: server %s not ready: %s", sid, msg)

    async def start(self) -> None:
        configs = load_servers(self.settings.servers_config)
        changes = self._apply(configs)
        log.info("servers loaded: %s", changes)

    async def reload(self) -> dict[str, list[str]]:
        async with self._reload_lock:
            configs = load_servers(self.settings.servers_config)
            changes = self._apply(configs)
        log.info("servers reloaded: %s", changes)
        await self.warm_up(changes["added"] + changes["updated"])
        return changes

    def server_status(self) -> list[dict[str, Any]]:
        out = []
        for c in self.clients.values():
            h = c.health
            status = h.status
            if c.config.enabled and c.breaker.state == "open":
                status = "circuit_open"
            out.append(
                {
                    "id": c.id,
                    "name": c.config.name,
                    "url": mask_url(c.config.url),
                    "description": c.config.description,
                    "enabled": c.config.enabled,
                    "status": status,
                    "available": c.available,
                    "tool_count": self.catalog.cached_count(c.id),
                    "last_error": h.last_error,
                    "server_info": {"name": h.server_name, "version": h.server_version} if h.server_name else None,
                }
            )
        return out
