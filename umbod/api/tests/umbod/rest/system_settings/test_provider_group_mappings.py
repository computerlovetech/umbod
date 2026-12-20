import json
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.configuration import in_memory_app_settings
from umbod.core.persistence import (
    DatabaseSession,
    PersistenceBusyError,
    PersistenceOperationError,
    ReadSession,
    TransactionMode,
)
from umbod.infrastructure import AppPersistenceRuntime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_PATH = "/api/admin/system-settings/provider-group-mappings"
_GROUPS = "/api/admin/groups"
_RULE = {
    "external_value": " Staff ",
    "group_id": "umbod-admins",
}
_RESET = {"operation": "reset"}
_UNAVAILABLE = {"detail": {"code": "system_settings_unavailable"}}


def _headers(group: str) -> dict[str, str]:
    token = json.dumps(
        {"signature": "trusted", "claims": {"sub": group, "groups": [group]}}
    )
    return {"Authorization": f"Bearer {token}"}


_ADMIN = _headers("umbod-admins")


@pytest.fixture(autouse=True)
def runtime_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    availability = tmp_path / "availability.json"
    availability.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv(
        "UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability)
    )


def _settings(auth_mode: str = "jwt") -> APISettings:
    settings = in_memory_app_settings()
    settings.rest.metrics_enabled = False
    settings.admin_authentication.mode = auth_mode
    settings.admin_authentication.jwt_header_name = "Authorization"
    return settings


def _client(auth_mode: str = "jwt") -> TestClient:
    return TestClient(create_app(_settings(auth_mode), []))


@pytest.fixture
def jwt_settings() -> APISettings:
    return _settings()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with _client() as transport:
        yield transport


def _set(client: TestClient, *mappings: dict[str, str]) -> dict[str, object]:
    response = client.patch(
        _PATH, json={"operation": "set", "mappings": mappings}, headers=_ADMIN
    )
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def _register(client: TestClient, group_id: str) -> None:
    assert (
        client.post(_GROUPS, json={"group_id": group_id}, headers=_ADMIN).status_code
        == 204
    )


def test_admin_route_returns_uncached_built_in_default(client: TestClient) -> None:
    response = client.get(_PATH, headers=_ADMIN)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"mappings": [], "source": "built_in_default"}


def test_registered_groups_are_not_suggested_before_save_or_after_reset(client: TestClient) -> None:
    group_id = " Team / Read "
    _register(client, group_id)
    assert client.get(_PATH, headers=_ADMIN).json() == {"mappings": [], "source": "built_in_default"}

    _set(client, {"external_value": "external helpdesk group", "group_id": group_id})
    reset = client.patch(_PATH, json=_RESET, headers=_ADMIN)
    assert reset.status_code == 200
    assert reset.headers["Cache-Control"] == "no-store"
    assert reset.json() == {"mappings": [], "source": "built_in_default"}
    assert client.get(_PATH, headers=_ADMIN).json() == reset.json()


def test_top_level_patch_contract_is_discriminated_in_admin_openapi(
    client: TestClient,
) -> None:
    schema = client.get("/api/admin/openapi.json", headers=_ADMIN).json()
    path = schema["paths"]["/system-settings/provider-group-mappings"]
    request = path["patch"]["requestBody"]["content"]["application/json"]["schema"]
    assert request["discriminator"]["propertyName"] == "operation"
    assert set(request["discriminator"]["mapping"]) == {"set", "reset"}
    schemas = schema["components"]["schemas"]
    mapping = schemas["ProviderGroupMapping"]
    assert set(mapping["required"]) == set(mapping["properties"]) == {"external_value", "group_id"}
    assert mapping["additionalProperties"] is False
    target = mapping["properties"]["group_id"]
    assert schemas[target["$ref"].rsplit("/", 1)[-1]]["type"] == "string"


def test_set_preserves_fan_out_literal_fields_and_order(client: TestClient) -> None:
    _register(client, _RULE["group_id"])
    _register(client, " Team ")
    rules = [
        {**_RULE, "group_id": " Team "},
        _RULE,
        {**_RULE, "external_value": "STAFF"},
    ]

    assert _set(client, *rules) == {"mappings": rules, "source": "admin_override"}
    assert client.get(_PATH, headers=_ADMIN).json() == {
        "mappings": rules,
        "source": "admin_override",
    }


def test_unknown_targets_are_reported_by_index_without_replacing_override(
    client: TestClient,
) -> None:
    _register(client, _RULE["group_id"])
    saved = _set(client, _RULE)
    response = client.patch(
        _PATH,
        json={
            "operation": "set",
            "mappings": [
                _RULE,
                {**_RULE, "group_id": "private-unregistered-id"},
                {"external_value": "another provider value", "group_id": "private-unregistered-id"},
            ],
        },
        headers=_ADMIN,
    )

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "detail": [
            {
                "loc": ["body", "mappings", index, "group_id"],
                "type": "unregistered_group",
                "msg": "Mapping target group is not registered",
            }
            for index in (1, 2)
        ],
    }
    assert "private-unregistered-id" not in response.text
    assert client.get(_PATH, headers=_ADMIN).json() == saved


def test_invalid_patches_are_sanitized_and_preserve_override(
    validation_client: TestClient, subtests: pytest.Subtests,
) -> None:
    _register(validation_client, _RULE["group_id"])
    saved = _set(validation_client, _RULE)
    without_group = {key: value for key, value in _RULE.items() if key != "group_id"}
    cases = [
        ("truncated", b"{"),
        ("invalid-utf8", b'{"operation":"set","mappings":"\xff"}'),
        ("null", b"null"),
        ("reset-with-mappings", b'{"operation":"reset","mappings":[]}'),
        ("missing-mappings", b'{"operation":"set"}'),
        ("object-mappings", b'{"operation":"set","mappings":{}}'),
        ("null-mappings", b'{"operation":"set","mappings":null}'),
        ("duplicate-rule", json.dumps({"operation": "set", "mappings": [_RULE, _RULE]})),
        ("blank-group", json.dumps({"operation": "set", "mappings": [{**_RULE, "group_id": " \t "}]})),
        ("numeric-group", json.dumps({"operation": "set", "mappings": [{**_RULE, "group_id": 1}]})),
        ("missing-group", json.dumps({"operation": "set", "mappings": [without_group]})),
        ("claim", json.dumps({"operation": "set", "mappings": [{**_RULE, "claim": "groups"}]})),
        ("issuer", json.dumps({"operation": "set", "mappings": [{**_RULE, "issuer": "https://issuer.example/"}]})),
        ("blank-external", json.dumps({"operation": "set", "mappings": [{**_RULE, "external_value": " \t "}]})),
        ("numeric-external", json.dumps({"operation": "set", "mappings": [{**_RULE, "external_value": 1}]})),
        ("invalid-unicode", json.dumps({"operation": "set", "mappings": [{**_RULE, "external_value": "\ud800"}]})),
        ("private-field", json.dumps({"operation": "set", "mappings": [{**_RULE, "private-input": "private-input"}]})),
        ("missing-external", json.dumps({"operation": "set", "mappings": [{"group_id": "g"}]})),
    ]
    for case, body in cases:
        with subtests.test(case=case):
            response = validation_client.patch(
                _PATH, content=body, headers={**_ADMIN, "Content-Type": "application/json"}
            )

            assert response.status_code == 422
            assert response.headers["Cache-Control"] == "no-store"
            assert "private-input" not in response.text
            assert all("input" not in issue for issue in response.json()["detail"])
            assert validation_client.get(_PATH, headers=_ADMIN).json() == saved


def test_mounted_mapping_patch_redacts_private_fields(client: TestClient) -> None:
    response = client.patch(_PATH, json={"operation": "reset", "private-field": "private-value"}, headers=_ADMIN)
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert "private-value" not in response.text
    assert all("input" not in issue for issue in response.json()["detail"])


def test_deletion_rejects_live_mapping_targets(client: TestClient) -> None:
    _register(client, "mapping-target")
    saved = _set(client, {**_RULE, "group_id": "mapping-target"})

    response = client.request("DELETE", _GROUPS, json={"group_id": "mapping-target"}, headers=_ADMIN)

    assert response.status_code == 409
    assert "live provider group overrides" in response.json()["detail"]
    assert client.get(_PATH, headers=_ADMIN).json() == saved


def test_group_deletion_fails_closed_when_transaction_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(_settings(), runtime, [])
    open_session = runtime.database.session

    def fail_serialized_write(*, mode: TransactionMode) -> AbstractAsyncContextManager[DatabaseSession]:
        if mode is TransactionMode.SERIALIZED_WRITE:
            raise PersistenceBusyError("Private storage information")
        return open_session(mode=mode)

    with TestClient(create_app_with_dependency_factories(factories)) as client:
        _register(client, "mapping-target")
        monkeypatch.setattr(runtime.database, "session", fail_serialized_write)

        response = client.request("DELETE", _GROUPS, json={"group_id": "mapping-target"}, headers=_ADMIN)
        assert response.status_code == 503
        assert response.json() == {"detail": "Could not check the provider group overrides."}
        assert client.get(_GROUPS, headers=_ADMIN).json()["groups"][0]["group_id"] == "mapping-target"


def test_reset_releases_mapping_target_for_deletion(client: TestClient) -> None:
    _register(client, "mapping-target")
    _set(client, {**_RULE, "group_id": "mapping-target"})
    assert client.patch(_PATH, json=_RESET, headers=_ADMIN).status_code == 200

    response = client.request("DELETE", _GROUPS, json={"group_id": "mapping-target"}, headers=_ADMIN)
    assert response.status_code == 204


def test_provider_claim_mapping_does_not_grant_admin_access(
    client: TestClient, subtests: pytest.Subtests
) -> None:
    user = _headers("provider-staff")
    methods = ("GET", "PATCH")
    for method in methods:
        with subtests.test(method=method, phase="before mapping"):
            assert client.request(method, _PATH, json=_RESET, headers=user).status_code == 403

    _register(client, _RULE["group_id"])
    saved = _set(client, {**_RULE, "external_value": "provider-staff"})

    for method in methods:
        with subtests.test(method=method, phase="after mapping"):
            assert client.request(method, _PATH, json=_RESET, headers=user).status_code == 403
            assert client.get(_PATH, headers=_ADMIN).json() == saved


@pytest.mark.parametrize("mode", ["jwt", "disabled"])
def test_non_authenticated_or_disabled_mode_cannot_use_resource(
    subtests: pytest.Subtests,
    mode: str,
) -> None:
    headers = _ADMIN if mode == "disabled" else {}
    with _client(mode) as client:
        for method in ("GET", "PATCH"):
            with subtests.test(method=method, mode=mode):
                response = client.request(method, _PATH, json=_RESET, headers=headers)
                assert response.status_code == 401


def test_database_read_failure_does_not_return_built_in_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(_settings(), runtime, [])

    def fail_read() -> AbstractAsyncContextManager[ReadSession]:
        raise PersistenceBusyError("Private storage information")

    with TestClient(create_app_with_dependency_factories(factories)) as client:
        monkeypatch.setattr(runtime.database, "read_session", fail_read)
        response = client.get(_PATH, headers=_ADMIN)

    assert response.status_code == 503
    assert response.json() == _UNAVAILABLE
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("body", [{"operation": "set", "mappings": []}, _RESET])
def test_write_failure_before_commit_preserves_saved_override(
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, object],
) -> None:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(_settings(), runtime, [])
    open_session = runtime.database.session

    @asynccontextmanager
    async def fail_before_commit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
            if mode is TransactionMode.SERIALIZED_WRITE:
                raise PersistenceOperationError("Private storage information")

    with TestClient(create_app_with_dependency_factories(factories)) as client:
        _register(client, _RULE["group_id"])
        saved = _set(client, _RULE)
        monkeypatch.setattr(runtime.database, "session", fail_before_commit)
        response = client.patch(_PATH, json=body, headers=_ADMIN)

        assert response.status_code == 503
        assert response.json() == _UNAVAILABLE
        assert response.headers["Cache-Control"] == "no-store"
        assert client.get(_PATH, headers=_ADMIN).json() == saved


class UnavailableReadiness:
    async def ensure_ready(self) -> None:
        raise OSError("Private readiness information")


def test_request_time_readiness_failure_is_sanitized() -> None:
    runtime = AppPersistenceRuntime(
        create_inmemory_runtime().database, UnavailableReadiness()
    )
    factories = ConnectorApiDependencyFactories.from_settings(_settings(), runtime, [])
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        response = client.patch(_PATH, json=_RESET, headers=_ADMIN)

    assert response.status_code == 503
    assert response.json() == _UNAVAILABLE
    assert response.headers["Cache-Control"] == "no-store"
