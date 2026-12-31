from dataclasses import dataclass
from typing import Literal

from umbod.core.activation.stores.reads import plan_activation_reads
from umbod.core.capabilities.descriptions.overrides import ConnectorCapabilityDescriptionKey, OverrideRevisionConflictError
from umbod.core.connectors.downstream_mcp.models import uses_personal_oauth
from umbod.core.connectors.downstream_mcp.stores.definitions import read_definition_in_session
from umbod.core.connectors.downstream_mcp.stores.discovery_generation import discovery_generations
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionFound
from umbod.core.connectors.downstream_mcp.stores.schema import CONNECTOR_DEFINITION_TABLE
from umbod.core.invocation import ConnectorInvocationPolicyRevisionConflict
from umbod.core.permissions.ports import GroupPermissionStore
from umbod.core.persistence import Database, ReadPlan, ReadSession, TransactionMode
from umbod.core.publishing.stores.reads import plan_publication_reads
from umbod.core.tool_exposure import ExposureDefaults

from .capability_mutation import CapabilityMutation, DescriptionSessionMutation
from .catalog import ConnectorConfigurationCatalog
from .managed_permissions import AssignmentTargets, GroupChanges, PermissionRollback, read_assignment_targets
from .models import SetCapabilityActivation, SetCapabilityInvocationPolicy
from .ports import ConnectorConfigurationReader
from .requests import ReadConnectorConfiguration, UpsertConnectorConfiguration
from .results import ConfigurationRejected, ConfigurationResult, rejected


@dataclass(frozen=True)
class _Targets:
    generation: int
    publication: int
    published: bool
    personal: bool
    activations: dict[tuple[str, str], str]
    assignments: AssignmentTargets


async def _targets(session: ReadSession, request: UpsertConnectorConfiguration) -> _Targets:
    identifier = request.connector.connector_id
    desired = request.desired_state
    generations = await discovery_generations(session, frozenset({identifier}))
    definition = await read_definition_in_session(session, CONNECTOR_DEFINITION_TABLE, identifier)
    plan = ReadPlan()
    publications = plan_publication_reads(plan, (identifier,))
    activations = plan_activation_reads(plan, (identifier,))
    results = await plan.execute(session)
    publication = results.get(publications[0])
    selected = {
        (op.capability_kind, op.capability_key) for op in desired.controls if isinstance(op, SetCapabilityActivation)
    }
    return _Targets(
        generations.get(identifier, 0), publication[0].revision if publication else 0,
        bool(publication and publication[0].published),
        isinstance(definition, ConnectorDefinitionFound) and uses_personal_oauth(definition.definition),
        {
            (row.capability_kind, row.capability_key): row.updated_at for row in results.get(activations[0])
            if row.connector_kind == "downstream_mcp" and (row.capability_kind, row.capability_key) in selected
        },
        await read_assignment_targets(session, identifier, desired),
    )


class CatalogAdministratorConfigurationMutation:
    def __init__(
        self,
        database: Database,
        store: ConnectorConfigurationCatalog,
        reader: ConnectorConfigurationReader,
        descriptions: DescriptionSessionMutation,
        permissions: GroupPermissionStore,
        defaults: ExposureDefaults,
    ) -> None:
        self._database = database
        self._store = store
        self._reader = reader
        self._capabilities = CapabilityMutation(database, descriptions, defaults)
        self._permissions = permissions

    async def upsert(self, request: UpsertConnectorConfiguration) -> ConfigurationResult:
        connector = request.connector
        desired = request.desired_state
        if not desired.matches(connector.connector_id, sdk=False):
            return rejected("connector_not_found", "Use the selected connector ID")
        async with self._database.read_session() as session:
            targets = await _targets(session, request)
        invalid = await self._validate(request, targets)
        if isinstance(invalid, ConfigurationRejected):
            return invalid
        changes = await GroupChanges.prepare(self._permissions, desired, targets.assignments)
        if isinstance(changes, ConfigurationRejected):
            return changes
        key = ConnectorCapabilityDescriptionKey(kind=connector.connector_kind, connector_id=connector.connector_id)
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                current = await _targets(session, request)
                if current.assignments.groups != targets.assignments.groups:
                    return rejected("group_instance_changed", "Group registration changed")
                if current != targets:
                    return rejected("revision_conflict", "Connector configuration changed")
                result = await self._capabilities.apply_in_session(
                    session, key, desired.controls, "not_required", publish_tool_events=current.published,
                )
                if isinstance(result, ConfigurationRejected):
                    return result
                if isinstance(result, ConnectorInvocationPolicyRevisionConflict):
                    return self._capabilities.policy_rejection(result)
                await changes.apply(session, self._permissions, direct_only=False)
        except PermissionRollback as failure:
            return failure.rejection
        except OverrideRevisionConflictError:
            return self._capabilities.concurrent_description_change()
        return await self._reader.read(ReadConnectorConfiguration(principal=request.principal, connector=connector))

    async def _validate(self, request: UpsertConnectorConfiguration, targets: _Targets) -> Literal[True] | ConfigurationRejected:
        if not await self._store.has_connector(request.connector):
            return rejected("connector_not_found", "Connector not found")
        keys = {
            (item.capability_kind, item.capability_key)
            for item in await self._store.list_capabilities(request.connector)
            if item.connector_id == request.connector.connector_id
        }
        desired = request.desired_state
        requested = {
            (op.capability_kind, op.capability_key)
            for op in desired.controls if isinstance(op, (SetCapabilityActivation, SetCapabilityInvocationPolicy))
        }
        requested.update(
            (item.capability_kind, item.capability_key) for group in desired.groups for item in group.patch.capabilities
        )
        if requested - keys:
            return rejected("capability_not_found", "Connector capability not found")
        if any(group.patch.exposures or any(item.permission_status == "enabled" for item in group.patch.connectors)
               for group in desired.groups) and not (targets.published if targets.personal else keys):
            return rejected("connector_not_found", "Connector is not available for grants")
        return True
