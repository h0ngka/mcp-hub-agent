"""Orchestrator 가 내보내는 이벤트. JSON 집계기와 SSE 인코더가 같은 이벤트를 소비한다.

이벤트 순서(정상): start → route → (tool_call → tool_result)* → token* → done
- answer_reset: 이미 보낸 token 이 최종 답변이 아니었음(그 뒤 도구 호출이 이어짐). 클라이언트는 화면의 답변을 지운다.
- error: 서버/도구 단위 오류. fatal=true 면 곧 done(finish_reason=error) 이 온다.
- done: 최종 결과(QueryResponse 와 같은 구조). 최종 답변의 기준은 항상 done.answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

EventType = Literal["start", "route", "tool_call", "tool_result", "token", "answer_reset", "error", "done"]


@dataclass
class AgentEvent:
    type: EventType
    data: dict[str, Any] = field(default_factory=dict)
