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
_SECRET_NAME_PATTERN = re.compile(r"^[A-Z0-9_]+$")


class AuthConfig(BaseModel):
    type: Literal["none", "header", "bearer"] = "none"
    headers: dict[str, str] = Field(default_factory=dict)
    token: str | None = None


class ResultHint(BaseModel):
    """도구 결과에 contains 문자열이 있으면 hint 를 결과 뒤에 덧붙인다(작은 모델에게 결과 바로 옆 안내가 효과적)."""

    tool: str
    contains: str
    hint: str


class StopRule(BaseModel):
    """도구 결과(원문)에 pattern 이 매치되면 그 요청에서 이 서버의 도구를 더 실행하지 않는다."""

    pattern: str
    reason: str

    @field_validator("pattern")
    @classmethod
    def _check_pattern(cls, v: str) -> str:
        try:
            re.compile(v, re.M)
        except re.error as exc:
            raise ValueError(f"invalid stop_on_result regex {v!r}: {exc}") from exc
        return v


class ServerConfig(BaseModel):
    id: str
    name: str
    url: str
    description: str = ""
    keywords: list[str] = Field(default_factory=list)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    timeout_s: float = 30
    session_mode: Literal["per_call", "per_request"] = "per_call"
    enabled: bool = True
    tool_allowlist: list[str] = Field(default_factory=list)
    tool_denylist: list[str] = Field(default_factory=list)
    max_result_chars: int = 6000
    agent_hint: str = ""  # 서버 instructions 뒤에 덧붙일 운영자 메모(검색 요령 등)
    # 느리고 무거운 도구: 질의에 heavy_tool_keywords 중 하나가 있을 때만 LLM 에 노출한다
    heavy_tools: list[str] = Field(default_factory=list)
    heavy_tool_keywords: list[str] = Field(default_factory=list)
    result_hints: list[ResultHint] = Field(default_factory=list)
    # JSON 결과에서 지울 필드(답에 쓰지 않는 해시·URL 등). 지정하면 공백도 압축해 max_result_chars 안에 더 많이 담는다
    result_drop_fields: list[str] = Field(default_factory=list)
    # 한 요청에서 도구별 최대 호출 횟수(예: {search_bills: 3}). 넘는 호출은 실행하지 않고 안내만 돌려준다
    tool_call_limits: dict[str, int] = Field(default_factory=dict)
    # 이 서버가 라우팅되면 단계·시간 한도를 전역 기본값과 비교해 큰 쪽을 쓴다(여러 서버면 최댓값)
    max_steps: int | None = None
    agent_timeout_s: float | None = None
    # False 면 같은 인자 반복 호출 차단(seen_calls)을 건너뛴다. tool_call_limits 는 그대로 적용
    repeat_call_guard: bool = True
    # 결과 텍스트에서 하나라도 매치되는 줄을 지우는 정규식(예: 접근성 스냅샷의 의미 없는 줄)
    result_drop_lines: list[str] = Field(default_factory=list)
    # 도구 결과 원문에 pattern 이 매치되면 그 요청에서 이 서버의 도구를 더 실행하지 않는다(안전장치: 상세 페이지 진입, 로그인 재시도)
    stop_on_result: list[StopRule] = Field(default_factory=list)
    # 이름 → 값. LLM 은 {{이름}} 자리표시자만 쓰고 Hub 가 MCP 호출 직전에 값을 넣는다. 값은 결과·오류에서 ***로 가린다
    secrets: dict[str, str] = Field(default_factory=dict)
    # 비어 있지 않으면 "제한 서버": 질의에 이 키워드 중 하나가 있을 때만 라우팅 후보가 된다(예: 예약)
    route_requires_keywords: list[str] = Field(default_factory=list)
    # False 면 MCP 게이트웨이(/mcp)·POST /v1/tools/call 로 원본 도구를 직접 중계하지 않는다(ask_public_data 로만 사용)
    gateway_passthrough: bool = True
    # True 면 HUB_API_KEYS 가 비어 있을 때 서버를 비활성(missing_credentials)으로 둔다(인증 없는 공개 Hub 에서 쓰기 작업 방지)
    requires_api_key: bool = False

    @field_validator("result_drop_lines")
    @classmethod
    def _check_drop_lines(cls, v: list[str]) -> list[str]:
        for pattern in v:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid result_drop_lines regex {pattern!r}: {exc}") from exc
        return v

    @field_validator("secrets")
    @classmethod
    def _check_secret_names(cls, v: dict[str, str]) -> dict[str, str]:
        for name in v:
            if not _SECRET_NAME_PATTERN.match(name):
                raise ValueError(f"invalid secret name {name!r}: use [A-Z0-9_]")
        return v

    def hints_for(self, tool_name: str, result_text: str) -> list[str]:
        return [h.hint for h in self.result_hints if h.tool == tool_name and h.contains in result_text]

    def heavy_tool_enabled(self, tool_name: str, query: str) -> bool:
        if tool_name not in self.heavy_tools:
            return True
        q = query.lower()
        return any(kw.lower() in q for kw in self.heavy_tool_keywords)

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
