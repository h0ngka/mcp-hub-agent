from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from starlette.routing import Route

from . import __version__
from .api import routes_admin, routes_query, routes_tools
from .gateway import create_gateway
from .hub import Hub
from .llm.base import LLMClient
from .llm.openai_compat import OpenAICompatLLM, RequestLogger
from .settings import Settings, get_settings

log = logging.getLogger("mcp_hub")


_SECRET_PATH = re.compile(r"/[A-Za-z0-9_\-=]{32,}")
_SECRET_QUERY = re.compile(r"([?&][A-Za-z_]*(?:oc|key|token|secret)[A-Za-z_]*=)[^&\s\"']+", re.IGNORECASE)


def redact_text(text: str) -> str:
    """URL 경로의 긴 토큰(개인 MCP 링크)과 oc·key·token 쿼리 값을 가린다."""
    return _SECRET_QUERY.sub(r"\1***", _SECRET_PATH.sub("/***", text))


class RedactSecrets(logging.Filter):
    """URL 경로의 긴 토큰(개인 MCP 링크)과 oc·key·token 쿼리 값을 로그에서 가린다."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = redact_text(msg)
        if redacted != msg:
            record.msg, record.args = redacted, None
        return True


def setup_logging(level: str) -> None:
    logging.basicConfig(level=level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactSecrets) for f in handler.filters):
            handler.addFilter(RedactSecrets())
    # 요청 URL 전체를 INFO 로 남기는 HTTP 라이브러리 로그는 끈다
    for name in ("httpx", "httpx2", "httpcore", "mcp.client.streamable_http"):
        logging.getLogger(name).setLevel(logging.WARNING)


def build_llm(settings: Settings) -> LLMClient:
    return OpenAICompatLLM(
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        temperature=settings.llm_temperature,
        timeout_s=settings.llm_timeout_s,
        max_tokens=settings.llm_max_tokens,
        reasoning_effort=settings.llm_reasoning_effort or None,
        extra_body=settings.extra_body(),
        request_logger=RequestLogger(settings.llm_request_log, redact=_llm_log_redactor(settings)),
    )


def _llm_log_redactor(settings: Settings):
    # 파일 기록(LLM_REQUEST_LOG=full)은 로그 필터를 거치지 않으므로 같은 규칙과 LLM 키를 직접 가린다
    key = settings.llm_api_key if len(settings.llm_api_key or "") >= 8 else ""

    def redact(text: str) -> str:
        text = redact_text(text)
        return text.replace(key, "***") if key else text

    return redact


def create_app(settings: Settings | None = None, hub: Hub | None = None, warm_up: bool = True) -> FastAPI:
    if settings is None:
        # servers.yaml 의 ${VAR} 치환이 .env 값을 볼 수 있도록 OS 환경변수로 올린다(이미 있는 값은 유지).
        # settings 를 직접 넘긴 경우(테스트 등)에는 실제 .env 를 건드리지 않는다.
        load_dotenv(".env", override=False)
        settings = get_settings()
    setup_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.api_keys = settings.api_key_map()
        if not app.state.api_keys:
            reason = "HUB_AUTH_ENABLED=false" if not settings.hub_auth_enabled else "HUB_API_KEYS 가 비어 있음"
            log.warning("API 인증이 비활성화되었습니다 (%s). host=%s 에 접속할 수 있는 누구나 Hub 를 사용할 수 있습니다", reason, settings.hub_host)
        app.state.hub = hub or Hub(settings, build_llm(settings))
        if hub is None:
            await app.state.hub.start()
        task = asyncio.create_task(app.state.hub.warm_up()) if warm_up else None
        async with contextlib.AsyncExitStack() as stack:
            if gateway_manager is not None:
                await stack.enter_async_context(gateway_manager.run())
            yield
        if task and not task.done():
            task.cancel()

    app = FastAPI(
        title="MCP Hub Agent",
        version=__version__,
        description="여러 MCP 서버(법령·KOSIS·열린국회 등)를 LLM(OpenRouter 또는 로컬 Ollama) 으로 조합해 답하는 Agent API. "
        "POST /v1/query 의 stream 값으로 JSON / SSE 응답을 고릅니다.",
        lifespan=lifespan,
    )
    app.include_router(routes_admin.router)
    app.include_router(routes_query.router)
    app.include_router(routes_tools.router)

    # MCP 게이트웨이: Hub 자체를 MCP 서버로 노출 (POST /mcp, Streamable HTTP)
    gateway_manager = None
    if settings.gateway_enabled:
        gateway_manager, gateway_asgi = create_gateway(
            get_hub=lambda: app.state.hub,
            get_api_keys=lambda: app.state.api_keys,
            expose_ask=settings.gateway_expose_ask,
            expose_tools=settings.gateway_expose_tools,
        )
        app.router.routes.append(Route("/mcp", endpoint=gateway_asgi, methods=["GET", "POST", "DELETE"]))
    return app


def __getattr__(name: str):
    # `uvicorn mcp_hub.main:app` 에서만 앱을 만든다 (import 시 부작용 방지)
    if name == "app":
        return create_app()
    raise AttributeError(name)
