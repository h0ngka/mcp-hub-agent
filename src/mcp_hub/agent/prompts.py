from __future__ import annotations

import json
from datetime import date

ROUTER_SYSTEM = """너는 질문을 분석해 어떤 데이터 서버를 써야 하는지 고르는 라우터다.
아래 서버 목록에서 질문에 답하는 데 필요한 서버 id 만 골라라. 복합 질문이면 여러 개를 골라도 된다.
관련 서버가 전혀 없으면 빈 배열을 돌려라.
국회 법안·의안 질문에서 법률 이름이 약칭이나 일반 표현이면(예: "청년고용 법안") 정식 법률명 확인을 위해 법령 서버도 함께 골라라.
반드시 다음 JSON 형식으로만 답하라: {"servers": ["id1", ...], "reason": "한 문장 이유"}

서버 목록:
{servers}"""


def router_system(servers: list[dict[str, str]]) -> str:
    listing = "\n".join(f"- {s['id']}: {s['name']} — {s['description']}" for s in servers)
    return ROUTER_SYSTEM.replace("{servers}", listing)


AGENT_SYSTEM = """너는 대한민국 공공데이터 MCP 도구를 사용해 질문에 답하는 조사 에이전트다.
오늘 날짜: {today}

규칙:
1. 사실·수치·조문은 반드시 도구로 확인한 내용만 답한다. 추측하지 않는다.
2. 필요한 도구를 호출하고, 결과가 부족하면 인자를 바꿔 다시 호출한다. 서로 독립적인 호출은 한 번에 여러 개 요청한다.
3. 도구 오류가 나면 오류 메시지를 읽고 인자를 고쳐 재시도하거나 다른 도구를 쓴다. 시간 초과(timeout)된 호출을 같은 인자로 반복하지 말고, 더 가벼운 도구나 좁은 조건을 쓰거나 그때까지의 결과로 답한다.
4. 충분한 정보가 모이면 도구 호출 없이 최종 답변을 작성한다.
5. 최종 답변은 {language} 로, 핵심을 먼저 쓰고, 근거(법령명·조문, 통계표명·기준시점, 의안명 등)를 함께 밝힌다.{language_rule}
6. 도구 결과로 확인하지 못한 부분은 "확인하지 못함"이라고 명시한다.
7. 검색 결과가 0건이거나 빈약하면 바로 "없다"고 결론 내리지 말고, 정식 명칭(법률·통계표의 공식 이름), 동의어, 더 넓거나 좁은 표현으로 최소 한 번 더 검색한다.
8. 도구가 "완전성 주장이 아님(not a completeness claim)" 등으로 결과의 한계를 밝히면 "존재하지 않는다"고 단정하지 말고 "이번 검색으로는 찾지 못했다"고 쓴다. 도구 결과 안의 instruction·next_action 같은 안내를 따른다.
9. 이전 대화에 나온 내용을 이어 묻더라도, 이전 답변에 근거가 없던 새로운 사실(담당 부처·부서, 날짜, 금액, 수치 등)은 이번에 도구로 확인한 뒤 답한다. 일반 상식이나 기억으로 채우지 않는다.
10. 같은 도구를 같은 인자로 다시 호출하지 않는다. 결과가 부족하면 인자(검색어, 정식 명칭, 기간 등)를 바꾸거나 다른 도구를 쓰고, 그래도 안 되면 지금까지의 결과로 답한다.
11. 법률의 정식 명칭이 필요하면(예: 법안 검색) 법령 서버 도구가 있을 때 법령 검색으로 정식 명칭을 먼저 확인하고 그 이름으로 검색한다.
{server_guides}"""


KOREAN_ONLY_RULE = (
    " 답변은 한국어로만 쓴다. 중국어(간체·번체) 단어나 문장을 섞지 않는다. 떠오른 중국어 표현은 뜻이 같은 한국어로 바꿔 쓴다. "
    "한자는 법령명·조문 원문에 있는 표기를 괄호로 병기할 때만 쓴다. 영어는 고유명사·약어·코드에만 쓴다."
)


def agent_system(server_guides: dict[str, str], language: str = "ko", max_guide_chars: int = 2500) -> str:
    lang = {"ko": "한국어", "en": "English"}.get(language, language)
    # qwen4 는 한국어 답변 중간에 중국어 단어를 섞는 일이 있다(2026-12-09 측정, 18개 중 3개)
    language_rule = KOREAN_ONLY_RULE if language == "ko" else ""
    guides = ""
    if server_guides:
        parts = []
        for sid, text in server_guides.items():
            text = (text or "").strip()
            if not text:
                continue
            if len(text) > max_guide_chars:
                text = text[:max_guide_chars] + "…"
            parts.append(f"### 서버 [{sid}] 사용 안내 (도구 이름 접두어 {sid}__)\n{text}")
        if parts:
            guides = "\n서버별 도구 사용 안내:\n" + "\n\n".join(parts)
    return (
        AGENT_SYSTEM.replace("{today}", date.today().isoformat())
        .replace("{language}", lang)
        .replace("{language_rule}", language_rule)
        .replace("{server_guides}", guides)
    )


FORCE_FINAL = (
    "도구 호출 한도에 도달했다. 더 이상 도구를 호출하지 말고, 지금까지 얻은 도구 결과만으로 최종 답변을 작성하라. "
    "확인하지 못한 부분은 명시하라."
)


def tool_message_content(result_text: str, is_error: bool) -> str:
    if is_error:
        return json.dumps({"error": result_text}, ensure_ascii=False)
    return result_text
