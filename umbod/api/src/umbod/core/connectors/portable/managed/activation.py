from typing import Literal
from uuid import UUID

from umbod.core.activation.domain import ActivationStatus
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.tools.configuration_mutation import (
    ConnectorToolActivationChange,
    ConnectorToolConfigurationMutation,
    ConnectorToolConfigurationMutationResult,
)
from umbod.core.invocation.tools.database_configuration_mutation import DatabaseConnectorToolConfigurationMutationAdapter
from umbod.core.persistence import Database

from .administration import (
    ManagedPortableAdministration,
    PortableRuntimeConflict,
    PortableRuntimeUnavailable,
    PortableToolsNotFound,
)
from .ports import ManagedConnectorNotFound


async def set_tool_activations(
    database: Database,
    administration: ManagedPortableAdministration,
    connector_id: UUID,
    changes: dict[str, Literal["enabled", "disabled"]],
) -> bool:
    try:
        mutation = ConnectorToolConfigurationMutation(
            connector_kind="portable",
            connector_id=portable_permission_id(connector_id),
            activation_changes=tuple(
                ConnectorToolActivationChange(operation_name=name, status=ActivationStatus(status))
                for name, status in changes.items()
            ),
        )
        known_names = await administration.validate_tool_configuration_changes(
            connector_id, frozenset(changes),
            enables_tools="enabled" in changes.values(), changes_policy=False,
        )
        if isinstance(known_names, PortableToolsNotFound):
            return False
        result = await DatabaseConnectorToolConfigurationMutationAdapter(database).apply(mutation)
    except (ManagedConnectorNotFound, PortableRuntimeConflict, PortableRuntimeUnavailable):
        raise
    except Exception:
        raise PortableRuntimeUnavailable() from None
    if not isinstance(result, ConnectorToolConfigurationMutationResult):
        raise PortableRuntimeUnavailable()
    return True
