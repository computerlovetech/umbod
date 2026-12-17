import pytest

from umbod.core.persistence.runtime import PersistenceStartupError

from .conftest import BASE, ActivityApi

_WINDOW = {"from": "2026-11-11T12:00:00Z", "to": "2026-11-12T12:00:00Z"}


def test_disabled_mcp_usage_is_not_retryable(unseeded_api: ActivityApi) -> None:
    api = unseeded_api
    api.settings.personal_usage.enabled = False
    response = api.client.get(BASE + "/mcp/summary", params=_WINDOW, headers=api.headers("alice"))

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"reason": "mcp_unavailable", "retryable": False}}


def test_mcp_readiness_failure_is_safe_and_retryable(
    unseeded_api: ActivityApi, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_readiness() -> None:
        raise PersistenceStartupError("private availability detail")

    api = unseeded_api
    monkeypatch.setattr(api.persistence.readiness, "ensure_ready", fail_readiness)
    response = api.client.get(BASE + "/mcp/summary", params=_WINDOW, headers=api.headers("alice"))

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"reason": "mcp_unavailable", "retryable": True}}
