from dataclasses import dataclass

from umbod.core.activation import CAPABILITY_ACTIVATION_STATE_TABLE, ActivationStatus, CapabilityActivationState, CapabilityRef
from umbod.core.activation.stores.service import SessionActivationReader, set_statuses_in_session
from umbod.core.configuration.persistence import TextCipher
from umbod.core.persistence import Database, ReadSession, TransactionMode

from ..models import DiscoveredTool
from ..personal.tools import ReplacePersonalToolPolicy
from ..personal.tools.activation import ActivatePersonalTools, PersonalToolReview, PersonalTools, personal_tools
from .personal_binding_policy import PersonalAuthorizationBindingPolicy
from .personal_tool_catalogue import current_catalogue_scope, read_catalogue_entries
from .personal_tool_policies import PersonalToolPolicyStoreService, load_personal_tool_policy


@dataclass(frozen=True)
class PersonalToolAdministrationStore:
    database: Database
    cipher: TextCipher
    bindings: PersonalAuthorizationBindingPolicy
    policies: PersonalToolPolicyStoreService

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
        scope = await current_catalogue_scope(session, self.cipher, self.bindings, query.connector_id, query.namespace)
        return await read_catalogue_entries(session, self.cipher, scope)
