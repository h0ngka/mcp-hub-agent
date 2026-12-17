from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """환경변수 / .env 설정.

    pydantic-settings 가 필드 이름을 대소문자 구분 없이 같은 이름의 환경변수와 자동 연결한다.
    (예: llm_reasoning_effort ← LLM_REASONING_EFFORT). 각 필드 옆 주석이 대응하는 환경변수 이름이다.
    새 필드를 추가하면 .env.example 과 .env 도 함께 갱신한다.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # LLM (OpenAI 호환: OpenRouter / Ollama / vLLM / LM Studio). 기본값은 키 없이 도는 로컬 Ollama, 운영 .env 는 OpenRouter
    llm_base_url: str = "http://localhost:11434/v1"  # env: LLM_BASE_URL
    llm_model: str = "qwen4:35b-a3b"  # env: LLM_MODEL
    llm_api_key: str = "ollama"  # env: LLM_API_KEY
    llm_temperature: float = 0.2  # env: LLM_TEMPERATURE
    llm_timeout_s: float = 180  # env: LLM_TIMEOUT_S
    llm_max_tokens: int = 4096  # env: LLM_MAX_TOKENS — 응답 1회 최대 생성 토큰(무한 생성 방지)
    # none | low | medium | high | "" (서버 기본값). Qwen3 생각 모드는 느리고 끝없이 길어질 수 있어 기본 none
    llm_reasoning_effort: str = "none"  # env: LLM_REASONING_EFFORT
    llm_extra_body: str = ""  # env: LLM_EXTRA_BODY — 추가 요청 파라미터(JSON 객체)
    # off | summary(서버 로그에 호출마다 요청·응답 한 줄) | full(+ logs/llm_requests.jsonl 에 메시지 전체)
    llm_request_log: str = "off"  # env: LLM_REQUEST_LOG

    # Hub API
    hub_host: str = "127.0.0.1"  # env: HUB_HOST
    hub_port: int = 8000  # env: HUB_PORT
    hub_api_keys: str = ""  # env: HUB_API_KEYS — "이름:키,이름:키". 비우면 인증 비활성
    hub_auth_enabled: bool = True  # env: HUB_AUTH_ENABLED — false 면 키가 있어도 인증하지 않음(신뢰 내부망 테스트용)

    # Agent
    agent_max_steps: int = 6  # env: AGENT_MAX_STEPS
    agent_timeout_s: float = 180  # env: AGENT_TIMEOUT_S
    # 라우팅된 서버가 1개를 넘을 때 서버 1개당 더해 주는 단계 수·시간 (복합 질의용)
    agent_steps_per_extra_server: int = 1  # env: AGENT_STEPS_PER_EXTRA_SERVER
    agent_timeout_per_extra_server_s: float = 60  # env: AGENT_TIMEOUT_PER_EXTRA_SERVER_S
    # 한 요청에서 실제로 실행하는 도구 호출 수 상한. 한 단계에 여러 도구를 한꺼번에 부를 때의 안전장치. 0 이하면 끔
    agent_max_tool_calls: int = 10  # env: AGENT_MAX_TOOL_CALLS
    agent_tool_calls_per_extra_server: int = 5  # env: AGENT_TOOL_CALLS_PER_EXTRA_SERVER — 서버 1개당 더하는 호출 수
    # 같은 도구가 이 횟수만큼 연속으로 연결 실패(시간 초과·5xx 등)하면 그 요청에서 막는다. 0 이하면 끔
    agent_max_consecutive_tool_errors: int = 2  # env: AGENT_MAX_CONSECUTIVE_TOOL_ERRORS
    servers_config: str = "config/servers.yaml"  # env: SERVERS_CONFIG
    catalog_ttl_s: float = 600  # env: CATALOG_TTL_S — 도구 목록 캐시 유효 시간(초)
    log_level: str = "INFO"  # env: LOG_LEVEL

    # MCP 게이트웨이 (Hub 자체를 MCP 서버로 노출, POST /mcp)
    gateway_enabled: bool = True  # env: GATEWAY_ENABLED
    gateway_expose_ask: bool = True  # env: GATEWAY_EXPOSE_ASK — ask_public_data(Qwen Agent) 도구
    gateway_expose_tools: bool = True  # env: GATEWAY_EXPOSE_TOOLS — {server}__{tool} 원본 도구 중계

    def api_key_map(self) -> dict[str, str]:
        """{api_key: client_name}. 인증을 끈 경우 빈 dict (= 인증 없음)."""
        result: dict[str, str] = {}
        if not self.hub_auth_enabled:
            return result
        for item in self.hub_api_keys.split(","):
            item = item.strip()
            if not item:
                continue
            name, sep, key = item.partition(":")
            if not sep:
                name, key = "default", name
            if key.strip():
                result[key.strip()] = name.strip() or "default"
        return result

    def extra_body(self) -> dict[str, Any] | None:
        if not self.llm_extra_body.strip():
            return None
        value = json.loads(self.llm_extra_body)
        if not isinstance(value, dict):
            raise ValueError("LLM_EXTRA_BODY must be a JSON object")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
