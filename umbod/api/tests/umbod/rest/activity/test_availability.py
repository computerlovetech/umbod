from asyncio import CancelledError

import pytest

from umbod.core.activity.ports import ActivitySourceUnavailable
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.usage import OwnedUsageQuery, UsageReader, UsageSummary
from umbod.rest.activity.deps import PersonalMcpActivityReader, get_mcp_activity_usage_reader
from umbod.rest.activity.models import ActivityOverviewResponse

from .conftest import BASE, DETAIL, NOW, SESSIONS, ActivityApi


def test_overview_preserves_mcp_summary_when_harness_is_disabled(seeded_disabled_harness_api: ActivityApi) -> None:
    response = seeded_disabled_harness_api.client.get(BASE, headers=seeded_disabled_harness_api.headers("alice"))

    assert response.status_code == 200
    overview = ActivityOverviewResponse.model_validate(response.json())
    assert overview.harness.status == "unavailable"
    assert overview.mcp.status == "available"
    assert overview.mcp.summary.totals.tool.success == 1


def test_overview_preserves_harness_summary_when_mcp_usage_is_disabled(unseeded_api: ActivityApi) -> None:
    unseeded_api.settings.personal_usage.enabled = False
    response = unseeded_api.client.get(BASE, headers=unseeded_api.headers("alice"))

    assert response.status_code == 200
    overview = ActivityOverviewResponse.model_validate(response.json())
    assert overview.harness.status == "available"
    assert overview.harness.summary.outcomes.success == 2
    assert overview.mcp.status == "unavailable"


def test_mcp_readiness_failure_does_not_abort_harness_overview(
    unseeded_api: ActivityApi, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_readiness() -> None:
        raise PersistenceStartupError("private availability detail")

    monkeypatch.setattr(unseeded_api.persistence.readiness, "ensure_ready", fail_readiness)
    response = unseeded_api.client.get(BASE, headers=unseeded_api.headers("alice"))

    assert response.status_code == 200
    overview = ActivityOverviewResponse.model_validate(response.json())
    assert overview.harness.status == "available"
    assert overview.mcp.status == "unavailable"
    assert "private availability detail" not in response.text


class FailingUsageReader:
    def __init__(self, failure: BaseException) -> None:
        self._failure = failure

    async def count_usage(self, query: OwnedUsageQuery) -> UsageSummary:
        raise self._failure


@pytest.mark.parametrize("storage_failure", [
    PersistenceBusyError("private storage error"),
    PersistenceOperationError("private storage error"),
    PersistenceDecodingError("usage", "count", ValueError("private storage error")),
])
def test_mcp_usage_read_failure_does_not_abort_harness_overview(
    unseeded_api: ActivityApi, storage_failure: Exception,
) -> None:
    def failing_usage_reader() -> UsageReader:
        return FailingUsageReader(storage_failure)

    unseeded_api.personal_app.dependency_overrides[get_mcp_activity_usage_reader] = failing_usage_reader
    response = unseeded_api.client.get(BASE, headers=unseeded_api.headers("alice"))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    overview = ActivityOverviewResponse.model_validate(response.json())
    assert overview.harness.status == "available"
    assert overview.mcp.status == "unavailable"
    assert "private storage error" not in response.text


class ReadyPersistence:
    async def ensure_ready(self) -> None:
        return None


@pytest.mark.asyncio
async def test_mcp_source_unavailability_does_not_retain_the_storage_error() -> None:
    reader = PersonalMcpActivityReader(
        True, ReadyPersistence(), FailingUsageReader(PersistenceOperationError("private storage error")),
    )

    with pytest.raises(ActivitySourceUnavailable) as failure:
        await reader.summarize(OwnedUsageQuery(owner_id="a" * 64, days=7, as_of=NOW))

    assert failure.value.__cause__ is None
    assert failure.value.__context__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize("unexpected_failure", [RuntimeError("reader defect"), CancelledError()])
async def test_mcp_reader_preserves_unexpected_failures_and_cancellation(unexpected_failure: BaseException) -> None:
    reader = PersonalMcpActivityReader(True, ReadyPersistence(), FailingUsageReader(unexpected_failure))

    with pytest.raises(type(unexpected_failure)) as failure:
        await reader.summarize(OwnedUsageQuery(owner_id="a" * 64, days=7, as_of=NOW))

    assert failure.value is unexpected_failure


def test_overview_returns_typed_unavailable_states_when_both_sources_are_disabled(
    disabled_harness_api: ActivityApi,
) -> None:
    api = disabled_harness_api
    api.settings.personal_usage.enabled = False
    headers = api.headers("alice")
    profile = api.client.get("/api/me/profile", headers=headers)
    response = api.client.get(BASE, headers=headers)

    assert profile.status_code == 200
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    overview = ActivityOverviewResponse.model_validate(response.json())
    assert overview.harness.status == overview.mcp.status == "unavailable"
    assert overview.identity_key == profile.json()["identity_key"]


@pytest.mark.parametrize("path", [SESSIONS, DETAIL])
def test_sessions_return_503_when_harness_is_disabled(disabled_harness_api: ActivityApi, path: str) -> None:
    response = disabled_harness_api.client.get(path, headers=disabled_harness_api.headers("alice"))

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
