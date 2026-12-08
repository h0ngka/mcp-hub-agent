"""단위 테스트가 실제 .env / 셸 환경변수의 영향을 받지 않도록 격리한다."""

import pytest

from mcp_hub.settings import Settings

_SETTING_ENV_NAMES = [name.upper() for name in Settings.model_fields]


@pytest.fixture(autouse=True)
def _isolate_settings_env(request, monkeypatch):
    if request.node.get_closest_marker("integration"):
        return  # 통합 테스트는 실제 .env 를 쓴다
    for name in _SETTING_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
