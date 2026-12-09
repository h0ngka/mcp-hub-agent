from mcp_hub.agent.secrets import inject_secrets, redact_secrets


def test_inject_secrets_nested_and_unknown_kept():
    args = {"fields": [{"value": "{{GMLIB_PW}}"}, {"value": "{{OTHER}}"}], "n": 3}
    out = inject_secrets(args, {"GMLIB_PW": "pw-fake-1234"})
    assert out["fields"][0]["value"] == "pw-fake-1234"
    assert out["fields"][1]["value"] == "{{OTHER}}"
    assert out["n"] == 3
    assert args["fields"][0]["value"] == "{{GMLIB_PW}}"  # 원본 불변


def test_inject_secrets_empty_returns_same_value():
    args = {"a": "{{X}}"}
    assert inject_secrets(args, {}) == args


def test_redact_secrets():
    assert redact_secrets('textbox "비밀번호": pw-fake-1234', {"GMLIB_PW": "pw-fake-1234"}) == 'textbox "비밀번호": ***'


def test_redact_secrets_skips_short_values():
    assert redact_secrets("a1b", {"X": "a1b", "Y": ""}) == "a1b"
