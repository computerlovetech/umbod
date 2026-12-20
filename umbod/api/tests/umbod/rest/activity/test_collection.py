from collections.abc import Callable

import pytest

from umbod.core.activity.collection import ArchiveMode
from umbod.rest.activity.deps import get_archive_mode

from .conftest import ADMIN, BASE, ActivityApi

_PATH = BASE + "/collection"
_WINDOW = {"from": "2026-11-12T12:00:00+01:00", "to": "2026-11-12T12:00:00Z"}


def _all_signals() -> ArchiveMode:
    return "all_signals"


def _logs_only() -> ArchiveMode:
    return "logs_only"


def test_admin_collection_combines_owned_receipts_without_expanding_personal_scope(unseeded_api: ActivityApi) -> None:
    api = unseeded_api
    for app in (api.admin_app, api.personal_app):
        app.dependency_overrides[get_archive_mode] = _logs_only
    for path, count in ((ADMIN, 3), (BASE, 2)):
        response = api.client.get(path + "/collection", params=_WINDOW, headers=api.admin_headers())
        assert response.status_code == 200
        assert response.json()["receipts"][0]["count"] == count


def test_collection_requires_authentication(disabled_harness_api: ActivityApi) -> None:
    assert disabled_harness_api.client.get(_PATH, params=_WINDOW).status_code == 401


def test_collection_uses_authenticated_owner_and_normalizes_receipt_window(unseeded_api: ActivityApi) -> None:
    api = unseeded_api
    api.personal_app.dependency_overrides[get_archive_mode] = _all_signals
    params = {**_WINDOW, "signal": "traces"}
    response = api.client.get(_PATH, params=params, headers=api.headers("alice"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "as_of": "2026-11-12T12:00:00Z", "archive_mode": "all_signals",
        "window": {"start": "2026-11-12T11:00:00Z", "end": "2026-11-12T12:00:00Z"},
        "coverage": "partial", "gaps": "unavailable", "harness_attribution": "unavailable",
        "dispositions": "unavailable", "last_receipt_at": "2026-11-12T11:59:59Z",
        "oldest_pending_age_seconds": 3600,
        "receipts": [{
            "signal": "traces", "state": "pending", "count": 2,
            "first_receipt_at": "2026-11-12T11:00:00Z", "last_receipt_at": "2026-11-12T11:59:59Z",
        }],
    }
    empty = api.client.get(_PATH, params=params, headers=api.headers("bob")).json()
    assert empty["receipts"] == []
    assert empty["last_receipt_at"] is None
    assert empty["oldest_pending_age_seconds"] is None


@pytest.mark.parametrize("mode,expected", [
    (_all_signals, ["logs", "metrics", "traces"]),
    (_logs_only, ["logs"]),
])
def test_unfiltered_collection_includes_only_captured_signals(
    unseeded_api: ActivityApi, mode: Callable[[], ArchiveMode], expected: list[str],
) -> None:
    api = unseeded_api
    api.personal_app.dependency_overrides[get_archive_mode] = mode
    response = api.client.get(
        _PATH, params={**_WINDOW, "from": "2026-08-14T12:00:00Z"}, headers=api.headers("alice"),
    )
    assert response.status_code == 200
    assert [row["signal"] for row in response.json()["receipts"]] == expected


@pytest.mark.parametrize("changes", [
    {"start": "secret"}, {"owner": "secret"}, {"harness": "secret"}, {"signal": "secret"}, {"model": "secret"},
    {"from": "2026-11-12T12:00:00Z"}, {"from": "2026-08-14T11:59:59Z"},
    {"to": "2026-11-12T12:00:00"}, {"to": "1789000000"}, {"to": "2026-11-31T12:00:00Z"},
])
def test_collection_rejects_unsupported_filters_and_invalid_windows(
    validation_api: ActivityApi, changes: dict[str, str],
) -> None:
    response = validation_api.client.get(_PATH, params={**_WINDOW, **changes}, headers=validation_api.headers("alice"))
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert "secret" not in response.text


@pytest.mark.parametrize("mode", ["disabled", "logs_only"])
def test_uncaptured_signals_are_unavailable(disabled_harness_api: ActivityApi, mode: str) -> None:
    api = disabled_harness_api
    if mode == "logs_only":
        api.personal_app.dependency_overrides[get_archive_mode] = _logs_only
    response = api.client.get(_PATH, params={**_WINDOW, "signal": "metrics"}, headers=api.headers("alice"))
    assert response.status_code == 200
    assert response.json()["archive_mode"] == mode
    assert response.json()["coverage"] == "unavailable"
    assert response.json()["receipts"] == []
    assert response.json()["oldest_pending_age_seconds"] is None


def test_collection_reader_failure_is_safe_and_retryable(disabled_harness_api: ActivityApi) -> None:
    api = disabled_harness_api
    api.personal_app.dependency_overrides[get_archive_mode] = _all_signals
    response = api.client.get(_PATH, params=_WINDOW, headers=api.headers("alice"))
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"reason": "collection_unavailable", "retryable": True}}
