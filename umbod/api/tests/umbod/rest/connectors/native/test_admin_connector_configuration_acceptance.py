import json
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient
from pydantic import ConfigDict, Field, SecretStr
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.proxies import Model

from tests.support.admin_applications import admin_application, admin_runtime
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.support.configuration import in_memory_app_settings
from umbod.core.connectors.native.registry import ConnectorRegistration
from umbod.rest.connectors.configuration import router as configuration_router
from umbod.rest.connectors.configuration_contract import native_schema
from umbod.rest.main import create_app


@pytest.fixture(autouse=True)
def server_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "persistent-route-acceptance-test-root")


class SlackAdminConfiguration(Model):
    model_config = ConfigDict(extra="forbid")

    workspace_name: str
    bot_token: SecretStr
    default_channel_id: str


@pytest.fixture
def registrations(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[ConnectorRegistration]:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "slack"}]}))
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    return [
        {
            "id": "slack",
            "display_name": "Slack",
            "capability_description": "Access connector capabilities.",
            "description": "Connects to Slack workspaces and channels",
            "extension": {"source": "built-in"},
            "configuration_schema": SlackAdminConfiguration,
            "configuration_check": check_slack_configuration,
        },
        {
            "id": "github",
            "display_name": "GitHub",
            "capability_description": "Access connector capabilities.",
            "description": "Connects to GitHub repositories and issues",
            "extension": {"source": "built-in"},
            "configuration_schema": SlackAdminConfiguration,
        },
    ]


@pytest.fixture
def client(registrations: list[ConnectorRegistration]) -> TestClient:
    return TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=registrations))


@pytest.fixture(scope="module")
def configuration_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(configuration_router, reuse_routes=reuse_admin_routes)


@pytest.fixture
def validation_client(
    configuration_routes: FastApiTestApplicationFactory, registrations: list[ConnectorRegistration],
) -> Iterator[TestClient]:
    app = admin_application(
        configuration_routes.create(), in_memory_app_settings(), runtime=partial(admin_runtime, registrations=registrations),
    )
    with TestClient(app) as transport:
        yield transport


@pytest.mark.parametrize("kind", ["catalog", "unknown"])
@pytest.mark.parametrize(("method", "suffix"), [("GET", ""), ("PUT", ""), ("POST", "/validations")])
def test_invalid_configuration_kind_cannot_access_or_change_native_settings(
    client: TestClient, kind: str, method: str, suffix: str,
) -> None:
    canonical = "/api/admin/connectors/native/slack/configuration"
    before = client.get(canonical)
    assert before.status_code == 200
    assert before.headers["Cache-Control"] == "no-store"
    configuration = {"workspace_name": "Acme", "bot_token": "xoxb-valid", "default_channel_id": "C123"}
    response = client.request(
        method, f"/api/admin/connectors/{kind}/slack/configuration{suffix}",
        json={"configuration": configuration} if method != "GET" else None,
    )

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "invalid_configuration_request"}}
    assert client.get(canonical).json() == before.json()


@pytest.mark.parametrize("headers", [{}, {"Content-Type": "text/vendor+json"}, {"Content-Type": "text/plain"}])
@pytest.mark.parametrize(("method", "suffix"), [("PUT", ""), ("POST", "/validations")])
def test_configuration_requires_json_media_type(
    validation_client: TestClient, headers: dict[str, str], method: str, suffix: str,
) -> None:
    url = "/api/admin/connectors/native/slack/configuration"
    response = validation_client.request(
        method, url + suffix, headers=headers,
        content='{"configuration":{"workspace_name":"Acme","bot_token":"xoxb-valid","default_channel_id":"C123"}}',
    )
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_configuration_request"}}
    assert validation_client.get(url).json()["configured"] is False


@pytest.mark.parametrize(("method", "suffix"), [("PUT", ""), ("POST", "/validations")])
def test_downstream_metadata_is_not_accepted_for_native_settings(
    validation_client: TestClient, method: str, suffix: str,
) -> None:
    url = "/api/admin/connectors/native/slack/configuration"
    response = validation_client.request(method, url + suffix, json={
        "configuration": {"workspace_name": "Acme", "bot_token": "xoxb-valid", "default_channel_id": "C123"},
        "metadata": {"display_name": "Renamed"},
    })
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_configuration_request"}}
    assert validation_client.get(url).json()["configured"] is False


@pytest.mark.parametrize("secret", ["", "  ", "**********", None, {"clear": True}])
def test_ambiguous_secret_changes_do_not_replace_credentials(validation_client: TestClient, secret: object) -> None:
    url = "/api/admin/connectors/native/slack/configuration"
    values = {"workspace_name": "Acme", "default_channel_id": "C123"}
    saved = validation_client.put(url, json={"configuration": {**values, "bot_token": "xoxb-valid"}}).raise_for_status()
    candidate = {"configuration": {**values, "bot_token": secret}}
    for method, suffix in (("PUT", ""), ("POST", "/validations")):
        rejected = validation_client.request(method, url + suffix, json=candidate)
        assert rejected.status_code == 422
        assert rejected.json() == {"detail": {"code": "invalid_configuration_request"}}
    assert validation_client.get(url).json() == saved.json()
    assert validation_client.post(url + "/validations", json={"configuration": values}).json()["valid"]


class DefaultValues(Model):
    enabled: bool = False
    retries: int = 3
    label: str = "Example"
    token: SecretStr = SecretStr("private-default")


def test_native_schema_projects_public_defaults_only() -> None:
    schema = native_schema(DefaultValues)
    assert schema.required == []
    assert schema.properties["enabled"]["default"] is False
    assert schema.properties["retries"]["default"] == 3
    assert schema.properties["label"]["default"] == "Example"
    assert "default" not in schema.properties["token"]
    assert "private-default" not in schema.model_dump_json()


class PrimitiveConfiguration(Model):
    prefix: str = Field(pattern=r"^[a-z]{2,6}$")
    enabled: bool
    retries: int = Field(ge=1, le=5)
    ratio: float = Field(gt=0, lt=1)
    token: SecretStr


def test_native_text_forms_and_typed_requests_round_trip_primitives(
    registrations: list[ConnectorRegistration],
) -> None:
    registrations[0]["configuration_schema"] = PrimitiveConfiguration
    registrations[0].pop("configuration_check")
    app = create_app(settings=in_memory_app_settings(), connector_registrations=registrations)
    url = "/api/admin/connectors/native/slack/configuration"
    with TestClient(app) as client:
        fields = client.get(url).raise_for_status().json()["schema"]["properties"]
        assert fields["prefix"]["pattern"] == "^[a-z]{2,6}$"
        assert fields["enabled"]["type"] == "boolean"
        assert fields["retries"]["maximum"] == 5
        assert fields["ratio"]["exclusiveMinimum"] == 0
        values = {"enabled": False, "retries": 2, "ratio": 0.3, "prefix": "demo"}
        saved = client.put(url, json={"configuration": {**values, "token": "private-token"}}).raise_for_status()
        assert saved.json()["values"] == values
        assert saved.json()["configured_secrets"] == ["token"]
        assert "private-token" not in saved.text
        for change in ({"enabled": 1}, {"retries": 6}, {"ratio": "NaN"}, {"prefix": "UPPER"}, {"token": 10}):
            assert client.put(url, json={"configuration": {**values, **change}}).status_code == 422
        assert client.get(url).json() == saved.json()
        form = {"enabled": "true", "retries": "3", "ratio": "0.5", "prefix": "team", "token": "new-token"}
        assert client.post(f"{url}/validations", json={"configuration": form}).raise_for_status().json()["valid"]
        updated = client.put(url, json={"configuration": form}).raise_for_status().json()
        assert updated["values"] == {"enabled": True, "retries": 3, "ratio": 0.5, "prefix": "team"}
        assert updated["configured_secrets"] == ["token"]


class ConstrainedConfiguration(Model):
    workspace: str = Field(min_length=2, max_length=10)
    mode: Literal["test", "live"]
    password: SecretStr


def test_native_schema_and_strict_replacement_use_the_same_constraints(
    registrations: list[ConnectorRegistration],
) -> None:
    registrations[0]["configuration_schema"] = ConstrainedConfiguration
    registrations[0].pop("configuration_check")
    app = create_app(settings=in_memory_app_settings(), connector_registrations=registrations)
    url = "/api/admin/connectors/native/slack/configuration"
    with TestClient(app) as client:
        fields = client.get(url).raise_for_status().json()["schema"]["properties"]
        assert fields["mode"]["enum"] == ["test", "live"]
        assert fields["workspace"]["minLength"] == 2
        assert fields["workspace"]["maxLength"] == 10
        values = {"workspace": "team", "mode": "live", "password": "private-value"}
        for change in ({"mode": "other"}, {"workspace": "x"}, {"unknown": "ignored-by-default"}):
            rejected = client.put(url, json={"configuration": {**values, **change}})
            assert rejected.status_code == 422
            assert "private-value" not in rejected.text
        saved = client.put(url, json={"configuration": values}).raise_for_status()
        assert saved.json()["values"] == {"workspace": "team", "mode": "live"}
        assert saved.json()["configured_secrets"] == ["password"]


def test_native_stale_form_cannot_restore_an_old_credential(validation_client: TestClient) -> None:
    url = "/api/admin/connectors/native/slack/configuration"
    original = validation_client.get(url).json()
    values = {"workspace_name": "Acme", "default_channel_id": "C123", "bot_token": "xoxb-valid"}
    body = {"configuration": values, "expected_revision": original["revision"]}
    saved = validation_client.put(url, json=body).raise_for_status().json()
    assert saved["revision"] != original["revision"]
    values["bot_token"] = "stale-token"
    assert validation_client.put(url, json=body).status_code == 409
    assert validation_client.post(url + "/validations", json=body).status_code == 409
    assert validation_client.get(url).json() == saved


def test_admin_gets_schema_driven_configuration_form_definition(client: TestClient) -> None:
    response = client.get("/api/admin/connectors/native/slack/configuration")

    assert response.status_code == 200
    assert_slack_form(response.json())


@pytest.mark.usefixtures("installed_test_connector_plugins")
def test_default_built_in_slack_connector_can_be_configured(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "slack"}]}))
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    default_client = TestClient(create_app(settings=in_memory_app_settings()))

    response = default_client.get("/api/admin/connectors/native/slack/configuration")

    assert response.status_code == 200
    assert_slack_form(response.json())


@pytest.mark.usefixtures("installed_test_connector_plugins")
def test_default_built_in_test_connector_is_available_for_flow_testing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "test"}]}))
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    default_client = TestClient(create_app(settings=in_memory_app_settings()))

    response = default_client.get("/api/admin/connectors/native/test/configuration")

    assert response.status_code == 200
    form = response.json()
    assert form["resource"] == {"kind": "native", "id": "test"}
    assert form["display_name"] == "Test Connector"
    assert form["schema"]["required"] == ["instance_name", "api_key", "default_response"]
    assert form["schema"]["properties"]["api_key"]["writeOnly"]
    assert form["values"] == {}


def test_admin_creates_current_global_configuration_without_reading_back_secret(
    client: TestClient,
) -> None:
    response = client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-secret",
                "default_channel_id": "C123",
            }
        },
    )

    assert response.status_code == 200
    assert response.json()["configured_secrets"] == ["bot_token"]
    assert response.json()["values"] == {"workspace_name": "Acme", "default_channel_id": "C123"}
    assert response.json() == client.get("/api/admin/connectors/native/slack/configuration").json()
    assert response.headers["Cache-Control"] == "no-store"
    assert "xoxb-secret" not in response.text


def test_admin_updates_current_global_configuration_and_replaces_secret(client: TestClient) -> None:
    client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-secret",
                "default_channel_id": "C123",
            }
        },
    )

    response = client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": "Acme Europe",
                "bot_token": "xoxb-replacement",
                "default_channel_id": "C456",
            }
        },
    )

    assert response.status_code == 200
    assert response.json()["configured_secrets"] == ["bot_token"]
    assert response.json()["values"] == {
        "workspace_name": "Acme Europe",
        "default_channel_id": "C456",
    }
    assert "xoxb-replacement" not in response.text


def test_admin_views_existing_configuration_without_secret_value(client: TestClient) -> None:
    client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-secret",
                "default_channel_id": "C123",
            }
        },
    )

    response = client.get("/api/admin/connectors/native/slack/configuration")

    assert response.status_code == 200
    assert response.json()["configured_secrets"] == ["bot_token"]
    assert response.json()["values"] == {
        "workspace_name": "Acme",
        "default_channel_id": "C123",
    }
    assert "xoxb-secret" not in response.text


@pytest.mark.parametrize(("method", "suffix"), [("PUT", ""), ("POST", "/validations")])
def test_changed_public_fields_require_fresh_credentials_before_check(
    registrations: list[ConnectorRegistration], method: str, suffix: str,
) -> None:
    calls: list[str] = []

    def check(configuration: SlackAdminConfiguration) -> bool:
        calls.append(configuration.workspace_name)
        return True

    registrations[0]["configuration_check"] = check
    url = "/api/admin/connectors/native/slack/configuration"
    values = {"workspace_name": "Acme", "default_channel_id": "C123"}
    with TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=registrations)) as client:
        saved = client.put(url, json={"configuration": {**values, "bot_token": "private"}}).raise_for_status()
        response = client.request(method, url + suffix, json={"configuration": {**values, "workspace_name": "Other"}})
        assert response.status_code == 422
        assert response.json() == {"detail": {"code": "fresh_credentials_required"}}
        assert calls == ["Acme"]
        assert client.get(url).json() == saved.json()


@pytest.mark.parametrize(("replacement", "status", "code"), [
    ("rejected", 422, "configuration_invalid"), ("timeout", 503, "configuration_unavailable"),
])
def test_save_rechecks_after_diagnostic_and_preserves_prior_settings_on_failure(
    registrations: list[ConnectorRegistration], replacement: str, status: int, code: str,
) -> None:
    calls: list[str] = []

    def check(configuration: SlackAdminConfiguration) -> ConnectorConfigurationCheckResult:
        token = configuration.bot_token.get_secret_value()
        calls.append(token)
        if len(calls) <= 2:
            return ConnectorConfigurationCheckResult(valid=True)
        if token == "timeout":
            raise TimeoutError("sensitive exception")
        return ConnectorConfigurationCheckResult(valid=False, message=token, field_messages={"sensitive field": token})

    registrations[0]["configuration_check"] = check
    url = "/api/admin/connectors/native/slack/configuration"
    values = {"workspace_name": "Acme", "default_channel_id": "C123"}
    with TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=registrations)) as client:
        saved = client.put(url, json={"configuration": {**values, "bot_token": "original"}}).raise_for_status()
        body = {"configuration": {**values, "bot_token": replacement}}
        assert client.post(url + "/validations", json=body).raise_for_status().json()["valid"]
        response = client.put(url, json=body)
        assert response.status_code == status
        assert response.json() == {"detail": {"code": code}}
        assert client.get(url).json() == saved.json()
        assert calls == ["original", replacement, replacement]


@pytest.mark.parametrize(
    ("payload", "field_name"),
    [
        ({"workspace_name": "Acme", "bot_token": "xoxb-secret"}, "default_channel_id"),
        (
            {
                "workspace_name": "Acme",
                "bot_token": "xoxb-secret",
                "default_channel_id": "C123",
                "admin_override": True,
            },
            "admin_override",
        ),
    ],
)
def test_admin_sees_schema_validation_errors_without_changing_current_configuration(
    validation_client: TestClient,
    payload: dict[str, Any],
    field_name: str,
) -> None:
    validation_client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-secret",
                "default_channel_id": "C123",
            }
        },
    )

    response = validation_client.put(
        "/api/admin/connectors/native/slack/configuration", json={"configuration": payload}
    )
    current_response = validation_client.get("/api/admin/connectors/native/slack/configuration")

    assert response.status_code == 422
    if field_name == "admin_override":
        assert response.json()["detail"]["code"] == "invalid_configuration_request"
    else:
        assert field_name in response.text
    assert current_response.json()["configured_secrets"] == ["bot_token"]
    assert current_response.json()["values"] == {
        "workspace_name": "Acme",
        "default_channel_id": "C123",
    }


def test_admin_cannot_save_configuration_with_invalid_field_data_types(validation_client: TestClient) -> None:
    response = validation_client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": 123,
                "bot_token": "xoxb-secret",
                "default_channel_id": "C123",
            }
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_configuration_request"


def test_admin_cannot_configure_connector_that_is_not_available(client: TestClient) -> None:
    response = client.get("/api/admin/connectors/native/github/configuration")

    assert response.status_code == 404
    assert response.json() == {"detail": "Connector is not available for configuration"}


def test_admin_checks_valid_configuration_without_saving_it(client: TestClient) -> None:
    response = client.post(
        "/api/admin/connectors/native/slack/configuration/validations",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-valid",
                "default_channel_id": "C123",
            }
        },
    )
    current_response = client.get("/api/admin/connectors/native/slack/configuration")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"valid": True, "message": None, "field_messages": {}}
    assert current_response.json()["configured"] is False


def test_admin_checks_invalid_configuration_without_saving_it(client: TestClient) -> None:
    response = client.post(
        "/api/admin/connectors/native/slack/configuration/validations",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "invalid-token",
                "default_channel_id": "C123",
            }
        },
    )
    current_response = client.get("/api/admin/connectors/native/slack/configuration")

    assert response.status_code == 200
    assert response.json() == {
        "valid": False,
        "message": "Check the settings and credentials.",
        "field_messages": {},
    }
    assert current_response.json()["configured"] is False


def test_admin_checks_configuration_with_existing_secret_when_secret_is_omitted(
    client: TestClient,
) -> None:
    client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-valid",
                "default_channel_id": "C123",
            }
        },
    )

    response = client.post(
        "/api/admin/connectors/native/slack/configuration/validations",
        json={"configuration": {"workspace_name": "Acme", "default_channel_id": "C123"}},
    )

    assert response.status_code == 200
    assert response.json() == {"valid": True, "message": None, "field_messages": {}}


def test_admin_sees_schema_validation_errors_when_checking_configuration(
    validation_client: TestClient,
) -> None:
    response = validation_client.post(
        "/api/admin/connectors/native/slack/configuration/validations",
        json={"configuration": {"workspace_name": "Acme", "bot_token": "xoxb-valid"}},
    )

    assert response.status_code == 422
    assert "default_channel_id" in response.text


def test_admin_cannot_check_configuration_for_connector_that_is_not_available(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/admin/connectors/native/github/configuration/validations",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-valid",
                "default_channel_id": "C123",
            }
        },
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Connector is not available for configuration"}


def check_slack_configuration(
    configuration: SlackAdminConfiguration,
) -> ConnectorConfigurationCheckResult:
    if configuration.bot_token.get_secret_value() in {"xoxb-valid", "xoxb-secret", "xoxb-replacement"}:
        return ConnectorConfigurationCheckResult(valid=True)
    return ConnectorConfigurationCheckResult(
        valid=False,
        message="Sensitive diagnostics",
        field_messages={configuration.bot_token.get_secret_value(): "Remote response"},
    )


def assert_slack_form(form: dict[str, Any]) -> None:
    assert form["resource"] == {"kind": "native", "id": "slack"}
    assert form["display_name"] == "Slack"
    assert form["schema"] == {
        "type": "object", "additionalProperties": False,
        "required": ["workspace_name", "bot_token", "default_channel_id"],
        "properties": {
            "workspace_name": {"type": "string", "title": "Workspace Name", "writeOnly": False},
            "bot_token": {"type": "string", "title": "Bot Token", "writeOnly": True, "minLength": 1},
            "default_channel_id": {"type": "string", "title": "Default Channel Id", "writeOnly": False},
        },
    }
    assert form["available_actions"] == ["validate", "save"]
    assert not form["configured"]
    assert form["configured_secrets"] == []
    assert form["values"] == {}
    assert len(form["revision"]) == 64


def test_current_global_configuration_is_in_memory_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "slack"}]}))
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    registrations = [
        {
            "id": "slack",
            "display_name": "Slack",
            "capability_description": "Access connector capabilities.",
            "description": "Connects to Slack workspaces and channels",
            "extension": {"source": "built-in"},
            "configuration_schema": SlackAdminConfiguration,
        }
    ]
    first_client = TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=registrations))
    first_client.put(
        "/api/admin/connectors/native/slack/configuration",
        json={
            "configuration": {
                "workspace_name": "Acme",
                "bot_token": "xoxb-secret",
                "default_channel_id": "C123",
            }
        },
    )

    restarted_client = TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=registrations))
    response = restarted_client.get("/api/admin/connectors/native/slack/configuration")

    assert response.status_code == 200
    assert response.json()["configured"] is False
