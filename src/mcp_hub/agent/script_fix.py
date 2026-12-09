"""한국어 답변에 섞인 중국어 표현을 고친다.

qwen4 는 프롬프트로 금지해도 한국어 답변 중간에 중국어 단어를 섞는 일이 있다
(2026-12-09 측정: 규칙 전 18개 중 3개, 규칙 후 18개 중 2개. 예: '立法目的', '相对稳定한').

방식 (실측으로 고름):
- 줄 전체를 고쳐 달라고 하면 모델이 원문을 그대로 돌려주는 일이 잦다. 그래서 중국어가 붙은 낱말
  (앞뒤에 붙은 한글 포함, 예: '수준으로相对稳定한')만 보내고 그 낱말을 바꿀 말만 받는다.
- 바꾼 말에 한자가 남으면 그 사실을 알려 주고 한 번 더 묻는다. 그래도 남으면 원래 낱말을 둔다.
- '법률으로' 같은 조사 오류는 프롬프트로 막히지 않아 코드로 고친다(fix_particles).
- 괄호 안 한자 병기(예: '장(章)')는 정상 표기로 보고 건드리지 않는다.
"""

from __future__ import annotations

import json
import logging
import re

from ..llm.base import LLMClient, Usage
from ..llm.textproc import extract_json_object

log = logging.getLogger(__name__)

_HAN_CHARS = "㐀-䶿一-鿿豈-﫿"
_HAN = re.compile(f"[{_HAN_CHARS}]+")
# 한자가 하나 이상 있고, 앞뒤로 공백 없이 붙은 한글·한자까지 한 낱말로 본다
_TOKEN = re.compile(f"[가-힣{_HAN_CHARS}]*[{_HAN_CHARS}][가-힣{_HAN_CHARS}]*")
_OPEN, _CLOSE = "(（", ")）"

FIX_SYSTEM = (
    "한국어 답변 속 낱말 몇 개에 중국어(한자)가 섞여 있다. 각 낱말을 문맥에 맞는 자연스러운 한국어로 바꿔라. "
    "중국어 부분은 소리 나는 대로 옮기지 말고 뜻으로 옮기며, 한자를 하나도 남기지 않는다. "
    "낱말에 붙어 있던 한국어(조사·어미 등)는 뜻을 살려 이어 붙인다. "
    '반드시 JSON 으로만 답하라: {"replacements": {"원래 낱말": "바꾼 말", ...}}'
)
RETRY_NOTE = "다음 낱말은 바꾼 말에 아직 한자가 남아 있다. 한자를 쓰지 말고 한글로만 다시 바꿔라: "


def _parenthesized(text: str, start: int, end: int) -> bool:
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    return bool(before and after and before in _OPEN and after in _CLOSE)


def foreign_tokens(text: str) -> list[str]:
    """중국어가 섞인 낱말 목록(중복 제거, 나온 순서). 괄호 병기 한자는 뺀다."""
    found = [m.group() for m in _TOKEN.finditer(text) if not _parenthesized(text, m.start(), m.end())]
    return list(dict.fromkeys(found))


def foreign_han_lines(text: str) -> list[int]:
    """중국어가 섞인 줄 번호(0부터)."""
    return [i for i, line in enumerate(text.split("\n")) if foreign_tokens(line)]


def _jongseong(ch: str) -> int | None:
    code = ord(ch) - 0xAC00
    return code % 28 if 0 <= code < 11172 else None


def fix_particles(text: str) -> str:
    """받침이 없거나 ㄹ 받침인 글자 뒤의 '으로'를 '로'로 고친다(법률으로 → 법률로).

    이 형태는 표준어에서 늘 틀린 것이라 안전하다. 반대('로' → '으로')는 '경로' 같은 낱말을 망칠 수 있어 하지 않는다.
    """
    return re.sub(r"([가-힣])으로", lambda m: m.group(1) + ("로" if _jongseong(m.group(1)) in (0, 8) else "으로"), text)


def _valid(word: str, new: object) -> bool:
    return isinstance(new, str) and bool(new.strip()) and not _HAN.search(new) and len(new) <= 4 * len(word) + 20


async def _ask(llm: LLMClient, payload: dict, usage: Usage) -> dict:
    resp = await llm.chat(
        [{"role": "system", "content": FIX_SYSTEM}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        json_mode=True,
    )
    usage.add(resp.usage)
    reps = (extract_json_object(resp.content) or {}).get("replacements")
    return reps if isinstance(reps, dict) else {}


async def fix_answer_script(llm: LLMClient, answer: str) -> tuple[str, Usage]:
    """섞인 낱말이 없으면 LLM 을 부르지 않고 그대로 돌려준다."""
    usage = Usage()
    words = foreign_tokens(answer)
    if not words:
        return answer, usage
    lines = answer.split("\n")
    context = {w: next(line for line in lines if w in line).strip()[:300] for w in words}

    reps = await _ask(llm, {"words": [{"word": w, "context": context[w]} for w in words]}, usage)
    good = {w: reps[w] for w in words if _valid(w, reps.get(w))}
    bad = [w for w in words if w not in good]
    if bad:
        note = RETRY_NOTE + ", ".join(f"{w} → {reps.get(w)}" for w in bad)
        reps2 = await _ask(llm, {"note": note, "words": [{"word": w, "context": context[w]} for w in bad]}, usage)
        good.update({w: reps2[w] for w in bad if _valid(w, reps2.get(w))})

    # 낱말 단위로만 바꾼다: str.replace 는 괄호 병기 '(章)'나 교정에 실패한 더 긴 낱말 속 부분까지 바꿨다
    def swap(m: re.Match[str]) -> str:
        w = m.group()
        if w not in good or _parenthesized(m.string, m.start(), m.end()):
            return w
        return fix_particles(good[w])

    fixed = _TOKEN.sub(swap, answer)
    log.info("script fix: %d/%d mixed words rewritten", len(good), len(words))
    return fixed, usage
