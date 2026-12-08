"""Qwen 출력 보정: <think>/<tool_call> 태그 제거(스트리밍 대응), 텍스트 tool_call 파싱, JSON 추출."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from .base import ToolCall

HIDDEN_TAGS = ("think", "tool_call")


class TagStripper:
    """스트리밍 텍스트에서 <think>…</think>, <tool_call>…</tool_call> 구간을 걸러낸다.

    태그가 청크 경계에서 잘려 와도 동작한다. 걸러낸 구간은 captured 에 보관한다.
    """

    def __init__(self, tags: tuple[str, ...] = HIDDEN_TAGS):
        self.tags = tags
        self.buf = ""
        self.inside: str | None = None
        self.captured: dict[str, list[str]] = {t: [] for t in tags}
        self._current: list[str] = []

    def feed(self, text: str) -> str:
        self.buf += text
        out: list[str] = []
        while self.buf:
            if self.inside is None:
                idx = self.buf.find("<")
                if idx == -1:
                    out.append(self.buf)
                    self.buf = ""
                    break
                out.append(self.buf[:idx])
                self.buf = self.buf[idx:]
                matched = partial = False
                for tag in self.tags:
                    opener = f"<{tag}>"
                    if self.buf.startswith(opener):
                        self.inside = tag
                        self._current = []
                        self.buf = self.buf[len(opener):]
                        matched = True
                        break
                    if opener.startswith(self.buf):
                        partial = True
                if matched:
                    continue
                if partial:
                    break  # 다음 청크를 기다린다
                out.append(self.buf[0])
                self.buf = self.buf[1:]
            else:
                closer = f"</{self.inside}>"
                idx = self.buf.find(closer)
                if idx == -1:
                    keep = len(closer) - 1
                    if len(self.buf) > keep:
                        self._current.append(self.buf[:-keep])
                        self.buf = self.buf[-keep:]
                    break
                self._current.append(self.buf[:idx])
                self.captured[self.inside].append("".join(self._current))
                self.buf = self.buf[idx + len(closer):]
                self.inside = None
        return "".join(out)

    def flush(self) -> str:
        rest, self.buf = self.buf, ""
        if self.inside is None:
            return rest
        self._current.append(rest)
        self.captured[self.inside].append("".join(self._current))
        self.inside = None
        return ""


def strip_hidden(text: str) -> tuple[str, TagStripper]:
    s = TagStripper()
    visible = s.feed(text) + s.flush()
    return visible, s


def new_call_id() -> str:
    return f"call_{uuid.uuid4().hex[:12]}"


def parse_arguments(raw: Any) -> tuple[dict[str, Any], str | None]:
    if isinstance(raw, dict):
        return raw, None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}, None
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        extracted = extract_json_object(str(raw))
        if extracted is None:
            return {}, f"invalid JSON arguments: {str(raw)[:200]}"
        value = extracted
    if isinstance(value, str):  # 이중 인코딩된 경우
        return parse_arguments(value)
    if not isinstance(value, dict):
        return {}, "arguments must be a JSON object"
    return value, None


def parse_text_tool_calls(segments: list[str]) -> list[ToolCall]:
    """<tool_call>{"name": ..., "arguments": {...}}</tool_call> 형식 보정."""
    calls: list[ToolCall] = []
    for seg in segments:
        obj = extract_json_object(seg)
        if not obj or "name" not in obj:
            continue
        args, err = parse_arguments(obj.get("arguments", obj.get("parameters", {})))
        calls.append(
            ToolCall(
                id=new_call_id(),
                name=str(obj["name"]),
                arguments=args,
                raw_arguments=json.dumps(args, ensure_ascii=False),
                parse_error=err,
            )
        )
    return calls


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json_object(text: str) -> dict[str, Any] | None:
    """텍스트에서 첫 JSON 객체를 찾아 파싱한다(코드펜스, 앞뒤 잡음 허용)."""
    if not text:
        return None
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    for cand in candidates:
        cand = cand.strip()
        try:
            value = json.loads(cand)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
        start = cand.find("{")
        while start != -1:
            depth = 0
            in_str = esc = False
            for i in range(start, len(cand)):
                ch = cand[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            value = json.loads(cand[start : i + 1])
                            if isinstance(value, dict):
                                return value
                        except json.JSONDecodeError:
                            pass
                        break
            start = cand.find("{", start + 1)
    return None
