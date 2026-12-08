from __future__ import annotations

import logging
import secrets

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..hub import Hub

log = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False)


def get_hub(request: Request) -> Hub:
    return request.app.state.hub


def require_client(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> str:
    """외부 Agent API Key 검증. 키가 하나도 설정되지 않았으면 인증 비활성(개발 모드)."""
    keys: dict[str, str] = request.app.state.api_keys
    if not keys:
        return "anonymous"
    token = creds.credentials if creds else request.headers.get("x-api-key")
    if token:
        for key, name in keys.items():
            if secrets.compare_digest(token, key):
                return name
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="invalid or missing API key",
        headers={"WWW-Authenticate": "Bearer"},
    )
