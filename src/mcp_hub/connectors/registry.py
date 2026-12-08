"""servers.yaml 로드·검증 (환경변수 치환 포함)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_ID_PATTERN = re.compile(r"^[a-z0-9_]+$")


class AuthConfig(BaseModel):
    type: Literal["none", "header", "bearer"] = "none"
    headers: dict[str, str] = Field(default_factory=dict)
    token: str | None = None


class ServerConfig(BaseModel):
    id: str
    name: str
    url: str
    description: str = ""
    keywords: list[str] = Field(default_factory=list)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    timeout_s: float = 30
    enabled: bool = True
    tool_allowlist: list[str] = Field(default_factory=list)
    tool_denylist: list[str] = Field(default_factory=list)
    max_result_chars: int = 6000
    agent_hint: str = ""  # 서버 instructions 뒤에 덧붙일 운영자 메모(검색 요령 등)

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not _ID_PATTERN.match(v) or "__" in v:
            raise ValueError(f"invalid server id {v!r}: use [a-z0-9_] without '__'")
        return v

    def tool_allowed(self, tool_name: str) -> bool:
        if self.tool_allowlist and tool_name not in self.tool_allowlist:
            return False
        return tool_name not in self.tool_denylist


def mask_url(url: str) -> str:
    """토큰이 들어갈 수 있는 URL 을 화면·로그용으로 가린다: 쿼리 제거, 긴 경로 조각은 ***."""
    if not url:
        return url
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    segments = ["***" if len(seg) >= 16 else seg for seg in parts.path.split("/")]
    masked = f"{parts.scheme}://{parts.hostname or ''}{'/'.join(segments)}"
    return masked + ("?***" if parts.query else "")


class RegistryError(ValueError):
    pass


def expand_env(value: Any, env: dict[str, str] | None = None) -> Any:
    """문자열 안의 ${VAR} / ${VAR:-default} 를 재귀적으로 치환한다."""
    env = os.environ if env is None else env
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: env.get(m.group(1)) or (m.group(2) or ""), value)
    if isinstance(value, list):
        return [expand_env(v, env) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v, env) for k, v in value.items()}
    return value


def parse_servers(data: Any, env: dict[str, str] | None = None) -> list[ServerConfig]:
    if not isinstance(data, dict) or not isinstance(data.get("servers"), list):
        raise RegistryError("servers.yaml must contain a top-level 'servers' list")
    servers = [ServerConfig.model_validate(expand_env(item, env)) for item in data["servers"]]
    seen: set[str] = set()
    for s in servers:
        if s.id in seen:
            raise RegistryError(f"duplicate server id: {s.id}")
        seen.add(s.id)
    return servers


def load_servers(path: str | Path, env: dict[str, str] | None = None) -> list[ServerConfig]:
    p = Path(path)
    if not p.exists():
        raise RegistryError(f"servers config not found: {p}")
    with p.open(encoding="utf-8") as f:
        return parse_servers(yaml.safe_load(f), env)
