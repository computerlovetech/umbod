from typing import Literal
from uuid import UUID

from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.tool_exposure import ExposureDefaults
from umbod.core.administrator.connector_configuration.models import SetCapabilityActivation
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.identity.portable import portable_permission_id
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
        inventory = await administration.validate_tool_configuration_changes(
            connector_id, frozenset(changes),
            enables_tools="enabled" in changes.values(), changes_policy=False,
        )
        if isinstance(inventory, PortableToolsNotFound):
            return False
        descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
        result = await CapabilityMutation(database, descriptions, ExposureDefaults()).apply(
            ConnectorCapabilityDescriptionKey(kind="portable", connector_id=portable_permission_id(connector_id)),
            tuple(
                SetCapabilityActivation(
                    operation="set_capability_activation", capability_kind="tool",
                    capability_key=name, activation_status=status,
                )
                for name, status in changes.items()
            ),
            publish_tool_events=True,
        )
    except (ManagedConnectorNotFound, PortableRuntimeConflict, PortableRuntimeUnavailable):
        raise
    except Exception:
        raise PortableRuntimeUnavailable() from None
    if result is not None:
        raise PortableRuntimeUnavailable()
    return True
