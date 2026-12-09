from mcp_hub.agent.prompts import agent_system


def test_korean_answer_forbids_mixing_chinese():
    text = agent_system({}, "ko")
    assert "한국어로만" in text
    assert "중국어" in text


def test_other_language_has_no_korean_only_rule():
    text = agent_system({}, "en")
    assert "English" in text
    assert "한국어로만" not in text
