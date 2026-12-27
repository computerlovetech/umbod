import json
from asyncio import to_thread
from collections.abc import Iterator
from datetime import datetime, timedelta
from time import time
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.sdk_admin_applications import set_sdk_authoring
from tests.umbod.rest.connectors.sdk.admin_http import (
    VALID_CONFIGURATION, SdkAdmin, changes_from_form, sdk_admin as sdk_admin, seeded_sdk_admin, settings as settings,
)
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.connectors.sdk.contracts import PreparedSdkConnector
from umbod.core.connectors.sdk.setup import PrepareSetup, WaitingForUser, create_sdk_setup, utc_now
from umbod.sdk_runtime import AdminSdkRuntime, create_sdk_http_store
from umbod.rest.connectors.sdk import setup_dependencies
from umbod.rest.settings import APISettings


_ISSUER = "https://identity.example.com/"
_ORIGIN = "https://site.example.com"
_REVIEWS = "/api/admin/action-reviews"
_BATCHES = f"{_REVIEWS}/sdk-bindings"
_WORKSPACE = {"Origin": _ORIGIN, "X-Umbod-Web-Request": "1"}


def _headers(key: rsa.RSAPrivateKey, **claims: object) -> dict[str, str]:
    token = jwt.encode({
        "iss": _ISSUER, "aud": "umbod-api", "sub": "reviewer", "groups": ["umbod-admins"],
        "exp": int(time()) + 600, **claims,
    }, key, algorithm="RS256", headers={"kid": "signing-key"})
    return {**_WORKSPACE, "Authorization": f"Bearer {token}"}


@pytest.fixture
def production(
    settings: APISettings, signing_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch,
) -> APISettings:
    public_key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))

    def keys(_client: jwt.PyJWKClient) -> dict[str, object]:
        return {"keys": [{**public_key, "kid": "signing-key"}]}

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", keys)
    return APISettings(
        runtime={"profile": "production", "auth": "auth0"},
        rest=settings.rest, endpoints=settings.endpoints, connector_security=settings.connector_security,
        admin_authentication={
            "mode": "jwt", "environment": "production", "jwt_header_name": "Authorization", "jwks_url": f"{_ISSUER}jwks",
        },
        oidc={"issuer_url": _ISSUER, "audience": "umbod-api"},
    )


@pytest.fixture
def hosted(production: APISettings) -> Iterator[SdkAdmin]:
    with seeded_sdk_admin(production) as admin:
        yield admin


def _setup(admin: SdkAdmin, headers: dict[str, str], production: APISettings) -> str:
    client = admin.client
    set_sdk_authoring(client, True, headers)
    database = admin.runtime.database
    ciphers = ConnectorCiphers.from_settings(production.connector_security)
    setup = create_sdk_setup(database, create_sdk_http_store(database, ciphers), clock=utc_now)
    assert client.portal is not None
    proposal = client.portal.call(setup.prepare, PrepareSetup(
        admin.connector_id, admin.private_revision.revision_id, (), uuid4(), VALID_CONFIGURATION,
    ))
    assert isinstance(proposal, WaitingForUser)
    return f"/api/admin/connector-proposals/{proposal.setup_id}"


def _review(admin: SdkAdmin, headers: dict[str, str]) -> tuple[str, dict[str, object]]:
    form = admin.client.get(admin.url, headers=headers).raise_for_status()
    edit = {"connector_id": str(admin.connector_id), "changes": changes_from_form(form)}
    pending = admin.client.post(_BATCHES, headers=headers, json={"operation": "save_sdk_bindings", **edit}).raise_for_status().json()
    assert pending["target"]["settings"] == "replace"
    assert pending["target"]["removed"] == pending["target"]["updated"] == []
    assert admin.client.get(admin.url, headers=headers).json() == form.json()
    return f"{_REVIEWS}/{pending['interaction_id']}/sdk-bindings", {"decision": "approve", **edit}


def test_hosted_decision_belongs_to_the_verified_human(hosted: SdkAdmin, signing_key: rsa.RSAPrivateKey) -> None:
    client = hosted.client
    headers = _headers(signing_key)
    path, command = _review(hosted, headers)
    for denied in (
        _headers(signing_key, sub="someone-else"), _headers(signing_key, idtyp="app"), _headers(signing_key, groups=[]),
        headers | {"Origin": "https://foreign.example"},
    ):
        assert client.get(path, headers=denied).status_code == 404
        assert client.post(path, headers=denied, json=command).status_code == 404
    assert client.get(path, headers=headers).json()["status"] == "pending"
    result = client.post(path, headers=headers, json=command).raise_for_status().json()
    assert result["status"] == "completed"
    assert client.get(hosted.url, headers=headers).json()["values"] == VALID_CONFIGURATION
    assert client.post(path, headers=headers, json=command).json() == result


def test_hosted_setup_edits_published_settings_without_republication(
    hosted: SdkAdmin, signing_key: rsa.RSAPrivateKey, production: APISettings,
) -> None:
    client = hosted.client
    headers = _headers(signing_key)
    path, command = _review(hosted, headers)
    assert client.post(path, headers=headers, json=command).raise_for_status().json()["status"] == "completed"
    client.post(f"{hosted.connector_url}/publish", headers=headers).raise_for_status()
    proposal = _setup(hosted, headers, production)
    pending = client.get(proposal, headers=headers).raise_for_status().json()
    assert pending["published"] is True and pending["configuration"] == VALID_CONFIGURATION
    values = {**VALID_CONFIGURATION, "workspace": "reviewed"}
    result = client.post(f"{proposal}/approve", headers=headers, json={"configuration": values, "http_targets": {}})
    assert result.raise_for_status().json() == {"status": "ready", "connector_id": str(hosted.connector_id), "published": True}
    saved = client.get(hosted.url, headers=headers).raise_for_status().json()
    assert saved["published"] is True and saved["values"] == values


def test_semantic_caller_cannot_prepare_private_review(sdk_admin: SdkAdmin) -> None:
    claims = {"iss": _ISSUER, "sub": "reviewer", "groups": ["umbod-admins"]}
    token = json.dumps({"signature": "trusted", "claims": claims})
    headers = {**_WORKSPACE, "Authorization": f"Bearer {token}"}
    form = sdk_admin.client.get(sdk_admin.url, headers=headers).raise_for_status()
    denied = sdk_admin.client.post(_BATCHES, headers=headers, json={
        "operation": "save_sdk_bindings", "connector_id": str(sdk_admin.connector_id), "changes": changes_from_form(form),
    })
    assert denied.status_code == 404 and denied.json() == {"detail": {"code": "not_found"}}


@pytest.mark.parametrize("flow", ["workspace", "setup"])
@pytest.mark.parametrize("loss", ["expiration", "membership"])
def test_authority_lost_during_offline_validation_prevents_commit(
    hosted: SdkAdmin, signing_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch,
    production: APISettings, flow: str, loss: str,
) -> None:
    client = hosted.client
    headers = _headers(signing_key)
    if flow == "workspace":
        path, command = _review(hosted, headers)
    else:
        path = _setup(hosted, headers, production) + "/approve"
        command = {"configuration": VALID_CONFIGURATION, "http_targets": {}}
    before = client.get(hosted.url, headers=headers).raise_for_status().json()
    checked: list[dict[str, JsonValue]] = []

    def expired() -> datetime:
        return utc_now() + timedelta(hours=1)

    async def validate(
        _runtime: AdminSdkRuntime, _connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        checked.append(configuration)
        if loss == "expiration":
            monkeypatch.setattr(setup_dependencies, "utc_now", expired)
        else:
            monkeypatch.setattr(production.admin_authentication, "required_membership", "new-administrators")
        return ConnectorConfigurationCheckResult(valid=True)

    monkeypatch.setattr(AdminSdkRuntime, "check_configuration", validate)
    denied = client.post(path, headers=headers, json=command)
    assert checked == [VALID_CONFIGURATION]
    assert denied.status_code == 404
    assert "workspace" not in denied.text
    current = _headers(signing_key, groups=["umbod-admins", "new-administrators"])
    assert client.get(hosted.url, headers=current).raise_for_status().json() == before


def test_hosted_machine_cannot_view_or_approve_setup_and_authoring_must_remain_enabled(
    hosted: SdkAdmin, signing_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch, production: APISettings,
) -> None:
    headers = _headers(signing_key)
    machine = _headers(signing_key, grant_type="client_credentials")
    client = hosted.client
    path = _setup(hosted, headers, production)
    command = {"configuration": VALID_CONFIGURATION, "http_targets": {}}
    assert client.get(path, headers=headers).raise_for_status().json()["published"] is False
    assert client.get(path, headers=machine).status_code == 404
    assert client.post(f"{path}/approve", headers=machine, json=command).status_code == 404

    async def disable_authoring(
        _runtime: AdminSdkRuntime, _connector: PreparedSdkConnector, _configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        await to_thread(set_sdk_authoring, client, False, headers)
        return ConnectorConfigurationCheckResult(valid=True)

    monkeypatch.setattr(AdminSdkRuntime, "check_configuration", disable_authoring)
    assert client.post(f"{path}/approve", headers=headers, json=command).status_code == 404
    assert client.get(path, headers=headers).status_code == 404
    assert not client.get(hosted.url, headers=headers).raise_for_status().json()["configured"]
