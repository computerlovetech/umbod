from collections import Counter

from umbod.core.connectors.downstream_mcp.user_catalogue import PersonalNamespace
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.user_catalogue.shared import IndexedCapabilityPermissions
from umbod.core.tool_exposure import ProviderExposure, ProviderExposureMap, resolve_exposure
from umbod.core.user_catalogue import CatalogueConnector, CatalogueSource

CapabilityNameKey = tuple[str, str, str, str]


class CollisionSafeSource:
    def __init__(
        self, source: CatalogueSource, names: dict[CapabilityNameKey, str],
        namespace: PersonalNamespace, blocked: frozenset[CapabilityNameKey],
    ) -> None:
        self._source = source
        self._names = names
        self._namespace = namespace
        self._blocked = blocked

    async def list_connectors(self) -> tuple[CatalogueConnector, ...]:
        connectors: list[CatalogueConnector] = []
        for connector in await self._source.list_connectors():
            capabilities = tuple(
                capability for capability in connector.capabilities
                if self._allows(connector, capability.kind, capability.key)
            )
            if capabilities or connector.ownership == "personal":
                connectors.append(connector.model_copy(update={"capabilities": capabilities}))
        return tuple(connectors)

    def _allows(self, connector: CatalogueConnector, kind: str, key: str) -> bool:
        identity = (connector.kind, connector.connector_id, kind, key)
        if identity in self._blocked:
            return False
        if kind != "tool":
            return True
        name = self._names.get(identity, "")
        return bool(name) and self._namespace.allows(
            name, connector.connector_id, connector.ownership == "personal",
        )


def unavailable_provider_tools(
    names: dict[CapabilityNameKey, str], policies: ProviderExposureMap, permissions: IndexedCapabilityPermissions,
    *, inherited: ProviderExposure, direct_only: set[str],
) -> frozenset[CapabilityNameKey]:
    blocked: set[CapabilityNameKey] = set()
    for identity in names:
        _, connector_id, kind, key = identity
        if kind != "tool":
            continue
        provider_key = f"connector:{connector_id}"
        target = ConnectorCapabilityRef(connector_id, "tool", key)
        granting_groups = frozenset(
            grant.group_id for grant in permissions.inherited if target in grant.capabilities
        )
        exposure = resolve_exposure(
            policies.get(provider_key, inherited), granting_groups,
            direct_only=provider_key in direct_only, override=permissions.exposure.active(provider_key),
        )
        if exposure.mode != "direct":
            blocked.add(identity)
    return frozenset(blocked)


def gateway_tools_unavailable(
    names: dict[CapabilityNameKey, str], namespace: PersonalNamespace,
    personal_ids: frozenset[str],
) -> bool:
    configured = {
        identity: name for identity, name in names.items()
        if identity[2] == "tool"
    }
    return bool(duplicate_names(configured)) or any(
        not namespace.allows(name, identity[1], identity[1] in personal_ids)
        for identity, name in configured.items()
    )


def duplicate_names(names: dict[CapabilityNameKey, str]) -> frozenset[CapabilityNameKey]:
    counts = Counter(
        ("resource" if key[2] == "resource_template" else key[2], name)
        for key, name in names.items()
    )
    return frozenset(
        key for key, name in names.items()
        if counts[("resource" if key[2] == "resource_template" else key[2], name)] > 1
    )
