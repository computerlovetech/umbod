from umbod.core.capabilities import CapabilityAvailability, CapabilityIdentity, NormalizedCapability
from umbod.core.capabilities.catalog import CapabilityCatalog
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionKey,
    ConnectorCapabilityDescriptionOverrideStore,
    OverriddenCapabilityDescription,
)
from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.permissions.domain import ConnectorCapabilityRef, GroupPermissionSet
from umbod.core.permissions.ports import GroupPermissionLookup
from umbod.core.permissions.runtime import ConnectorCapabilityPermission, ConnectorGrants
from umbod.core.system_settings.target_exposure import NO_TARGET_EXPOSURE, TargetExposure

from .models import CatalogueCapability, CatalogueConnector, CatalogueToolCapability


class ExplicitCapabilityPermissions:
    def __init__(self, permissions: GroupPermissionLookup, groups: tuple[str, ...]) -> None:
        self._permissions = permissions
        self._groups = groups

    async def allows(self, identity: CapabilityIdentity) -> bool:
        target = ConnectorCapabilityRef(
            identity.connector_id, identity.capability_kind, identity.capability_key,
        )
        for group in self._groups:
            if target in (await self._permissions.list_group_permissions(group)).capabilities:
                return True
        return False


class IndexedCapabilityPermissions:
    def __init__(
        self, grants: ConnectorGrants, inherited: tuple[GroupPermissionSet, ...], exposure: TargetExposure,
    ) -> None:
        self.grants = grants
        self.inherited = inherited
        self.exposure = exposure

    @classmethod
    async def capture(
        cls, permissions: GroupPermissionLookup, groups: tuple[str, ...],
    ) -> "IndexedCapabilityPermissions":
        inherited = tuple([
            await permissions.list_group_permissions(group) for group in dict.fromkeys(groups)
        ])
        return cls(ConnectorGrants.from_groups(inherited), inherited, NO_TARGET_EXPOSURE)

    @classmethod
    async def from_snapshot(
        cls, permissions: GroupPermissionLookup, snapshot: ConnectorGrantSnapshot,
    ) -> "IndexedCapabilityPermissions":
        personal = ConnectorGrants.from_groups([
            await permissions.list_group_permissions(group.group_id) for group in snapshot.memberships
        ])
        capabilities = frozenset(
            ConnectorCapabilityPermission(ref.connector_id, ref.capability_kind, ref.capability_key)
            for ref in snapshot.capabilities
        )
        return cls(
            ConnectorGrants(personal.connector_ids, capabilities), snapshot.inherited, snapshot.target_exposure,
        )

    async def allows(self, identity: CapabilityIdentity) -> bool:
        return ConnectorCapabilityPermission(
            identity.connector_id, identity.capability_kind, identity.capability_key,
        ) in self.grants.capabilities


class SharedCatalogueSource:
    def __init__(
        self, catalog: CapabilityCatalog, availability: CapabilityAvailability,
        descriptions: ConnectorCapabilityDescriptionOverrideStore,
    ) -> None:
        self._catalog = catalog
        self._availability = availability
        self._descriptions = descriptions

    async def list_connectors(self) -> tuple[CatalogueConnector, ...]:
        connectors: dict[tuple[str, str], CatalogueConnector] = {}
        for capability in await self._catalog.list_capabilities():
            identity = capability.identity
            if not await self._availability.is_available(identity):
                continue
            key = (identity.connector_kind, identity.connector_id)
            summary = CatalogueToolCapability(
                kind="tool", key=identity.capability_key,
                name=capability.title, description=capability.description,
                input_schema=capability.input_schema, output_schema=capability.output_schema,
            ) if identity.capability_kind == "tool" else CatalogueCapability(
                kind=identity.capability_kind, key=identity.capability_key,
                name=capability.title, description=capability.description,
            )
            if key not in connectors:
                connectors[key] = await self._connector(capability)
            current = connectors[key]
            connectors[key] = current.model_copy(update={"capabilities": current.capabilities + (summary,)})
        return tuple(
            connector.model_copy(update={"capabilities": tuple(sorted(
                connector.capabilities, key=lambda item: (item.kind, item.key),
            ))})
            for connector in connectors.values()
        )

    async def _connector(self, capability: NormalizedCapability) -> CatalogueConnector:
        identity = capability.identity
        override = await self._descriptions.get(ConnectorCapabilityDescriptionKey(
            kind=identity.connector_kind, connector_id=identity.connector_id,
        ))
        description = (
            override.description if isinstance(override, OverriddenCapabilityDescription)
            else capability.connector_capability_description
        )
        return CatalogueConnector(
            connector_id=identity.connector_id, kind=identity.connector_kind,
            display_name=capability.connector_display_name,
            icon_url=capability.connector_icon_url,
            capability_description=description, ownership="shared", capabilities=(),
        )
