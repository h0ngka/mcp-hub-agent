"""서버별 비밀값: LLM 은 {{NAME}} 자리표시자만 보고, 실제 값은 MCP 서버로 나가는 인자에만 넣는다."""

from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
MIN_REDACT_LEN = 4


def inject_secrets(value: Any, secrets: dict[str, str]) -> Any:
    """dict·list 를 재귀로 돌며 문자열 속 {{NAME}} 을 값으로 바꾼 새 객체를 돌려준다. 모르는 이름은 그대로 둔다."""
    if not secrets:
        return value
    if isinstance(value, str):
        return _PLACEHOLDER.sub(lambda m: secrets.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [inject_secrets(v, secrets) for v in value]
    if isinstance(value, dict):
        return {k: inject_secrets(v, secrets) for k, v in value.items()}
    return value


def redact_secrets(text: str, secrets: dict[str, str]) -> str:
    """텍스트 속 비밀값(4자 이상)을 ***로 바꾼다. 긴 값부터 바꿔 부분 겹침을 막는다."""
    for v in sorted((v for v in secrets.values() if len(v) >= MIN_REDACT_LEN), key=len, reverse=True):
        text = text.replace(v, "***")
    return text
