import pytest

from mcp_hub.connectors.auth_providers import MissingCredentials, build_headers
from mcp_hub.connectors.registry import AuthConfig, RegistryError, expand_env, load_servers, parse_servers
from mcp_hub.connectors.resilience import CircuitBreaker


def test_expand_env_with_default():
    env = {"TOKEN": "abc"}
    assert expand_env("Bearer ${TOKEN}", env) == "Bearer abc"
    assert expand_env("${MISSING:-x}", env) == "x"
    assert expand_env({"a": ["${TOKEN}"]}, env) == {"a": ["abc"]}
    assert expand_env("${MISSING}", env) == ""


def test_parse_servers_and_validation():
    data = {"servers": [{"id": "law", "name": "L", "url": "https://x", "auth": {"type": "bearer", "token": "${T}"}}]}
    servers = parse_servers(data, {"T": "t1"})
    assert servers[0].auth.token == "t1"
    assert servers[0].timeout_s == 30

    with pytest.raises(RegistryError):
        parse_servers({"servers": [data["servers"][0], data["servers"][0]]}, {})
    with pytest.raises(ValueError):
        parse_servers({"servers": [{"id": "bad__id", "name": "x", "url": "u"}]}, {})
    with pytest.raises(RegistryError):
        parse_servers({"nope": []}, {})


def test_shipped_servers_yaml_loads():
    servers = load_servers("config/servers.yaml", env={"BILL_MCP_URL": "https://x/p/mcp", "LAW_OC": "oc"})
    ids = [s.id for s in servers]
    assert ids == ["law", "kosis", "bill"]
    assert servers[2].url == "https://x/p/mcp"
    assert servers[0].url == "https://mcp.gomdori.app/law?oc=oc"
    assert build_headers(servers[0].auth) == {}


def test_tool_allow_deny():
    s = parse_servers({"servers": [{"id": "a", "name": "a", "url": "u", "tool_denylist": ["x"]}]}, {})[0]
    assert s.tool_allowed("y") and not s.tool_allowed("x")


def test_build_headers():
    assert build_headers(AuthConfig()) == {}
    assert build_headers(AuthConfig(type="header", headers={"law_oc": "id", "empty": ""})) == {"law_oc": "id"}
    with pytest.raises(MissingCredentials):
        build_headers(AuthConfig(type="bearer", token=""))
    with pytest.raises(MissingCredentials):
        build_headers(AuthConfig(type="header", headers={"k": ""}))


def test_circuit_breaker():
    now = [0.0]
    cb = CircuitBreaker(threshold=2, reset_s=10, clock=lambda: now[0])
    cb.record_failure()
    assert cb.allow()
    cb.record_failure()
    assert cb.state == "open" and not cb.allow()
    now[0] = 11
    assert cb.state == "half_open" and cb.allow()
    cb.record_success()
    assert cb.state == "closed"


def test_mask_url():
    from mcp_hub.connectors.registry import mask_url

    assert mask_url("https://h.app/mcp") == "https://h.app/mcp"
    assert mask_url("https://h.app/u/abcdefghijklmnopqrstuvwxyz123/mcp") == "https://h.app/u/***/mcp"
    assert mask_url("https://h.app/mcp?token=secret") == "https://h.app/mcp?***"
    assert mask_url("") == ""


def test_empty_url_server_is_missing_credentials():
    from mcp_hub.hub import Hub
    from mcp_hub.settings import Settings

    hub = Hub(Settings(_env_file=None), llm=None)
    hub._apply(parse_servers({"servers": [{"id": "b", "name": "b", "url": "${NOPE}"}]}, {}))
    assert hub.clients["b"].health.status == "missing_credentials"
    assert hub.available_servers() == []


def test_auth_switch_keeps_keys_but_disables_auth():
    from mcp_hub.settings import Settings

    on = Settings(_env_file=None, hub_api_keys="claude:k1", hub_auth_enabled=True)
    off = Settings(_env_file=None, hub_api_keys="claude:k1", hub_auth_enabled=False)
    assert on.api_key_map() == {"k1": "claude"}
    assert off.api_key_map() == {}
