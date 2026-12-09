import json

from mcp_hub.agent.script_fix import fix_answer_script, fix_particles, foreign_han_lines, foreign_tokens
from tests.fakes import FakeLLM


def rep(mapping: dict) -> str:
    return json.dumps({"replacements": mapping}, ensure_ascii=False)


def test_detects_mixed_chinese_but_not_parenthesized_hanja():
    text = "\n".join(
        [
            "## 장(章)별 구성",  # 괄호 병기: 정상
            "### 📌立法目的 (제1조)",  # 섞임
            "14.8만 명 수준으로相对稳定한 추이",  # 섞임
            "청년 실업률은 6.1%입니다.",  # 정상
            "법률（法律） 표기",  # 전각 괄호 병기: 정상
        ]
    )
    assert foreign_han_lines(text) == [1, 2]
    # 낱말은 앞뒤로 붙은 한글까지 포함한다
    assert foreign_tokens(text) == ["立法目的", "수준으로相对稳定한"]


def test_fix_particles_only_fixes_wrong_euro():
    assert fix_particles("별도 법률으로 제정") == "별도 법률로 제정"  # ㄹ 받침
    assert fix_particles("제도으로") == "제도로"  # 받침 없음
    assert fix_particles("방법으로, 경로를 통해, 서울로") == "방법으로, 경로를 통해, 서울로"  # 바르면 그대로


async def test_fix_answer_script_rewrites_only_mixed_words():
    answer = "첫 줄은 정상입니다.\n### 📌立法目的 (제1조)\n끝."
    llm = FakeLLM([], fix_json=rep({"立法目的": "입법 목적"}))
    fixed, usage = await fix_answer_script(llm, answer)
    assert fixed == "첫 줄은 정상입니다.\n### 📌입법 목적 (제1조)\n끝."
    sent = llm.fix_calls[0][-1]["content"]
    assert "立法目的" in sent and "첫 줄은 정상입니다" not in sent  # 섞인 낱말과 그 줄만 보낸다
    assert usage.prompt_tokens == 30


async def test_retry_when_replacement_still_has_hanja_and_particle_fixed_in_code():
    answer = "근로시간 단축을 별도 법률로是新하는 법안\n중소기업体的 청년 지원"
    llm = FakeLLM(
        [],
        fix_json=[
            rep({"법률로是新하는": "법률으로 새로 만드는", "중소기업体的": "중소기업体内的"}),  # 둘째는 한자가 남음
            rep({"중소기업体的": "중소기업의"}),
        ],
    )
    fixed, usage = await fix_answer_script(llm, answer)
    assert fixed == "근로시간 단축을 별도 법률로 새로 만드는 법안\n중소기업의 청년 지원"
    assert len(llm.fix_calls) == 2
    retry_msg = llm.fix_calls[1][-1]["content"]
    assert "중소기업体内的" in retry_msg and "법률로是新하는" not in retry_msg  # 실패한 낱말만 다시 묻는다
    assert usage.prompt_tokens == 60


async def test_keeps_original_when_fix_keeps_failing():
    answer = "수준으로相对稳定한 추이"
    llm = FakeLLM([], fix_json=[rep({"수준으로相对稳定한": "수준으로相对稳定한"}), "not json"])
    fixed, _ = await fix_answer_script(llm, answer)
    assert fixed == answer


async def test_fix_answer_script_skips_llm_when_clean():
    llm = FakeLLM([])
    fixed, _ = await fix_answer_script(llm, "장(章)별 구성은 다음과 같습니다.")
    assert fixed == "장(章)별 구성은 다음과 같습니다."
    assert llm.fix_calls == []


async def test_replaces_whole_words_only_and_keeps_parenthesized_hanja():
    # '章' 이 괄호 병기와 일반 표기에 모두 나올 때 병기는 그대로, 실패한 낱말 속 부분은 건드리지 않는다
    answer = "장(章)별 구성, 제1章 총칙\n중소기업体的 지원과 体的 표현"
    llm = FakeLLM(
        [],
        fix_json=[
            rep({"章": "장", "중소기업体的": "중소기업体内的", "体的": "의"}),
            rep({"중소기업体的": "중소기업体内的"}),  # 재요청도 실패 → 원래 낱말 유지
        ],
    )
    fixed, _ = await fix_answer_script(llm, answer)
    assert fixed == "장(章)별 구성, 제1장 총칙\n중소기업体的 지원과 의 표현"
