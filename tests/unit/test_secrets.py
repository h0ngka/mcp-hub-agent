import pytest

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


async def test_client_fail_path_redacts_secret_in_log_and_health(caplog):
    import logging

    from mcp_hub.connectors.client import BoundSession, MCPCallError, MCPServerClient
    from mcp_hub.connectors.registry import ServerConfig

    secret = "pw-fake-1234"

    class BoomSession:
        async def call_tool(self, name, arguments):
            raise RuntimeError(f"server rejected input {arguments['text']}")

    client = MCPServerClient(ServerConfig(id="library", name="l", url="http://x/mcp", secrets={"GMLIB_PW": secret}))
    bound = BoundSession(client, BoomSession())
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(MCPCallError) as ei:
            await bound.call_tool("browser_type", {"text": secret})
    assert secret not in str(ei.value)
    assert secret not in (client.health.last_error or "")
    assert secret not in caplog.text
    assert "***" in client.health.last_error
