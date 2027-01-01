from uuid import uuid4
import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr, ValidationError

from tests.support.personal_runtime_cases import (
    RuntimeCase as RuntimeCase,
    SavedGrantRuntime,
    install_authorization as install_authorization,
)
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import (
    ExpiringPersonalToken,
    PersonalOAuthGrant,
    PresentPersonalRefreshToken,
    UnknownPersonalTokenLifetime,
    authorize_personal_grant,
)
from umbod.core.connectors.downstream_mcp.personal.connections.models import (
    Authorized,
    CanonicalPrincipal,
    ReplacePersonalAuthorization,
    SetPersonalConnectionEnabled,
)
from umbod.core.connectors.downstream_mcp.personal.connections.health_models import (
    RejectPersonalAuthorization,
)
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import (
    PersonalAuthorizationRequired,
    PersonalRuntimeUnavailable,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationQuery,
    PersonalOAuthSettings,
    ReplacePersonalOAuthConfiguration,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh.models import (
    PersonalRefreshCommand,
    ReservePersonalRefresh,
)
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test as create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores import (
    SaveConnectorDefinition,
)
from umbod.core.connectors.downstream_mcp.stores.personal.runtime import authorizations as personal_runtime_authorizations
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.configuration_schema import (
    PERSONAL_OAUTH_CONFIGURATION_TABLE,
)
from umbod.core.connectors.downstream_mcp.stores.personal.oauth.refresh import (
    EncryptedPersonalRefreshStore,
)
from umbod.core.connectors.downstream_mcp.stores.schema import (
    CONNECTOR_DEFINITION_TABLE,
    PERSONAL_CONNECTION_TABLE,
    PersonalConnectionRecord,
    PersonalConnectionRecordKey,
)
from umbod.core.invocation.diagnostics import (
    PERSONAL_RUNTIME_FAILURE,
    InvocationFailureDiagnostic,
)
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
    CapabilityPermissionKey,
    CapabilityPermissionRecord,
)
from umbod.core.persistence import (
    DeleteQuery,
    NoFilter,
    TransactionMode,
    UpsertCommand,
)
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from .conftest import discovery_runtime_case

runtime_case = discovery_runtime_case


@pytest.mark.asyncio
async def test_unknown_lifetime_uses_stored_grant_until_rejected(runtime_case: RuntimeCase) -> None:
    grant = runtime_case.grant.model_copy(update={"lifetime": UnknownPersonalTokenLifetime()})
    await install_authorization(runtime_case, authorize_personal_grant(grant))
    target = await runtime_case.store.resolve(runtime_case.query.model_copy(
        update={"now": runtime_case.query.now + timedelta(days=30)},
    ))
    assert target.access_token == grant.access_token


@pytest.mark.asyncio
async def test_resolution_survives_store_recreation_without_resetting_expiry(
    runtime_case: RuntimeCase,
) -> None:
    first = await runtime_case.store.resolve(runtime_case.query)
    recreated = await create_downstream_mcp_stores(
        "runtime-secret", runtime_case.database
    )
    second = await SavedGrantRuntime(recreated).resolve(
        runtime_case.query.model_copy(
            update={"now": runtime_case.query.now + timedelta(minutes=30)}
        )
    )
    assert second == first
    assert second.access_token.get_secret_value() == "owner-token"
    assert second.expires_at == runtime_case.query.now + timedelta(hours=1)
    assert "owner-token" not in second.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", (True, False))
async def test_missing_policy_uses_legacy_defaults_but_requires_versioned_grant(
    runtime_case: RuntimeCase, versioned: bool
) -> None:
    async with runtime_case.database.session(
        mode=TransactionMode.SERIALIZED_WRITE
    ) as session:
        await session.delete(
            PERSONAL_OAUTH_CONFIGURATION_TABLE, DeleteQuery(NoFilter())
        )
    grant = runtime_case.grant.model_copy(
        update={
            "configuration_revision": "legacy",
            "client_mode": "dynamic_public",
            "requested_scopes": (),
            "granted_scopes": (),
        }
    )
    authorization = authorize_personal_grant(grant)
    if not versioned:
        payload = json.loads(authorization.authorization.get_secret_value())
        del payload["version"]
        authorization = Authorized(authorization=SecretStr(json.dumps(payload)))
    await install_authorization(runtime_case, authorization)
    if not versioned:
        with pytest.raises(PersonalRuntimeUnavailable):
            await runtime_case.store.resolve(runtime_case.query)
        return
    target = await runtime_case.store.resolve(runtime_case.query)
    assert target.configuration_revision == "legacy"
    assert target.access_token == grant.access_token
    assert target.expires_at == runtime_case.query.now + timedelta(hours=1)


@pytest.mark.asyncio
async def test_owners_have_independent_authorizations(
    runtime_case: RuntimeCase,
) -> None:
    key = runtime_case.query.key.model_copy(
        update={"principal": CanonicalPrincipal(namespace="trusted", subject="other")}
    )
    query = runtime_case.query.model_copy(update={"key": key})
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.store.resolve(query)
    connection = await runtime_case.bundle.personal_connections.set_enabled(
        SetPersonalConnectionEnabled(key=key, enabled=True)
    )
    grant = runtime_case.grant.model_copy(
        update={"key": key, "access_token": SecretStr("other-token")}
    )
    await runtime_case.bundle.personal_connections.replace_authorization(
        ReplacePersonalAuthorization(
            key=key,
            expected_revision=connection.revision,
            authorization=authorize_personal_grant(grant),
        )
    )
    assert (
        await runtime_case.store.resolve(query)
    ).access_token.get_secret_value() == "other-token"
    assert (
        await runtime_case.store.resolve(runtime_case.query)
    ).access_token.get_secret_value() == "owner-token"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "expired",
        "zero",
        "future",
        "key",
        "resource",
        "policy",
        "scopes",
        "client",
        "issuer",
        "method",
    ],
)
async def test_invalid_grant_binding_and_lifetime_are_denied(
    runtime_case: RuntimeCase, change: str
) -> None:
    now = runtime_case.query.now
    changes: dict[str, dict[str, object]] = {
        "expired": {
            "issued_at": now - timedelta(hours=2),
            "lifetime": ExpiringPersonalToken(expires_at=now - timedelta(hours=1)),
        },
        "zero": {"lifetime": ExpiringPersonalToken(expires_at=now)},
        "future": {"issued_at": now + timedelta(seconds=1)},
        "key": {
            "key": runtime_case.query.key.model_copy(
                update={
                    "principal": CanonicalPrincipal(
                        namespace="trusted", subject="other"
                    )
                }
            )
        },
        "resource": {"resource": "https://other.example/mcp"},
        "policy": {"configuration_revision": "stale"},
        "scopes": {"requested_scopes": ("read",)},
        "client": {"client_id": "other"},
        "issuer": {"issuer": "https://other.example"},
        "method": {
            "client_mode": "preconfigured_confidential",
            "token_endpoint_auth_method": "client_secret_post",
        },
    }
    await install_authorization(
        runtime_case,
        authorize_personal_grant(runtime_case.grant.model_copy(update=changes[change])),
    )
    if change in ("expired", "zero"):
        with pytest.raises(PersonalAuthorizationRequired) as caught:
            await runtime_case.store.resolve(runtime_case.query)
        assert str(caught.value) == "Personal authorization required"
        assert caught.value.reason == "expired"
        assert caught.value.diagnostic == InvocationFailureDiagnostic(
            execution_mode="personal", stage="authorization", reason="authorization_expired"
        )
    else:
        with pytest.raises(PersonalRuntimeUnavailable) as caught_runtime:
            await runtime_case.store.resolve(runtime_case.query)
        assert type(caught_runtime.value) is PersonalRuntimeUnavailable
        assert str(caught_runtime.value) == "Personal authorization requires reconnect"
        assert caught_runtime.value.diagnostic == PERSONAL_RUNTIME_FAILURE


@pytest.mark.asyncio
async def test_unversioned_grant_requires_reconnect(runtime_case: RuntimeCase) -> None:
    raw = json.loads(
        authorize_personal_grant(runtime_case.grant).authorization.get_secret_value()
    )
    del raw["version"]
    await install_authorization(
        runtime_case, Authorized(authorization=SecretStr(json.dumps(raw)))
    )
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.store.resolve(runtime_case.query)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        "{}",
        '{"access_token":"legacy-token","expires_in":3600}',
        '{"version":1}',
        "[]",
    ],
)
async def test_opaque_legacy_and_malformed_authorization_is_preserved_but_denied(
    runtime_case: RuntimeCase, raw: str
) -> None:
    await install_authorization(runtime_case, Authorized(authorization=SecretStr(raw)))
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.store.resolve(runtime_case.query)
    connection = await runtime_case.bundle.personal_connections.get(
        runtime_case.query.key
    )
    assert isinstance(connection.authorization, Authorized)
    assert connection.authorization.authorization.get_secret_value() == raw


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing, message",
    [
        ("definition", "Personal connector unavailable"),
        ("configuration", "Personal authorization requires reconnect"),
        ("publication", "Personal connector unavailable"),
        ("grant", "Personal connector unavailable"),
        ("connection", "Personal authorization unavailable"),
    ],
)
async def test_missing_current_admission_state_denies(
    runtime_case: RuntimeCase, missing: str, message: str
) -> None:
    async with runtime_case.database.session(
        mode=TransactionMode.SERIALIZED_WRITE
    ) as session:
        if missing == "definition":
            await session.delete(CONNECTOR_DEFINITION_TABLE, DeleteQuery(NoFilter()))
        elif missing == "configuration":
            await session.delete(
                PERSONAL_OAUTH_CONFIGURATION_TABLE, DeleteQuery(NoFilter())
            )
        elif missing == "publication":
            await session.delete(PUBLICATION_STATE_TABLE, DeleteQuery(NoFilter()))
        elif missing == "grant":
            await session.delete(CONNECTOR_PERMISSION_TABLE, DeleteQuery(NoFilter()))
        else:
            await session.delete(PERSONAL_CONNECTION_TABLE, DeleteQuery(NoFilter()))
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await runtime_case.store.resolve(runtime_case.query)
    assert type(caught.value) is PersonalRuntimeUnavailable
    assert str(caught.value) == message
    assert caught.value.diagnostic == PERSONAL_RUNTIME_FAILURE


@pytest.mark.asyncio
async def test_rejection_precedes_expiry_in_runtime_target(
    runtime_case: RuntimeCase,
) -> None:
    target = await runtime_case.store.resolve(runtime_case.query)
    await runtime_case.store.reject_authorization(
        RejectPersonalAuthorization(
            key=target.key, expected_connection_revision=target.authorization_revision
        )
    )
    expired_query = runtime_case.query.model_copy(update={"now": target.expires_at})
    with pytest.raises(PersonalAuthorizationRequired) as caught:
        await runtime_case.store.resolve(expired_query)
    assert str(caught.value) == "Personal authorization required"
    assert caught.value.reason == "rejected"
    assert caught.value.diagnostic == PERSONAL_RUNTIME_FAILURE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "seconds, reason", [(0, "refresh_in_progress"), (31, "refresh_blocked")]
)
async def test_runtime_target_distinguishes_active_and_expired_refresh_exchange(
    runtime_case: RuntimeCase, seconds: int, reason: str
) -> None:
    grant = runtime_case.grant.model_copy(
        update={"refresh_token": PresentPersonalRefreshToken(token=SecretStr("refresh-token"))}
    )
    await install_authorization(runtime_case, authorize_personal_grant(grant))
    key, groups, now = runtime_case.query.key, runtime_case.query.group_ids, runtime_case.query.now
    store = EncryptedPersonalRefreshStore(
        runtime_case.database, AuthenticatedTextCipher("runtime-secret"), lambda: now
    )
    await store.reserve(ReservePersonalRefresh(key=key, group_ids=groups, claim_id="claim", now=now))
    await store.exchange(PersonalRefreshCommand(key=key, claim_id="claim", now=now))
    query = runtime_case.query.model_copy(update={"now": now + timedelta(seconds=seconds)})
    with pytest.raises(PersonalAuthorizationRequired) as caught:
        await runtime_case.store.resolve(query)
    assert str(caught.value) == "Personal authorization required"
    assert caught.value.reason == reason
    assert caught.value.diagnostic == PERSONAL_RUNTIME_FAILURE


@pytest.fixture
def delegated_failure() -> PersonalAuthorizationRequired:
    return PersonalAuthorizationRequired(
        "rejected",
        diagnostic=InvocationFailureDiagnostic(
            execution_mode="personal", stage="authorization", reason="authorization_rejected"
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("dependency", ["configuration", "grant"])
async def test_delegated_runtime_failure_retains_class_and_diagnostic(
    runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch, dependency: str,
    delegated_failure: PersonalAuthorizationRequired,
) -> None:
    if dependency == "configuration":
        monkeypatch.setattr(
            personal_runtime_authorizations,
            "load_personal_oauth_configuration",
            AsyncMock(side_effect=delegated_failure),
        )
    else:
        monkeypatch.setattr(
            personal_runtime_authorizations, "validated_bound_grant", Mock(side_effect=delegated_failure)
        )
    with pytest.raises(PersonalAuthorizationRequired) as caught:
        await runtime_case.store.resolve(runtime_case.query)
    assert caught.value is delegated_failure


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["health", "prepare"])
async def test_admitted_connection_failure_retains_class_and_diagnostic(
    runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch, phase: str,
    delegated_failure: PersonalAuthorizationRequired,
) -> None:
    admission = await runtime_case.bundle.personal_tool_access.admit_discovery(runtime_case.query)
    cipher = AuthenticatedTextCipher("runtime-secret")
    policy = personal_runtime_authorizations.SavedOAuthPersonalBindingPolicy(cipher)
    strategy = personal_runtime_authorizations.SavedOAuthPersonalCredentialStrategy(runtime_case.database, cipher)
    monkeypatch.setattr(
        personal_runtime_authorizations, "load_personal_connection", AsyncMock(side_effect=delegated_failure)
    )
    async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        operation = (
            policy.require_usable(session, runtime_case.query, admission.binding)
            if phase == "health"
            else strategy.prepare(session, admission.binding)
        )
        with pytest.raises(PersonalAuthorizationRequired) as caught:
            await operation
    assert caught.value is delegated_failure


@pytest.mark.asyncio
async def test_runtime_target_read_failure_is_not_an_authorization_requirement(
    runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        personal_runtime_authorizations,
        "matching_refresh",
        AsyncMock(side_effect=RuntimeError("private storage detail")),
    )
    with pytest.raises(PersonalRuntimeUnavailable) as caught:
        await runtime_case.store.resolve(runtime_case.query)
    assert type(caught.value) is PersonalRuntimeUnavailable
    assert str(caught.value) == "Personal authorization unavailable"
    assert caught.value.diagnostic == PERSONAL_RUNTIME_FAILURE
    assert caught.value.__suppress_context__


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dependency", ["load_personal_oauth_configuration", "matching_refresh"]
)
async def test_runtime_read_does_not_translate_cancellation(
    runtime_case: RuntimeCase, monkeypatch: pytest.MonkeyPatch, dependency: str
) -> None:
    cancellation = asyncio.CancelledError()
    monkeypatch.setattr(
        personal_runtime_authorizations, dependency, AsyncMock(side_effect=cancellation)
    )
    with pytest.raises(asyncio.CancelledError) as caught:
        await runtime_case.store.resolve(runtime_case.query)
    assert caught.value is cancellation


@pytest.mark.asyncio
@pytest.mark.parametrize("groups", [(), ("unverified-team",)])
async def test_only_supplied_verified_groups_may_supply_grants(
    runtime_case: RuntimeCase, groups: tuple[str, ...]
) -> None:
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.store.resolve(
            runtime_case.query.model_copy(update={"group_ids": groups})
        )


@pytest.mark.asyncio
async def test_capability_grant_does_not_substitute_for_connector_grant(
    runtime_case: RuntimeCase,
) -> None:
    async with runtime_case.database.session(
        mode=TransactionMode.SERIALIZED_WRITE
    ) as session:
        await session.delete(CONNECTOR_PERMISSION_TABLE, DeleteQuery(NoFilter()))
        await session.upsert(
            CAPABILITY_PERMISSION_TABLE,
            UpsertCommand(
                key=CapabilityPermissionKey(
                    target_kind="group", target_id="team",
                    connector_id="personal",
                    capability_kind="tool",
                    capability_key="read",
                ),
                row=CapabilityPermissionRecord(
                    grant_id=uuid4().hex, target_kind="group", target_id="team",
                    connector_id="personal",
                    capability_kind="tool",
                    capability_key="read",
                ),
            ),
        )
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.store.resolve(runtime_case.query)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transition", ["disable", "disconnect", "policy", "unpublish", "endpoint", "shared"]
)
async def test_current_policy_and_owner_revocations_deny(
    runtime_case: RuntimeCase, transition: str
) -> None:
    if transition == "unpublish":
        await runtime_case.bundle.publishing.unpublish_connector("personal")
    elif transition in ("endpoint", "shared"):
        definition = OAuthConnectorDefinition(
            connector_id="personal",
            display_name="Personal",
            endpoint_url="https://changed.example/mcp"
            if transition == "endpoint"
            else "https://resource.example/mcp",
            authorization_mode="shared" if transition == "shared" else "personal",
        )
        await runtime_case.bundle.definitions.save(
            SaveConnectorDefinition(definition=definition)
        )
    elif transition == "disable":
        await runtime_case.bundle.personal_connections.set_enabled(
            SetPersonalConnectionEnabled(key=runtime_case.query.key, enabled=False)
        )
    elif transition == "disconnect":
        await runtime_case.bundle.personal_connections.disconnect(
            runtime_case.query.key
        )
    else:
        configuration = await runtime_case.bundle.personal_oauth_configurations.get(
            PersonalOAuthConfigurationQuery(connector_id="personal")
        )
        await runtime_case.bundle.personal_oauth_configurations.replace(
            ReplacePersonalOAuthConfiguration(
                connector_id="personal",
                expected_revision=configuration.policy.revision,
                settings=PersonalOAuthSettings(
                    requested_scopes=("read",), client=configuration.policy.client
                ),
            )
        )
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.store.resolve(runtime_case.query)


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", ["owner", "cipher"])
async def test_encrypted_owner_transplant_and_wrong_cipher_deny(
    runtime_case: RuntimeCase, corruption: str
) -> None:
    key = runtime_case.query.key
    state = await runtime_case.bundle.personal_connections.get(key)
    payload = state.model_dump(mode="json")
    payload["authorization"]["authorization"] = authorize_personal_grant(
        runtime_case.grant
    ).authorization.get_secret_value()
    if corruption == "owner":
        payload["key"]["principal"]["subject"] = "other"
    cipher = AuthenticatedTextCipher(
        "wrong-secret" if corruption == "cipher" else "runtime-secret"
    )
    async with runtime_case.database.session(
        mode=TransactionMode.SERIALIZED_WRITE
    ) as session:
        await session.upsert(
            PERSONAL_CONNECTION_TABLE,
            UpsertCommand(
                key=PersonalConnectionRecordKey(
                    namespace=key.principal.namespace,
                    subject=key.principal.subject,
                    connector_id=key.connector_id,
                ),
                row=PersonalConnectionRecord(
                    namespace=key.principal.namespace,
                    subject=key.principal.subject,
                    connector_id=key.connector_id,
                    document=cipher.encrypt(json.dumps(payload)),
                ),
            ),
        )
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.store.resolve(runtime_case.query)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("access_token", "bad token"),
        ("granted_scopes", ["unapproved"]),
        ("requested_scopes", ["read", "read"]),
        ("refresh_token", {"kind": "present", "token": "\n"}),
        ("lifetime", {"kind": "expiring", "expires_at": "bad-date"}),
    ],
)
def test_grant_validation_rejects_malformed_tokens_scopes_and_expiry(
    field: str, value: object
) -> None:
    raw: dict[str, object] = dict(
        version=2,
        key={
            "principal": {"namespace": "trusted", "subject": "owner"},
            "connector_id": "personal",
        },
        issuer="https://issuer.example",
        resource="https://resource.example/mcp",
        client_id="client",
        token_endpoint="https://issuer.example/token",
        redirect_uri="https://umbod.example/callback",
        client_mode="preconfigured_public",
        token_endpoint_auth_method="none",
        requested_scopes=["read"],
        granted_scopes=["read"],
        configuration_revision="revision",
        issued_at="2026-01-01T00:00:00Z",
        lifetime={"kind": "unknown"},
        access_token="token",
        refresh_token={"kind": "absent"},
    )
    raw[field] = value
    with pytest.raises(ValidationError):
        PersonalOAuthGrant.model_validate(raw)
