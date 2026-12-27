import asyncio
from tests.support.personal_renewal import FixedPersonalCaller, UnsupportedRenewal
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.umbod.core.connectors.downstream_mcp.personal_caller_support import captured_personal_caller
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import approved_tool
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.connectors.downstream_mcp.personal.tools import ReplacePersonalToolPolicy
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from tests.support.connector_permissions import permission_grants
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.adapters.personal_runtime import InMemoryPersonalMcpTransport
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinitionModel, NoAuthConnectorDefinition, OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.connections import (
    CanonicalPrincipal,
    PersonalConnectionKey,
    RejectPersonalAuthorization,
    SetPersonalConnectionEnabled,
    Unauthorized,
)
from umbod.core.connectors.downstream_mcp.personal.tools import (
    InvokePersonalTool,
    PersonalInventoryRefreshRequired,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeBinding,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
    PersonalToolDiscoveryQuery,
    PersonalToolDiscoveryService,
    PersonalToolInventory,
    PersonalToolRecord,
    PersonalToolResult,
    PersonalToolRuntimeService,
)
from umbod.core.connectors.downstream_mcp.stores import ConnectorDefinitionStoreService, SaveConnectorDefinition, create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores.personal.runtime.binding_policy import ProjectedPersonalBinding, UnavailablePersonalBinding
from umbod.core.connectors.downstream_mcp.stores.personal.runtime.credentials import RevalidatedPersonalCredentialSource
from umbod.core.connectors.downstream_mcp.stores.personal.tools.access import EncryptedPersonalToolAccessStore
from umbod.core.connectors.downstream_mcp.stores.personal.tools.discovery import PersonalToolDiscoveryStore
from umbod.core.connectors.downstream_mcp.stores.schema import CONNECTOR_DEFINITION_TABLE
from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE
from umbod.core.persistence import Database, DatabaseSession, DeleteQuery, NoFilter, ReadSession, TransactionMode


class FakeBindingPolicy:
    def __init__(self, projection: ProjectedPersonalBinding) -> None:
        self.projection = projection
        self.bind_requests: list[PersonalRuntimeAuthorizationQuery] = []
        self.projected_keys: list[PersonalConnectionKey] = []

    def supports(self, definition: ConnectorDefinitionModel) -> bool:
        return definition.connector_id == self.projection.key.connector_id

    async def bind(self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, definition: ConnectorDefinitionModel) -> PersonalRuntimeBinding:
        self.bind_requests.append(query)
        state = self.projection
        if query.key != state.key or definition.endpoint_url != state.endpoint_url:
            raise PersonalRuntimeUnavailable("Test binding unavailable")
        return PersonalRuntimeBinding(
            key=state.key,
            endpoint_url=state.endpoint_url,
            authorization_revision=state.authorization_revision,
            configuration_revision=state.configuration_revision,
            inventory_expires_at=state.inventory_expires_at,
        )

    async def require_usable(self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, binding: PersonalRuntimeBinding) -> None:
        if not self.projection.usable or not self.projection.inventory_valid_from <= query.now < binding.inventory_expires_at:
            raise PersonalRuntimeUnavailable("Test binding unavailable")

    async def read_projected_binding(self, session: ReadSession, key: PersonalConnectionKey, now: datetime) -> ProjectedPersonalBinding | UnavailablePersonalBinding:
        self.projected_keys.append(key)
        return self.projection if key == self.projection.key else UnavailablePersonalBinding()


@dataclass(frozen=True)
class FakeDeferredCredential:
    target: PersonalRuntimeTarget

    async def resolve(self) -> PersonalRuntimeTarget:
        return self.target


class FakeCredentialStrategy:
    def __init__(self, endpoint_url: str, expires_at: datetime) -> None:
        self.endpoint_url = endpoint_url
        self._expires_at = expires_at
        self.prepared: list[PersonalRuntimeBinding] = []
        self.token = SecretStr("fixture-operation-token")

    async def prepare(self, session: DatabaseSession, binding: PersonalRuntimeBinding) -> FakeDeferredCredential:
        self.prepared.append(binding)
        return FakeDeferredCredential(PersonalRuntimeTarget(
            key=binding.key,
            endpoint_url=self.endpoint_url,
            authorization_revision=binding.authorization_revision,
            configuration_revision=binding.configuration_revision,
            access_token=self.token,
            expires_at=self._expires_at,
        ))

    async def reject_authorization(self, command: RejectPersonalAuthorization) -> None:
        raise AssertionError("Credential rejection was not expected")


@dataclass(frozen=True)
class BindingCase:
    database: Database
    query: PersonalRuntimeAuthorizationQuery
    listing: PersonalToolDiscoveryQuery
    policy: FakeBindingPolicy
    credential_strategy: FakeCredentialStrategy
    transport: InMemoryPersonalMcpTransport
    discovery: PersonalToolDiscoveryService
    runtime: PersonalToolRuntimeService
    reader: PersonalToolDiscoveryStore


async def _enable_owner(database: Database, query: PersonalRuntimeAuthorizationQuery, definition: OAuthConnectorDefinition, cipher: AuthenticatedTextCipher) -> None:
    stores = await create_downstream_mcp_stores(cipher, database, oauth_application_encryption_available=True)
    await stores.definitions.save(SaveConnectorDefinition(definition=definition))
    await stores.publishing.publish_connector(definition.connector_id)
    await stores.personal_tool_policies.replace(ReplacePersonalToolPolicy(
        connector_id=definition.connector_id, expected_revision="unconfigured",
        tools=(approved_tool("read"),), native_identities=(),
    ))
    await stores.activations.set_status(CapabilityRef("downstream_mcp", definition.connector_id, "tool", "read"), ActivationStatus.ENABLED)
    permissions = await create_group_permission_store(database)
    await permissions.update_group_permissions(permission_grants(
        "team", (definition.connector_id,), (ConnectorCapabilityRef(definition.connector_id, "tool", "read"),),
    ))
    await stores.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=query.key, enabled=True))
    connection = await stores.personal_connections.get(query.key)
    assert connection.enabled and isinstance(connection.authorization, Unauthorized)


@pytest_asyncio.fixture
async def binding_case() -> AsyncIterator[BindingCase]:
    database_runtime = await prepared_inmemory_runtime()
    try:
        database = database_runtime.database
        cipher = AuthenticatedTextCipher("test-binding-encryption")
        definition = OAuthConnectorDefinition(connector_id="personal", display_name="Personal", endpoint_url="https://resource.example/mcp", authorization_mode="personal")
        key = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="owner"), connector_id=definition.connector_id)
        now = datetime(2026, 1, 1, tzinfo=UTC)
        query = PersonalRuntimeAuthorizationQuery(key=key, group_ids=("team",), now=now)
        await _enable_owner(database, query, definition, cipher)
        policy = FakeBindingPolicy(ProjectedPersonalBinding(
            key=key, endpoint_url=definition.endpoint_url, authorization_revision="binding-1",
            expected_authorization_revision="binding-1", configuration_revision="configuration-1",
            inventory_valid_from=now, inventory_expires_at=now + timedelta(hours=1), usable=True,
        ))
        access = EncryptedPersonalToolAccessStore(database, cipher, policy)
        credential_strategy = FakeCredentialStrategy(definition.endpoint_url, now + timedelta(minutes=5))
        credentials = RevalidatedPersonalCredentialSource(database, access, credential_strategy)
        transport = InMemoryPersonalMcpTransport()
        transport.inventories[key] = PersonalToolInventory(tools=(approved_tool("read"),))
        transport.results[(key, "read")] = PersonalToolResult(result={"content": [], "structuredContent": {"owner": "owner"}})
        caller = captured_personal_caller(key.principal, query.group_ids)
        yield BindingCase(
            database=database, query=query, listing=PersonalToolDiscoveryQuery(principal=key.principal, definitions=(definition,), now=now),
            policy=policy, credential_strategy=credential_strategy, transport=transport,
            discovery=PersonalToolDiscoveryService(credentials, access, transport, lambda: now, renewal=UnsupportedRenewal()),
            runtime=PersonalToolRuntimeService(caller, access, credentials, transport, lambda: now, renewal=UnsupportedRenewal(), callers=FixedPersonalCaller(caller)),
            reader=PersonalToolDiscoveryStore(database, cipher, policy),
        )
    finally:
        await database_runtime.shutdown()


def _invocation(record: PersonalToolRecord) -> InvokePersonalTool:
    return InvokePersonalTool(
        identity=CapabilityIdentity(connector_kind="downstream_mcp", connector_id=record.definition.connector_id, capability_kind="tool", capability_key=record.tool.identity.downstream_name),
        inventory_revision=record.inventory_revision, fingerprint=record.fingerprint, arguments={"value": "input"},
    )


@pytest.mark.asyncio
async def test_injected_binding_discovers_and_invokes_without_a_saved_grant(binding_case: BindingCase) -> None:
    case = binding_case
    assert (await case.discovery.discover(case.query)).tool_count == 1
    target, = case.transport.list_requests
    assert target.expires_at < case.policy.projection.inventory_expires_at
    bind_count = len(case.policy.bind_requests)
    listing = case.listing.model_copy(update={"now": case.policy.projection.inventory_expires_at - timedelta(seconds=1)})
    record, = await case.reader.read_available(listing)
    assert case.policy.projected_keys == [case.query.key]
    assert len(case.policy.bind_requests) == bind_count
    assert len(case.credential_strategy.prepared) == 1

    assert (await case.runtime.execute(_invocation(record))).result["structuredContent"] == {"owner": "owner"}
    call, = case.transport.calls
    assert call.target == target
    assert call.target.key == case.query.key
    assert call.target.access_token == case.credential_strategy.token
    discovery, invocation = case.credential_strategy.prepared
    assert discovery == invocation


@pytest.mark.asyncio
async def test_denied_connector_grant_skips_binding_credentials_and_dispatch(binding_case: BindingCase) -> None:
    case = binding_case
    await case.discovery.discover(case.query)
    record, = await case.reader.read_available(case.listing)
    case.credential_strategy.prepared.clear()
    case.policy.bind_requests.clear()
    case.transport.list_requests.clear()
    async with case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(CONNECTOR_PERMISSION_TABLE, DeleteQuery(NoFilter()))

    with pytest.raises(PersonalRuntimeUnavailable):
        await case.discovery.discover(case.query)
    with pytest.raises(PersonalRuntimeUnavailable):
        await case.runtime.execute(_invocation(record))

    assert case.policy.bind_requests == []
    assert case.credential_strategy.prepared == []
    assert case.transport.list_requests == case.transport.calls == []


@pytest.mark.asyncio
async def test_shared_connector_is_not_admitted_or_listed_even_if_the_binding_policy_supports_it(binding_case: BindingCase) -> None:
    case = binding_case
    await case.discovery.discover(case.query)
    record, = await case.reader.read_available(case.listing)
    shared_definition = NoAuthConnectorDefinition(
        connector_id=record.definition.connector_id,
        display_name=record.definition.display_name,
        endpoint_url=record.definition.endpoint_url,
        public_path=record.definition.public_path,
    )
    assert case.policy.supports(shared_definition)
    definitions = ConnectorDefinitionStoreService(case.database, CONNECTOR_DEFINITION_TABLE)
    await definitions.save(SaveConnectorDefinition(definition=shared_definition))
    bind_count = len(case.policy.bind_requests)
    projection_count = len(case.policy.projected_keys)

    with pytest.raises(PersonalRuntimeUnavailable):
        await case.discovery.discover(case.query)
    with pytest.raises(PersonalRuntimeUnavailable):
        await case.runtime.execute(_invocation(record))
    listing = case.listing.model_copy(update={"definitions": (shared_definition,)})
    assert await case.reader.read_available(listing) == ()

    assert len(case.policy.bind_requests) == bind_count
    assert len(case.policy.projected_keys) == projection_count
    assert len(case.credential_strategy.prepared) == 1
    assert len(case.transport.list_requests) == 1
    assert case.transport.calls == []


@pytest.mark.asyncio
async def test_rotated_binding_hides_inventory_and_requires_rediscovery(binding_case: BindingCase) -> None:
    case = binding_case
    await case.discovery.discover(case.query)
    record, = await case.reader.read_available(case.listing)
    case.policy.projection = case.policy.projection.model_copy(update={"authorization_revision": "binding-2"})

    assert await case.reader.read_available(case.listing) == ()
    with pytest.raises(PersonalInventoryRefreshRequired):
        await case.runtime.execute(_invocation(record))

    assert len(case.credential_strategy.prepared) == 1
    assert len(case.transport.list_requests) == 1
    assert case.transport.calls == []


@pytest.mark.asyncio
async def test_mismatched_deferred_credential_target_is_not_dispatched(binding_case: BindingCase) -> None:
    case = binding_case
    case.credential_strategy.endpoint_url = "https://different.example/mcp"

    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal authorization unavailable$"):
        await case.discovery.discover(case.query)

    assert case.transport.list_requests == []
    assert await case.reader.read_available(case.listing) == ()


@pytest.mark.asyncio
async def test_connector_revoked_during_deferred_acquisition_is_not_dispatched(
    binding_case: BindingCase, monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = binding_case

    async def revoke_and_resolve(credential: FakeDeferredCredential) -> PersonalRuntimeTarget:
        async with case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(CONNECTOR_PERMISSION_TABLE, DeleteQuery(NoFilter()))
        return credential.target

    monkeypatch.setattr(FakeDeferredCredential, "resolve", revoke_and_resolve)
    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal connector unavailable$"):
        await asyncio.wait_for(case.discovery.discover(case.query), timeout=3)

    assert len(case.credential_strategy.prepared) == 1
    assert case.transport.list_requests == []
    assert await case.reader.read_available(case.listing) == ()
