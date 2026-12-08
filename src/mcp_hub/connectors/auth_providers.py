"""서버별 인증 헤더 생성. 새 방식(oauth 등)은 여기에 추가한다."""

from __future__ import annotations

from .registry import AuthConfig


class MissingCredentials(Exception):
    """설정된 인증 방식에 필요한 값(토큰 등)이 비어 있음."""


def build_headers(auth: AuthConfig) -> dict[str, str]:
    if auth.type == "none":
        return {}
    if auth.type == "header":
        headers = {k: v for k, v in auth.headers.items() if v}
        missing = [k for k, v in auth.headers.items() if not v]
        if missing and not headers:
            raise MissingCredentials(f"empty header value(s): {', '.join(missing)}")
        return headers
    if auth.type == "bearer":
        if not auth.token:
            raise MissingCredentials("bearer token is empty")
        return {"Authorization": f"Bearer {auth.token}"}
    raise ValueError(f"unsupported auth type: {auth.type}")
