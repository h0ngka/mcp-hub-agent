"""API 요청/응답 모델 (외부 Agent 와의 계약)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class QueryOptions(BaseModel):
    include_tool_results: bool = Field(True, description="응답 tool_calls 에 결과 미리보기 포함")
    language: str = Field("ko", description="최종 답변 언어")


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=8000, description="자연어 질의")
    stream: bool = Field(False, description="true: SSE 스트리밍, false: JSON 한 번에 응답")
    servers: list[str] | None = Field(None, description="사용할 MCP 서버 id 강제 지정. null 이면 자동 라우팅")
    mode: Literal["answer", "tools_only"] = Field(
        "answer", description="answer: 최종 답변 생성 / tools_only: 답변 없이 도구 결과만"
    )
    max_steps: int | None = Field(None, ge=1, le=12, description="도구 호출 반복 최대 횟수")
    session_id: str | None = Field(None, max_length=128, description="대화 이어가기용 세션 id")
    options: QueryOptions = Field(default_factory=QueryOptions)


class ToolCallRecord(BaseModel):
    call_id: str
    server: str
    tool: str
    arguments: dict[str, Any]
    status: Literal["ok", "error"]
    latency_ms: int
    result_preview: str | None = None
    error: str | None = None


class SourceRecord(BaseModel):
    server: str
    tool: str
    arguments: dict[str, Any]


class ErrorRecord(BaseModel):
    server: str | None = None
    message: str


class UsageRecord(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    steps: int = 0


class QueryResponse(BaseModel):
    request_id: str
    session_id: str | None = None
    answer: str | None
    routed_servers: list[str]
    route_reason: str | None = None
    tool_calls: list[ToolCallRecord]
    sources: list[SourceRecord]
    errors: list[ErrorRecord]
    usage: UsageRecord
    elapsed_ms: int
    finish_reason: Literal["stop", "max_steps", "timeout", "error"] = "stop"


class DirectToolCall(BaseModel):
    server: str
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class DirectToolResult(BaseModel):
    server: str
    tool: str
    is_error: bool
    text: str
    structured: Any = None
    latency_ms: int
