import json
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.configuration import in_memory_app_settings
from tests.umbod.rest.groups.deletion_review_http import REVIEWS, GroupDeletionHttp
from umbod.config.defaults import PUBLIC_SITE_ORIGIN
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
_DEFAULT = {
    "source": "built_in_default",
    "mappings": [],
    "revision": "26b32c57f25fc6fa8254313a10b28e788c23e9377f03ea62c0252c608faefa74",
}
_EMPTY = {"operation": "set", "mappings": [], "expected_revision": _DEFAULT["revision"]}
_RESET = {"operation": "reset_provider_group_mappings", "expected_revision": _DEFAULT["revision"]}
_WEB = {"Origin": PUBLIC_SITE_ORIGIN, "X-Umbod-Web-Request": "1"}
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


@pytest.fixture
def workspace_settings() -> APISettings:
    settings = _settings("simulation")
    settings.admin_authentication.simulated_admin = True
    return settings


@pytest.fixture
def workspace(workspace_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(create_app(workspace_settings, [])) as transport:
        yield transport


def _set(client: TestClient, *mappings: dict[str, str]) -> dict[str, object]:
    response = client.patch(
        _PATH,
        json={
            "operation": "set", "mappings": mappings,
            "expected_revision": client.get(_PATH, headers=_ADMIN).json()["revision"],
        },
        headers=_ADMIN,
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
    assert response.json() == _DEFAULT


@pytest.mark.parametrize("override", [False, True])
def test_patch_reset_is_rejected_without_changing_source(client: TestClient, override: bool) -> None:
    current = _set(client) if override else _DEFAULT
    command = {"operation": "reset", "expected_revision": current["revision"]}
    response = client.patch(_PATH, json=command, headers=_ADMIN)

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert current["revision"] not in response.text
    assert client.get(_PATH, headers=_ADMIN).json() == current


def test_reset_preparation_returns_default_only_for_matching_revision(workspace: TestClient) -> None:
    _register(workspace, " Team / Read ")
    response = workspace.post(REVIEWS, json=_RESET, headers=_WEB)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == _DEFAULT

    saved = _set(workspace)
    stale = workspace.post(REVIEWS, json=_RESET, headers=_WEB)
    assert stale.status_code == 409
    assert stale.json() == {"detail": {"code": "provider_group_mappings_revision_conflict"}}
    assert workspace.get(_PATH, headers=_ADMIN).json() == saved


@pytest.mark.parametrize("invalid", [{"expected_revision": "A" * 64}, {"mappings": [_RULE]}])
def test_reset_preparation_rejects_invalid_revision_or_supplied_pairs(
    workspace: TestClient, invalid: dict[str, object],
) -> None:
    response = workspace.post(REVIEWS, json={**_RESET, **invalid}, headers=_WEB)
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_action_review_request"}}


def test_top_level_patch_contract_is_discriminated_in_admin_openapi(
    client: TestClient,
) -> None:
    schema = client.get("/api/admin/openapi.json", headers=_ADMIN).json()
    path = schema["paths"]["/system-settings/provider-group-mappings"]
    request = path["patch"]["requestBody"]["content"]["application/json"]["schema"]
    assert request["discriminator"]["propertyName"] == "operation"
    assert set(request["discriminator"]["mapping"]) == {"set", "edit"}
    reviews = schema["paths"]["/action-reviews"]["post"]
    commands = reviews["requestBody"]["content"]["application/json"]["schema"]["oneOf"]
    reset = next(item for item in commands if item["properties"]["operation"]["const"] == _RESET["operation"])
    assert set(reset["required"]) == set(_RESET)
    assert reset["additionalProperties"] is False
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

    saved = _set(client, *rules)
    assert saved["revision"] != _DEFAULT["revision"]
    assert saved["mappings"] == rules
    assert saved["source"] == "admin_override"
    assert client.get(_PATH, headers=_ADMIN).json() == saved


def test_unknown_targets_are_reported_by_index_without_replacing_override(
    client: TestClient,
) -> None:
    _register(client, _RULE["group_id"])
    saved = _set(client, _RULE)
    response = client.patch(
        _PATH,
        json={
            "operation": "set",
            "expected_revision": saved["revision"],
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
        ("missing-revision", b'{"operation":"set","mappings":[]}'),
        ("unknown-edit-key", json.dumps({"operation": "edit", "remove": [_RULE], "extra": 1})),
        ("missing-mappings", '{"operation":"set"}'),
        ("object-mappings", '{"operation":"set","mappings":{}}'),
        ("null-mappings", '{"operation":"set","mappings":null}'),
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
            if isinstance(body, str):
                body = json.dumps({**json.loads(body), "expected_revision": saved["revision"]})
            response = validation_client.patch(
                _PATH, content=body, headers={**_ADMIN, "Content-Type": "application/json"}
            )

            assert response.status_code == 422
            assert response.headers["Cache-Control"] == "no-store"
            assert "private-input" not in response.text
            assert all("input" not in issue for issue in response.json()["detail"])
            assert validation_client.get(_PATH, headers=_ADMIN).json() == saved


def test_structural_errors_give_safe_guidance_without_disclosing_pairs(
    validation_client: TestClient, subtests: pytest.Subtests,
) -> None:
    _register(validation_client, _RULE["group_id"])
    saved = _set(validation_client, _RULE)
    pair = {"external_value": "private-provider-value", "group_id": "private-group"}
    duplicate = "duplicate_provider_group_mapping", "Include each external_value and group_id pair only once."
    cases = [
        ({"operation": "edit"}, "empty_provider_group_mappings_edit", "Supply at least one pair in add or remove."),
        (
            {"operation": "edit", "add": [pair], "remove": [pair]},
            "overlapping_provider_group_mappings", "Do not include the same pair in both add and remove.",
        ),
        ({"operation": "edit", "add": [pair, pair]}, *duplicate),
        ({"operation": "edit", "remove": [pair, pair]}, *duplicate),
        ({"operation": "set", "mappings": [pair, pair]}, *duplicate),
    ]
    for command, code, message in cases:
        with subtests.test(command=command):
            body = {**command, "expected_revision": saved["revision"]}
            response = validation_client.patch(_PATH, json=body, headers=_ADMIN)
            assert response.status_code == 422
            assert response.headers["Cache-Control"] == "no-store"
            (issue,) = response.json()["detail"]
            assert set(issue) == {"loc", "type", "msg"}
            assert issue["type"] == code
            assert issue["msg"] == message
            assert "private-" not in response.text
            assert validation_client.get(_PATH, headers=_ADMIN).json() == saved


def test_mounted_mapping_patch_redacts_private_fields(client: TestClient) -> None:
    response = client.patch(_PATH, json={**_EMPTY, "private-field": "private-value"}, headers=_ADMIN)
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert "private-value" not in response.text
    assert "private-field" not in response.text
    assert all(issue["msg"] == "Invalid settings request" for issue in response.json()["detail"])
    assert all("input" not in issue for issue in response.json()["detail"])


def test_deletion_rejects_live_mapping_targets(workspace: TestClient) -> None:
    _register(workspace, "mapping-target")
    saved = _set(workspace, {**_RULE, "group_id": "mapping-target"})

    response = GroupDeletionHttp(workspace, "mapping-target").prepare()

    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "group_mapped"}}
    assert workspace.get(_PATH, headers=_ADMIN).json() == saved


def test_group_deletion_fails_closed_when_transaction_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, workspace_settings: APISettings,
) -> None:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(workspace_settings, runtime, [])
    open_session = runtime.database.session

    def fail_serialized_write(*, mode: TransactionMode) -> AbstractAsyncContextManager[DatabaseSession]:
        if mode is TransactionMode.SERIALIZED_WRITE:
            raise PersistenceBusyError("Private storage information")
        return open_session(mode=mode)

    with TestClient(create_app_with_dependency_factories(factories)) as client:
        _register(client, "mapping-target")
        monkeypatch.setattr(runtime.database, "session", fail_serialized_write)

        response = GroupDeletionHttp(client, "mapping-target").prepare()
        assert response.status_code == 503
        assert response.json() == {"detail": {"code": "group_deletion_check_unavailable"}}
        assert client.get(_GROUPS, headers=_ADMIN).json()["groups"][0]["group_id"] == "mapping-target"


def test_reset_releases_mapping_target_for_deletion(workspace: TestClient) -> None:
    _register(workspace, "mapping-target")
    saved = _set(workspace, {**_RULE, "group_id": "mapping-target"})
    reset = {**_RESET, "expected_revision": saved["revision"]}
    prepared = workspace.post(REVIEWS, json=reset, headers=_WEB).raise_for_status().json()
    assert prepared["target"] == saved
    assert "generation" not in prepared
    assert workspace.get(_PATH, headers=_ADMIN).json() == saved
    path = f"{REVIEWS}/{prepared['interaction_id']}"
    response = workspace.post(f"{path}/decision", headers=_WEB, json={"decision": "approve"})
    assert response.raise_for_status().json()["receipt"] == _DEFAULT
    assert response.headers["Cache-Control"] == "no-store"
    assert workspace.get(path, headers=_WEB).json() == response.json()
    assert workspace.get(_PATH, headers=_ADMIN).json() == _DEFAULT

    GroupDeletionHttp(workspace, "mapping-target").complete()


def test_provider_claim_mapping_does_not_grant_admin_access(
    client: TestClient, subtests: pytest.Subtests
) -> None:
    user = _headers("provider-staff")
    methods = ("GET", "PATCH")
    for method in methods:
        with subtests.test(method=method, phase="before mapping"):
            assert client.request(method, _PATH, json=_EMPTY, headers=user).status_code == 403

    _register(client, _RULE["group_id"])
    saved = _set(client, {**_RULE, "external_value": "provider-staff"})

    for method in methods:
        with subtests.test(method=method, phase="after mapping"):
            assert client.request(method, _PATH, json=_EMPTY, headers=user).status_code == 403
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
                response = client.request(method, _PATH, json=_EMPTY, headers=headers)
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


@pytest.mark.parametrize("reset", [False, True])
def test_write_failure_before_commit_preserves_saved_override(
    monkeypatch: pytest.MonkeyPatch, workspace_settings: APISettings, reset: bool,
) -> None:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(workspace_settings, runtime, [])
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
        if reset:
            response = client.post(REVIEWS, json={**_RESET, "expected_revision": saved["revision"]}, headers=_WEB)
        else:
            response = client.patch(_PATH, json={**_EMPTY, "expected_revision": saved["revision"]}, headers=_ADMIN)

        assert response.status_code == 503
        assert response.json() == _UNAVAILABLE
        assert response.headers["Cache-Control"] == "no-store"
        assert client.get(_PATH, headers=_ADMIN).json() == saved


@pytest.mark.parametrize("revision", [None, 42, "a" * 63, "a" * 65, "A" * 64, "g" * 64, "a" * 64 + "\n"])
def test_malformed_revision_is_not_a_conflict(client: TestClient, revision: object) -> None:
    response = client.patch(_PATH, json={**_EMPTY, "expected_revision": revision}, headers=_ADMIN)
    assert response.status_code == 422


@pytest.mark.parametrize("command", [
    {"operation": "set", "mappings": []},
    {"operation": "edit", "remove": [_RULE]},
])
def test_stale_command_conflicts_before_validation(client: TestClient, command: dict[str, object]) -> None:
    saved = _set(client)
    response = client.patch(_PATH, headers=_ADMIN, json={**command, "expected_revision": _DEFAULT["revision"]})
    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "provider_group_mappings_revision_conflict"}}
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get(_PATH, headers=_ADMIN).json() == saved


@pytest.mark.parametrize(("field", "pair", "expected"), [
    ("add", _RULE, ("already_mapped", [])),
    ("remove", {**_RULE, "external_value": "staff"}, ("not_mapped", [])),
    ("add", {**_RULE, "group_id": "unknown"}, ("unregistered_group", ["group_id"])),
])
def test_invalid_edit_identifies_input_index_without_mutation(
    client: TestClient, field: str, pair: dict[str, str], expected: tuple[str, list[str]]
) -> None:
    _register(client, _RULE["group_id"])
    saved = _set(client, _RULE)
    valid = {**_RULE, "external_value": "other"} if field == "add" else _RULE
    command = {"operation": "edit", "expected_revision": saved["revision"], field: [valid, pair]}
    response = client.patch(_PATH, headers=_ADMIN, json=command)
    assert response.status_code == 422
    reason, suffix = expected
    (issue,) = response.json()["detail"]
    assert issue["loc"] == ["body", field, 1, *suffix]
    assert issue["type"] == reason
    assert client.get(_PATH, headers=_ADMIN).json() == saved


def test_removing_last_pair_keeps_empty_override_and_releases_group(workspace: TestClient) -> None:
    _register(workspace, _RULE["group_id"])
    saved = _set(workspace, _RULE)
    command = {"operation": "edit", "expected_revision": saved["revision"], "remove": [_RULE]}
    response = workspace.patch(_PATH, headers=_ADMIN, json=command)
    assert response.status_code == 200
    assert response.json()["source"] == "admin_override"
    assert response.json()["mappings"] == []
    assert response.json()["revision"] != _DEFAULT["revision"]
    assert workspace.get(_PATH, headers=_ADMIN).json() == response.json()
    GroupDeletionHttp(workspace, _RULE["group_id"]).complete()


class UnavailableReadiness:
    async def ensure_ready(self) -> None:
        raise OSError("Private readiness information")


def test_request_time_readiness_failure_is_sanitized() -> None:
    runtime = AppPersistenceRuntime(
        create_inmemory_runtime().database, UnavailableReadiness()
    )
    factories = ConnectorApiDependencyFactories.from_settings(_settings(), runtime, [])
    with closing(TestClient(create_app_with_dependency_factories(factories))) as client:
        response = client.patch(_PATH, json=_EMPTY, headers=_ADMIN)

    assert response.status_code == 503
    assert response.json() == _UNAVAILABLE
    assert response.headers["Cache-Control"] == "no-store"
