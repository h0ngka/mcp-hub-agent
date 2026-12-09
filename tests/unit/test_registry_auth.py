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
    servers = load_servers(
        "config/servers.yaml",
        env={"BILL_MCP_URL": "https://x/p/mcp", "LAW_OC": "oc", "GMLIB_ID": "fake-id", "GMLIB_PW": "fake-pw"},
    )
    ids = [s.id for s in servers]
    assert ids == ["law", "kosis", "bill", "library"]
    assert servers[2].url == "https://x/p/mcp"
    assert servers[0].url == "https://mcp.gomdori.app/law?oc=oc"
    assert build_headers(servers[0].auth) == {}


def test_shipped_library_server_config():
    env = {"GMLIB_ID": "fake-id", "GMLIB_PW": "fake-pw"}
    lib = {s.id: s for s in load_servers("config/servers.yaml", env=env)}["library"]
    assert lib.url == "http://127.0.0.1:8931/mcp"  # PLAYWRIGHT_MCP_URL 이 없으면 기본값
    assert lib.session_mode == "per_request"
    assert lib.secrets == {"GMLIB_ID": "fake-id", "GMLIB_PW": "fake-pw"}
    assert lib.route_requires_keywords == ["예약"]
    assert lib.gateway_passthrough is False and lib.requires_api_key is True and lib.repeat_call_guard is False
    assert "browser_handle_dialog" in lib.tool_allowlist and not lib.tool_allowed("browser_evaluate")
    assert lib.tool_call_limits["browser_fill_form"] == 1
    # 검색은 URL, 로그인은 fill_form 1회: browser_type 은 노출하지 않고 0회로 막는다
    assert not lib.tool_allowed("browser_type") and lib.tool_call_limits["browser_type"] == 0
    assert lib.tool_call_limits["browser_handle_dialog"] == 5
    # 자리표시자만 안내하고 실제 값은 프롬프트에 들어가지 않는다
    assert "{{GMLIB_ID}}" in lib.agent_hint and "{{GMLIB_PW}}" in lib.agent_hint
    assert "fake-pw" not in lib.agent_hint
    assert lib.hints_for("browser_click", "alert: 아이디 또는 비밀번호가 틀립니다.")
    assert lib.hints_for("browser_wait_for", "alert: 아이디 또는 비밀번호가 틀립니다.")
    # 확인 문구는 완료가 아니라는 안내
    assert any("완료" in h for h in lib.hints_for("browser_click", "confirm: 예약하시겠습니까?"))
    # 매 실패 문구에 붙는 "로그인이 제한이 됩니다"는 제한 안내로 오인하지 않는다
    fail = "아이디 또는 비밀번호가 틀립니다.\n1회 실패하였습니다.\n3회이상 실패 시 일시적으로 로그인이 제한이 됩니다."
    assert not any("제한된 상태" in h for h in lib.hints_for("browser_click", fail))


def test_library_requires_api_key_defaults_true():
    base = {"GMLIB_ID": "fake-id", "GMLIB_PW": "fake-pw"}
    for env in (base, {**base, "LIBRARY_REQUIRES_API_KEY": ""}):
        lib = {s.id: s for s in load_servers("config/servers.yaml", env=env)}["library"]
        assert lib.requires_api_key is True


def test_library_requires_api_key_can_be_disabled_by_env():
    env = {"GMLIB_ID": "fake-id", "GMLIB_PW": "fake-pw", "LIBRARY_REQUIRES_API_KEY": "false"}
    lib = {s.id: s for s in load_servers("config/servers.yaml", env=env)}["library"]
    assert lib.requires_api_key is False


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


def _library_hub(**settings_kw):
    from mcp_hub.hub import Hub
    from mcp_hub.settings import Settings

    hub = Hub(Settings(_env_file=None, **settings_kw), llm=None)
    hub._apply(parse_servers({"servers": [{"id": "library", "name": "library", "url": "https://x", "requires_api_key": True}]}, {}))
    return hub


def test_requires_api_key_server_disabled_without_keys():
    hub = _library_hub(hub_api_keys="")
    c = hub.clients["library"]
    assert c.available is False
    assert c.health.status == "missing_credentials"
    assert c.health.last_error == "HUB_API_KEYS 가 설정돼야 사용할 수 있는 서버"


def test_requires_api_key_server_enabled_with_keys():
    hub = _library_hub(hub_api_keys="claude:secret")
    assert hub.clients["library"].available is True


def test_new_server_flags_default_to_existing_behavior():
    cfg = parse_servers({"servers": [{"id": "a", "name": "a", "url": "https://x"}]}, {})[0]
    assert cfg.gateway_passthrough is True and cfg.requires_api_key is False
