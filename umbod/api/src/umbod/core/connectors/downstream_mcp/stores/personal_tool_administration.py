from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError

from umbod.core.activation import CAPABILITY_ACTIVATION_STATE_TABLE, ActivationStatus, CapabilityActivationState, CapabilityRef
from umbod.core.activation.stores.service import SessionActivationReader, set_statuses_in_session
from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.persistence import AllOf, Database, Equals, ReadSession, TransactionMode

from ..models import DiscoveredTool
from ..personal.tools import PersonalToolObservation, PersonalToolPolicyUnavailable, ReplacePersonalToolPolicy, contract_fingerprint
from ..personal.tools.activation import ActivatePersonalTools, PersonalToolReview, PersonalTools, personal_tools
from .personal_binding_policy import PersonalAuthorizationBindingPolicy, ProjectedPersonalBinding
from .personal_tool_policies import PersonalToolPolicyStoreService, load_personal_tool_policy
from .personal_tools_schema import (
    PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID,
    PERSONAL_TOOL_OBSERVATION_NAMESPACE,
    PERSONAL_TOOL_OBSERVATION_TABLE,
)
from .ports import CONNECTOR_DEFINITION_ADAPTER
from .queries import query_all
from .schema import CONNECTOR_DEFINITION_CONNECTOR_ID, CONNECTOR_DEFINITION_TABLE


@dataclass(frozen=True)
class PersonalToolAdministrationStore:
    database: Database
    cipher: TextCipher
    bindings: PersonalAuthorizationBindingPolicy
    policies: PersonalToolPolicyStoreService
    clock: Callable[[], datetime]

    async def review(self, query: PersonalToolReview) -> PersonalTools:
        async with self.database.read_session() as session:
            available = await self._available(session, query)
            statuses = await self._statuses(session, query.connector_id)
            return personal_tools(await load_personal_tool_policy(session, query.connector_id), available, statuses)

    async def activate(self, command: ActivatePersonalTools) -> PersonalTools:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            connector_id = command.connector_id
            available = await self._available(session, command)
            statuses = await self._statuses(session, connector_id)
            previous = await load_personal_tool_policy(session, connector_id)
            selected = command.select(personal_tools(previous, available, statuses))
            states = tuple(
                CapabilityActivationState(
                    ref=CapabilityRef("downstream_mcp", connector_id, "tool", op.capability_key),
                    activation_status=op.activation_status,
                )
                for op in command.operations
                if statuses.get(op.capability_key, ActivationStatus.DISABLED) != op.activation_status
            )
            replacement = await self.policies.apply_in_session(
                session,
                ReplacePersonalToolPolicy(
                    connector_id=connector_id, expected_revision=command.expected_revision,
                    tools=selected, native_identities=command.native_identities,
                ),
                frozenset(state.ref.capability_key for state in states),
            )
            await set_statuses_in_session(session, states, publish_tool_events=False)
            statuses.update((state.ref.capability_key, state.activation_status) for state in states)
            return personal_tools(replacement.policy, available, statuses)

    @staticmethod
    async def _statuses(session: ReadSession, connector_id: str) -> dict[str, ActivationStatus]:
        return await SessionActivationReader(session, CAPABILITY_ACTIVATION_STATE_TABLE).get_connector_statuses(
            "downstream_mcp", connector_id, "tool",
        )

    async def _available(self, session: ReadSession, query: PersonalToolReview) -> dict[str, DiscoveredTool]:
        row = await session.find_one(CONNECTOR_DEFINITION_TABLE, query_all(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, query.connector_id)))
        if row is None:
            raise PersonalToolPolicyUnavailable("Personal connector unavailable")
        definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(row.document)
        if definition.connector_id != query.connector_id or not self.bindings.supports(definition):
            raise PersonalToolPolicyUnavailable("Personal connector unavailable")
        rows = await session.find_many(PERSONAL_TOOL_OBSERVATION_TABLE, query_all(AllOf((
            Equals(PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID, query.connector_id),
            Equals(PERSONAL_TOOL_OBSERVATION_NAMESPACE, query.namespace),
        ))))
        now = self.clock()
        available: dict[str, DiscoveredTool] = {}
        for record in rows:
            try:
                observation = PersonalToolObservation.model_validate_json(self.cipher.decrypt(record.document))
            except (ConnectorConfigurationDecryptionError, ValidationError):
                continue
            key = observation.key
            if (key.connector_id, key.principal.namespace, key.principal.subject) != (query.connector_id, query.namespace, record.subject):
                continue
            state = await self.bindings.read_projected_binding(session, key, now)
            if not isinstance(state, ProjectedPersonalBinding) or state.key != key or state.endpoint_url != definition.endpoint_url:
                continue
            if not _current(observation, state, now):
                continue
            for tool in observation.tools:
                available[contract_fingerprint(tool)] = tool.model_copy(update={
                    "title": tool.identity.downstream_name, "description": "", "meta": {}, "icons": (),
                })
        return available


def _current(observation: PersonalToolObservation, state: ProjectedPersonalBinding, now: datetime) -> bool:
    return (
        state.usable
        and observation.configuration_revision == state.configuration_revision
        and observation.authorization_revision == state.authorization_revision
        and state.inventory_valid_from <= now < observation.expires_at <= state.inventory_expires_at
    )
