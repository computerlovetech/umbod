from uuid import uuid4
from tests.support.personal_renewal import UnsupportedRenewal
from tests.umbod.core.connectors.downstream_mcp.personal_discovery_support import read_available

from datetime import timedelta

import asyncio

import pytest
from jsonschema import ValidationError
from pydantic import SecretStr

from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities.domain import CapabilityIdentity
from tests.support.downstream_mcp_aggregates import delete_aggregate
from umbod.core.connectors.downstream_mcp.models import DiscoveredTool, DiscoveredToolWithoutOutputSchema, ToolIdentity
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, PersonalConnectionKey, SetPersonalConnectionEnabled
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalRuntimeTarget, PersonalRuntimeUnavailable, PersonalToolInventory
from umbod.core.connectors.downstream_mcp.personal.tools import (
    AdmitPersonalTool,
    PersonalToolDiscoveryService,
    PersonalToolPolicy,
    PersonalToolPolicyConflict,
    PersonalToolPolicyInvalid,
    ReplacePersonalToolPolicy,
    SavePersonalToolObservation,
    contract_fingerprint,
    validate_arguments,
    validate_contract_schema,
)
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test as create_downstream_mcp_stores
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery
from umbod.core.connectors.downstream_mcp.stores.personal.tools.policies import PersonalToolPolicyStoreService
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE, CONNECTOR_PERMISSION_TABLE, CapabilityRecipient
from umbod.core.persistence import AllFields, DeleteQuery, NoFilter, Query, TransactionMode, Unordered, UpsertCommand

__all__ = ["runtime_case"]


def approved_tool(name: str) -> DiscoveredTool:
    return DiscoveredToolWithoutOutputSchema(identity=ToolIdentity(connector_id="personal", downstream_name=name), title="Administrator title", description="Administrator description", input_schema={"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"], "additionalProperties": False})


async def replace_policy(case: RuntimeCase, tools: tuple[DiscoveredTool, ...]) -> PersonalToolPolicy:
    previous = await case.bundle.personal_tool_policies.get(ConnectorIdQuery(connector_id="personal"))
    result = await case.bundle.personal_tool_policies.replace(ReplacePersonalToolPolicy(connector_id="personal", expected_revision=previous.revision, tools=tools))
    return result.policy


async def enable_tool(case: RuntimeCase, name: str) -> None:
    await case.bundle.activations.set_status(CapabilityRef(connector_kind="downstream_mcp", connector_id="personal", capability_kind="tool", capability_key=name), ActivationStatus.ENABLED)
    async with case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await apply_capability_updates(
            session, CapabilityRecipient(target_kind="group", target_id="team"),
            (CapabilityPermissionUpdate(ConnectorCapabilityRef("personal", "tool", name), "enabled"),),
        )


async def save_matches(case: RuntimeCase, policy: PersonalToolPolicy) -> SavePersonalToolObservation:
    admission = await case.bundle.personal_tool_access.admit_discovery(case.query)
    command = SavePersonalToolObservation(query=case.query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision, tools=policy.tools, expires_at=admission.binding.inventory_expires_at)
    await case.bundle.personal_tool_access.save_observation(command, lambda: command.query.now)
    return command


@pytest.mark.asyncio
async def test_unchanged_policy_retains_revision_activation_and_grants(runtime_case: RuntimeCase) -> None:
    tool = approved_tool("read")
    policy = await replace_policy(runtime_case, (tool,))
    await enable_tool(runtime_case, "read")
    await save_matches(runtime_case, policy)
    result = await runtime_case.bundle.personal_tool_policies.replace(ReplacePersonalToolPolicy(connector_id="personal", expected_revision=policy.revision, tools=(tool,)))
    assert result.policy == policy
    assert result.changed_tools == result.revoked_grants == ()
    records = await read_available(runtime_case.bundle, runtime_case.query)
    assert len(records) == 1
    assert "owner-token" not in records[0].model_dump_json()


@pytest.mark.asyncio
async def test_metadata_schema_change_preserves_tool_grants_activation_and_private_inventory(runtime_case: RuntimeCase) -> None:
    first, second = approved_tool("read"), approved_tool("write")
    policy = await replace_policy(runtime_case, (first, second))
    for name in ("read", "write"):
        await enable_tool(runtime_case, name)
    await save_matches(runtime_case, policy)
    private_inventory = await read_available(runtime_case.bundle, runtime_case.query)
    grants_query = Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered())
    async with runtime_case.database.session(mode=TransactionMode.READ_WRITE) as session:
        previous_grants = await session.find_many(CAPABILITY_PERMISSION_TABLE, grants_query)
    changed = first.model_copy(update={"input_schema": {"type": "object"}})
    result = await runtime_case.bundle.personal_tool_policies.replace(ReplacePersonalToolPolicy(connector_id="personal", expected_revision=policy.revision, tools=(changed, second)))
    assert result.changed_tools == ("read",)
    assert result.revoked_grants == ()
    assert await read_available(runtime_case.bundle, runtime_case.query) == private_inventory
    async with runtime_case.database.session(mode=TransactionMode.READ_WRITE) as session:
        assert await session.find_many(CAPABILITY_PERMISSION_TABLE, grants_query) == previous_grants
    for name in ("read", "write"):
        ref = CapabilityRef(connector_kind="downstream_mcp", connector_id="personal", capability_kind="tool", capability_key=name)
        assert await runtime_case.bundle.activations.get_status(ref) == ActivationStatus.ENABLED
    catalog = await runtime_case.bundle.catalogs.get(ConnectorIdQuery(connector_id="personal"))
    assert catalog.snapshot.tools == (changed, second)


@pytest.mark.asyncio
async def test_active_revision_distinguishes_boolean_and_numeric_schema_constants(runtime_case: RuntimeCase) -> None:
    tool = approved_tool("read")
    boolean = tool.model_copy(update={"input_schema": {"type": "object", "properties": {"flag": {"const": True}}}})
    numeric = tool.model_copy(update={"input_schema": {"type": "object", "properties": {"flag": {"const": 1}}}})
    first = await replace_policy(runtime_case, (boolean,))
    query = ConnectorIdQuery(connector_id="personal")
    policies = runtime_case.bundle.personal_tool_policies
    assert await policies.active_contracts(query) == {}
    await enable_tool(runtime_case, "read")
    assert await policies.active_contracts(query) == {"read": contract_fingerprint(boolean)}
    second = await replace_policy(runtime_case, (numeric,))
    assert first.revision != second.revision
    assert await policies.active_contracts(query) == {"read": contract_fingerprint(numeric)}


@pytest.mark.asyncio
async def test_retained_policy_can_span_more_than_one_inventory(runtime_case: RuntimeCase) -> None:
    tools = tuple(approved_tool(f"tool_{index}") for index in range(257))
    policy = await replace_policy(runtime_case, tools)
    assert policy.tools == tools


@pytest.mark.asyncio
async def test_policy_compare_and_swap_and_explicit_empty_contract(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, ())
    assert policy.tools == ()
    with pytest.raises(PersonalToolPolicyConflict):
        await runtime_case.bundle.personal_tool_policies.replace(ReplacePersonalToolPolicy(connector_id="personal", expected_revision="unconfigured", tools=()))
    recreated = await create_downstream_mcp_stores("runtime-secret", runtime_case.database)
    assert await recreated.personal_tool_policies.get(ConnectorIdQuery(connector_id="personal")) == policy


@pytest.mark.asyncio
@pytest.mark.parametrize("fault_phase", ("personal_tool_permissions", "personal_tool_policy_saved"))
async def test_policy_fault_rolls_back_metadata_and_projection_changes(runtime_case: RuntimeCase, fault_phase: str) -> None:
    tool = approved_tool("read")
    policy = await replace_policy(runtime_case, (tool,))
    await enable_tool(runtime_case, "read")
    await save_matches(runtime_case, policy)

    def fail(phase: str) -> None:
        if phase == fault_phase:
            raise RuntimeError("injected")

    store = PersonalToolPolicyStoreService(runtime_case.database, lambda: runtime_case.query.now, fail)
    with pytest.raises(RuntimeError, match="injected"):
        await store.replace(ReplacePersonalToolPolicy(connector_id="personal", expected_revision=policy.revision, tools=()))
    assert await runtime_case.bundle.personal_tool_policies.get(ConnectorIdQuery(connector_id="personal")) == policy
    assert len(await read_available(runtime_case.bundle, runtime_case.query)) == 1
    catalog = await runtime_case.bundle.catalogs.get(ConnectorIdQuery(connector_id="personal"))
    assert catalog.snapshot.tools == policy.tools


async def assert_stale_observation_save_rejects_revocation(runtime_case: RuntimeCase, revocation: str) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    command = await save_matches(runtime_case, policy)
    if revocation == "disable":
        await runtime_case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=runtime_case.query.key, enabled=False))
    elif revocation == "disconnect":
        await runtime_case.bundle.personal_connections.disconnect(runtime_case.query.key)
    elif revocation == "configuration":
        from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationQuery, PersonalOAuthSettings, PreconfiguredPublicOAuthClient, ReplacePersonalOAuthConfiguration
        configuration = await runtime_case.bundle.personal_oauth_configurations.get(PersonalOAuthConfigurationQuery(connector_id="personal"))
        await runtime_case.bundle.personal_oauth_configurations.replace(ReplacePersonalOAuthConfiguration(connector_id="personal", expected_revision=configuration.policy.revision, settings=PersonalOAuthSettings(requested_scopes=("different",), client=PreconfiguredPublicOAuthClient(issuer_url="https://issuer.example", client_id="client"))))
    elif revocation == "unpublish":
        await runtime_case.bundle.publishing.unpublish_connector("personal")
    elif revocation == "connector_grant":
        async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(CONNECTOR_PERMISSION_TABLE, DeleteQuery(NoFilter()))
    elif revocation == "delete":
        await delete_aggregate(runtime_case.database, "personal")
    else:
        from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import install_authorization
        from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
        await install_authorization(runtime_case, authorize_personal_grant(runtime_case.grant.model_copy(update={"access_token": SecretStr("rotated")})))
    with pytest.raises(PersonalRuntimeUnavailable):
        await runtime_case.bundle.personal_tool_access.save_observation(command, lambda: command.query.now)
    records = await read_available(runtime_case.bundle, runtime_case.query)
    assert len(records) == (1 if revocation in ("unpublish", "connector_grant") else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ("disable", "disconnect", "unpublish", "connector_grant"))
async def test_stale_observation_save_rejects_owner_or_server_revocation(runtime_case: RuntimeCase, revocation: str) -> None:
    await assert_stale_observation_save_rejects_revocation(runtime_case, revocation)


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ("configuration", "delete", "rotate"))
async def test_stale_observation_save_rejects_authorization_changes(runtime_case: RuntimeCase, revocation: str) -> None:
    await assert_stale_observation_save_rejects_revocation(runtime_case, revocation)


@pytest.mark.asyncio
async def test_owner_inventory_reader_defers_connector_grant_filtering_to_mcp(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    await save_matches(runtime_case, policy)
    assert len(await read_available(runtime_case.bundle, runtime_case.query)) == 1
    await enable_tool(runtime_case, "read")
    assert len(await read_available(runtime_case.bundle, runtime_case.query)) == 1
    async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(CONNECTOR_PERMISSION_TABLE, DeleteQuery(NoFilter()))
    assert len(await read_available(runtime_case.bundle, runtime_case.query)) == 1


@pytest.mark.asyncio
async def test_personal_admission_cannot_use_an_agent_grant_for_a_matching_group_id(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    await enable_tool(runtime_case, "read")
    await save_matches(runtime_case, policy)
    agent_id = uuid4().hex
    command = AdmitPersonalTool(
        query=runtime_case.query.model_copy(update={"group_ids": ("team", agent_id)}),
        identity=CapabilityIdentity(connector_kind="downstream_mcp", connector_id="personal", capability_kind="tool", capability_key="read"),
        inventory_revision=(await read_available(runtime_case.bundle, runtime_case.query))[0].inventory_revision,
        fingerprint=contract_fingerprint(policy.tools[0]),
    )
    access = runtime_case.bundle.personal_tool_access
    assert (await access.admit(command)).tool == policy.tools[0]
    ref = ConnectorCapabilityRef("personal", "tool", "read")
    async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await apply_capability_updates(
            session, CapabilityRecipient(target_kind="group", target_id="team"), (CapabilityPermissionUpdate(ref, "disabled"),),
        )
        await apply_capability_updates(
            session, CapabilityRecipient(target_kind="agent", target_id=agent_id), (CapabilityPermissionUpdate(ref, "enabled"),),
        )
    with pytest.raises(PersonalRuntimeUnavailable):
        await access.admit(command)


@pytest.mark.asyncio
async def test_admission_rejects_foreign_identity_and_stale_fingerprint(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    await enable_tool(runtime_case, "read")
    await save_matches(runtime_case, policy)
    identity = CapabilityIdentity(connector_kind="downstream_mcp", connector_id="personal", capability_kind="tool", capability_key="read")
    command = AdmitPersonalTool(query=runtime_case.query, identity=identity, inventory_revision=(await read_available(runtime_case.bundle, runtime_case.query))[0].inventory_revision, fingerprint=contract_fingerprint(policy.tools[0]))
    assert (await runtime_case.bundle.personal_tool_access.admit(command)).tool == policy.tools[0]
    for invalid in (command.model_copy(update={"fingerprint": "0" * 64}), command.model_copy(update={"identity": identity.model_copy(update={"capability_kind": "prompt"})}), command.model_copy(update={"identity": identity.model_copy(update={"connector_id": "foreign"})})):
        with pytest.raises(PersonalRuntimeUnavailable):
            await runtime_case.bundle.personal_tool_access.admit(invalid)


class InventoryTransport:
    def __init__(self, tools: tuple[DiscoveredTool, ...]) -> None:
        self._tools = tools

    async def list_tools(self, target: PersonalRuntimeTarget) -> PersonalToolInventory:
        return PersonalToolInventory(tools=self._tools)


@pytest.mark.asyncio
async def test_discovery_keeps_private_metadata_out_of_global_catalogue(runtime_case: RuntimeCase) -> None:
    tool = approved_tool("read")
    private = tool.model_copy(update={"title": "Private title", "description": "Private description"})
    service = PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, InventoryTransport((private, approved_tool("unapproved"))), lambda: runtime_case.query.now, renewal=UnsupportedRenewal())
    result = await service.discover(runtime_case.query)
    assert result.tool_count == 2
    catalog = await runtime_case.bundle.catalogs.get(ConnectorIdQuery(connector_id="personal"))
    assert not catalog.found
    assert "unapproved" not in result.model_dump_json()
    assert tuple(record.tool for record in await read_available(runtime_case.bundle, runtime_case.query)) == (private, approved_tool("unapproved"))


@pytest.mark.asyncio
async def test_observation_cannot_be_saved_for_foreign_owner_or_after_expiry(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    command = await save_matches(runtime_case, policy)
    foreign = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="other"), connector_id="personal")
    for query in (runtime_case.query.model_copy(update={"key": foreign}), runtime_case.query.model_copy(update={"now": command.binding.inventory_expires_at + timedelta(seconds=1)})):
        with pytest.raises(PersonalRuntimeUnavailable):
            await runtime_case.bundle.personal_tool_access.save_observation(command.model_copy(update={"query": query}), lambda now=query.now: now)


@pytest.mark.parametrize("schema", ({"$ref": "https://evil.example/schema"}, {"$dynamicRef": "file:///tmp/schema"}, {"$schema": "http://json-schema.org/draft-07/schema#"}, {"$id": "https://evil.example/", "$ref": "#x"}))
def test_contract_rejects_external_schema_resolution(schema: dict[str, object]) -> None:
    with pytest.raises(PersonalToolPolicyInvalid):
        validate_contract_schema(schema)


def test_fingerprint_ignores_private_labels_but_tracks_execution_and_schema() -> None:
    tool = approved_tool("read")
    baseline = contract_fingerprint(tool)
    assert baseline == contract_fingerprint(tool.model_copy(update={"title": "Private", "description": "Private"}))
    assert baseline != contract_fingerprint(tool.model_copy(update={"execution": {"taskSupport": "required"}}))
    validate_arguments(tool, {"value": "ok"})
    with pytest.raises(ValidationError):
        validate_arguments(tool, {"value": 1})
    with pytest.raises(ValidationError):
        validate_arguments(tool, {})


@pytest.mark.asyncio
async def test_two_principals_keep_distinct_inventories_and_reject_cipher_transplant(runtime_case: RuntimeCase) -> None:
    from umbod.core.connectors.downstream_mcp.personal.connections import ReplacePersonalAuthorization
    from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
    from umbod.core.connectors.downstream_mcp.stores.personal.tools.schema import PERSONAL_TOOL_OBSERVATION_TABLE, PersonalToolObservationRecordKey

    first = approved_tool("read")
    second = first.model_copy(update={"input_schema": {"type": "object", "properties": {"other": {"type": "integer"}}}, "description": "Other owner only"})
    other_key = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="other"), connector_id="personal")
    other_connection = await runtime_case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=other_key, enabled=True))
    other_grant = runtime_case.grant.model_copy(update={"key": other_key, "access_token": SecretStr("other-token")})
    await runtime_case.bundle.personal_connections.replace_authorization(ReplacePersonalAuthorization(key=other_key, expected_revision=other_connection.revision, authorization=authorize_personal_grant(other_grant)))
    other_query = runtime_case.query.model_copy(update={"key": other_key})
    for query, tool in ((runtime_case.query, first), (other_query, second)):
        await PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, InventoryTransport((tool,)), lambda: runtime_case.query.now, renewal=UnsupportedRenewal()).discover(query)
    assert tuple(record.tool.identity.downstream_name for record in await read_available(runtime_case.bundle, runtime_case.query)) == ("read",)
    assert tuple(record.tool for record in await read_available(runtime_case.bundle, other_query)) == (second,)
    assert not (await runtime_case.bundle.catalogs.get(ConnectorIdQuery(connector_id="personal"))).found
    async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        rows = await session.find_many(PERSONAL_TOOL_OBSERVATION_TABLE, Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()))
        first_row = next(row for row in rows if row.subject == "owner")
        other_row = next(row for row in rows if row.subject == "other")
        await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=PersonalToolObservationRecordKey(namespace=other_row.namespace, subject=other_row.subject, connector_id=other_row.connector_id), row=other_row.model_copy(update={"document": first_row.document})))
    assert await read_available(runtime_case.bundle, other_query) == ()


@pytest.mark.asyncio
async def test_live_schema_difference_becomes_private_inventory_after_explicit_discovery(runtime_case: RuntimeCase) -> None:
    tool = approved_tool("read")
    await replace_policy(runtime_case, (tool,))
    await enable_tool(runtime_case, "read")
    changed = tool.model_copy(update={"input_schema": {}})
    result = await PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, InventoryTransport((changed,)), lambda: runtime_case.query.now, renewal=UnsupportedRenewal()).discover(runtime_case.query)
    assert result.tool_count == 1
    assert (await read_available(runtime_case.bundle, runtime_case.query))[0].tool == changed


async def _install_conflicting_tool(runtime_case: RuntimeCase) -> None:
    from umbod.core.connectors.downstream_mcp.models import StaticBearerConnectorDefinition, ToolCatalogSnapshot
    from umbod.core.connectors.downstream_mcp.stores import ReplaceToolCatalog, SaveConnectorDefinition

    tool = approved_tool("read")
    other = StaticBearerConnectorDefinition(connector_id="other", display_name="Personal", endpoint_url="https://other.example/mcp", tool_name_prefix="Personal")
    await runtime_case.bundle.definitions.save(SaveConnectorDefinition(definition=other))
    await runtime_case.bundle.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(connector_id="other", discovered_at=runtime_case.query.now, tools=(tool.model_copy(update={"identity": ToolIdentity(connector_id="other", downstream_name="read")}),))))


@pytest.mark.asyncio
async def test_collision_with_unpublished_connector_is_denied(runtime_case: RuntimeCase) -> None:
    await _install_conflicting_tool(runtime_case)
    tool = approved_tool("read")
    command = ReplacePersonalToolPolicy(connector_id="personal", expected_revision="unconfigured", tools=(tool,))
    with pytest.raises(PersonalToolPolicyInvalid):
        await runtime_case.bundle.personal_tool_policies.replace(command)


@pytest.mark.asyncio
async def test_noop_restores_only_missing_projection_without_reenabling_tool(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    await runtime_case.bundle.catalogs.delete(ConnectorIdQuery(connector_id="personal"))
    result = await runtime_case.bundle.personal_tool_policies.replace(ReplacePersonalToolPolicy(connector_id="personal", expected_revision=policy.revision, tools=policy.tools))
    assert result.policy == policy
    assert result.changed_tools == result.revoked_grants == ()
    assert await read_available(runtime_case.bundle, runtime_case.query) == ()
    assert (await runtime_case.bundle.catalogs.get(ConnectorIdQuery(connector_id="personal"))).snapshot.tools == policy.tools


@pytest.mark.asyncio
async def test_policy_concurrent_compare_and_swap_has_exactly_one_winner(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, ())
    outcomes = await asyncio.gather(*(runtime_case.bundle.personal_tool_policies.replace(ReplacePersonalToolPolicy(connector_id="personal", expected_revision=policy.revision, tools=(approved_tool(name),))) for name in ("read", "write")), return_exceptions=True)
    assert sum(isinstance(result, PersonalToolPolicyConflict) for result in outcomes) == 1


@pytest.mark.asyncio
async def test_aggregate_delete_fault_restores_policy_and_owner_observation(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    await enable_tool(runtime_case, "read")
    await save_matches(runtime_case, policy)

    def fail(phase: str) -> None:
        if phase == "definition":
            raise RuntimeError("injected")

    with pytest.raises(RuntimeError, match="injected"):
        await delete_aggregate(runtime_case.database, "personal", fail)
    assert await runtime_case.bundle.personal_tool_policies.get(ConnectorIdQuery(connector_id="personal")) == policy
    assert len(await read_available(runtime_case.bundle, runtime_case.query)) == 1


@pytest.mark.asyncio
async def test_observations_survive_store_recreation(runtime_case: RuntimeCase) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("read"),))
    await enable_tool(runtime_case, "read")
    await save_matches(runtime_case, policy)
    recreated = await create_downstream_mcp_stores("runtime-secret", runtime_case.database)
    assert len(await read_available(recreated, runtime_case.query)) == 1


@pytest.mark.asyncio
async def test_discovery_rechecks_time_after_network(runtime_case: RuntimeCase) -> None:
    tool = approved_tool("read")
    await replace_policy(runtime_case, (tool,))
    now = runtime_case.query.now

    class ExpiringDuringDiscovery(InventoryTransport):
        async def list_tools(self, target: PersonalRuntimeTarget) -> PersonalToolInventory:
            nonlocal now
            now += timedelta(hours=2)
            return await super().list_tools(target)

    service = PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, ExpiringDuringDiscovery((tool,)), lambda: now, renewal=UnsupportedRenewal())
    with pytest.raises(PersonalRuntimeUnavailable):
        await service.discover(runtime_case.query)
    assert now == runtime_case.query.now + timedelta(hours=2)
    assert await read_available(runtime_case.bundle, runtime_case.query) == ()


def test_local_schema_references_and_explicit_empty_output_contract() -> None:
    from umbod.core.connectors.downstream_mcp.models import DiscoveredToolWithOutputSchema
    from umbod.core.connectors.downstream_mcp.personal.tools import validate_output

    tool = approved_tool("read")
    local = tool.model_copy(update={"input_schema": {"$defs": {"value": {"type": "string"}}, "type": "object", "properties": {"value": {"$ref": "#/$defs/value"}}, "required": ["value"]}})
    validate_arguments(local, {"value": "valid"})
    with pytest.raises(ValidationError):
        validate_arguments(local, {"value": 42})
    present = DiscoveredToolWithOutputSchema(**tool.model_dump(exclude={"output_schema_status"}), output_schema={})
    assert contract_fingerprint(present) != contract_fingerprint(tool)
    validate_output(present, {})


@pytest.mark.asyncio
async def test_personal_publication_checks_approved_names_but_allows_catalogue_free(runtime_case: RuntimeCase) -> None:
    from umbod.core.capabilities.tools.names import PublicToolNameConflictError
    from umbod.core.connectors.downstream_mcp.management.queries import DownstreamConnectorQueries
    from umbod.core.connectors.downstream_mcp.publishing.service import DownstreamConnectorPublisher

    bundle = runtime_case.bundle
    queries = DownstreamConnectorQueries(bundle.definitions, bundle.credentials, bundle.catalogs, bundle.health, bundle.publishing)
    from tests.support.personal_oauth_setup import SETUP_CALLBACK, install_setup_validation

    publisher = DownstreamConnectorPublisher(bundle.publishing, queries, bundle.unit_of_work, SETUP_CALLBACK)
    await install_setup_validation(bundle, "personal")
    await bundle.publishing.unpublish_connector("personal")
    await publisher.publish("personal")
    assert await bundle.publishing.is_published("personal")
    await replace_policy(runtime_case, (approved_tool("read"),))
    await bundle.publishing.unpublish_connector("personal")
    await _install_conflicting_tool(runtime_case)
    await bundle.publishing.publish_connector("other")
    with pytest.raises(PublicToolNameConflictError):
        await publisher.publish("personal")
    assert not await bundle.publishing.is_published("personal")


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidity", ["foreign", "duplicate", "bad_schema", "remote_ref"])
async def test_discovery_rejects_invalid_tool_documents_without_replacing_inventory(
    runtime_case: RuntimeCase, invalidity: str,
) -> None:
    await save_matches(runtime_case, await replace_policy(runtime_case, (approved_tool("existing"),)))
    previous = await read_available(runtime_case.bundle, runtime_case.query)
    tool = approved_tool("lookup")
    invalid = {
        "foreign": (tool.model_copy(update={"identity": ToolIdentity(connector_id="other", downstream_name="lookup")}),),
        "duplicate": (tool, tool),
        "bad_schema": (tool.model_copy(update={"input_schema": {"type": "not-a-json-type"}}),),
        "remote_ref": (tool.model_copy(update={"input_schema": {"$ref": "https://private.example/schema"}}),),
    }
    service = PersonalToolDiscoveryService(
        runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access,
        InventoryTransport(invalid[invalidity]), lambda: runtime_case.query.now, renewal=UnsupportedRenewal(),
    )
    with pytest.raises(PersonalRuntimeUnavailable, match="Personal discovery unavailable"):
        await service.discover(runtime_case.query)
    assert await read_available(runtime_case.bundle, runtime_case.query) == previous
