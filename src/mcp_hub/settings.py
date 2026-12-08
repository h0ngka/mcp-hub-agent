from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # 내부 LLM (OpenAI 호환: Ollama / vLLM / LM Studio)
    llm_base_url: str = "http://localhost:11434/v1"
    llm_model: str = "qwen3.6:35b-a3b"
    llm_api_key: str = "ollama"
    llm_temperature: float = 0.2
    llm_timeout_s: float = 180
    llm_max_tokens: int = 4096
    # none | low | medium | high | "" (서버 기본값). Qwen3 생각 모드는 느리고 끝없이 길어질 수 있어 기본 none
    llm_reasoning_effort: str = "none"
    llm_extra_body: str = ""

    # Hub API
    hub_host: str = "127.0.0.1"
    hub_port: int = 8000
    hub_api_keys: str = ""

    # Agent
    agent_max_steps: int = 6
    agent_timeout_s: float = 180
    servers_config: str = "config/servers.yaml"
    catalog_ttl_s: float = 600
    log_level: str = "INFO"

    def api_key_map(self) -> dict[str, str]:
        """{api_key: client_name}"""
        result: dict[str, str] = {}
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
