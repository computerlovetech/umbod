import pytest

from umbod.core.capabilities import (
    AbsentCapabilityOutputSchema,
    CapabilityIdentity,
    InMemoryCapabilityCatalog,
    NormalizedCapability,
    UnrestrictedCapabilityActivation,
    UnrestrictedCapabilityPublication,
    UnrestrictedCapabilityReadiness,
)
from umbod.core.permissions import (
    AssignableCapabilityPermissionTarget,
    AssignableConnectorPermissionTarget,
    AssignablePermissionCatalog,
    AssignablePermissionTargets,
    CapabilityPermissionCatalog,
    CompositeConnectorToolPermissionCatalog,
    ConnectorCapabilityRef,
)


class FixedCatalog:

    def __init__(self, targets: AssignablePermissionTargets) -> None:
        self._targets = targets

    async def has_connector(self, connector_id: str) -> bool:
        return any((target.connector_id == connector_id for target in self._targets.connectors))

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool:
        return any(
            (
                target.connector_id == capability.connector_id
                and target.capability_kind == capability.capability_kind
                and target.capability_key == capability.capability_key
            )
            for target in self._targets.capabilities
        )

    async def list_assignable_targets(self) -> AssignablePermissionTargets:
        return self._targets


def _tool(connector: str, key: str, label: str) -> NormalizedCapability:
    return NormalizedCapability(
        identity=CapabilityIdentity(
            connector_kind="downstream_mcp", connector_id=connector,
            capability_kind="tool", capability_key=key,
        ),
        title=label or key,
        description=label or key,
        description_is_fallback=not label,
        connector_display_name=connector.title(),
        input_schema={},
        output_schema=AbsentCapabilityOutputSchema(),
    )


def _catalog(*tools: NormalizedCapability) -> AssignablePermissionCatalog:
    return CapabilityPermissionCatalog(
        InMemoryCapabilityCatalog(tools),
        "downstream_mcp",
        UnrestrictedCapabilityPublication(),
        UnrestrictedCapabilityActivation(),
        UnrestrictedCapabilityReadiness(),
        validate_connector_availability=False,
        validate_tool_availability=False,
        include_connector_without_tools=False,
    )


@pytest.mark.asyncio
async def test_catalog_scopes_overlapping_tool_names_by_connector() -> None:
    catalog = _catalog(_tool("alpha", "listItems", "List alpha"), _tool("beta", "listItems", "List beta"))

    assert await catalog.has_capability(ConnectorCapabilityRef("alpha", "tool", "listItems"))
    assert await catalog.has_capability(ConnectorCapabilityRef("beta", "tool", "listItems"))
    assert not await catalog.has_capability(ConnectorCapabilityRef("other", "tool", "listItems"))
    assert len((await catalog.list_assignable_targets()).tools) == 2


@pytest.mark.asyncio
async def test_catalog_returns_ordered_targets_without_exposing_fallback_descriptions() -> None:
    catalog = _catalog(
        _tool("zeta", "beta", ""), _tool("zeta", "alpha", "Alpha summary"),
        _tool("alpha", "same", "Same summary"),
    )

    assert await catalog.list_assignable_targets() == AssignablePermissionTargets(
        connectors=(
            AssignableConnectorPermissionTarget("alpha", "Alpha"),
            AssignableConnectorPermissionTarget("zeta", "Zeta"),
        ),
        capabilities=(
            AssignableCapabilityPermissionTarget(
                "alpha", "tool", "same", "Same summary", description="Same summary",
            ),
            AssignableCapabilityPermissionTarget(
                "zeta", "tool", "alpha", "Alpha summary", description="Alpha summary",
            ),
            AssignableCapabilityPermissionTarget("zeta", "tool", "beta", "beta", description=""),
        ),
    )


@pytest.mark.asyncio
async def test_composite_catalog_merges_non_conflicting_catalogs_in_deterministic_order() -> None:
    first: AssignablePermissionCatalog = FixedCatalog(AssignablePermissionTargets(connectors=(AssignableConnectorPermissionTarget('zeta', 'Zeta'),), capabilities=(AssignableCapabilityPermissionTarget('zeta', 'tool', 'read', 'Read'),)))
    second: AssignablePermissionCatalog = FixedCatalog(AssignablePermissionTargets(connectors=(AssignableConnectorPermissionTarget('alpha', 'Alpha'),), capabilities=(AssignableCapabilityPermissionTarget('alpha', 'tool', 'write', 'Write'),)))
    targets = await CompositeConnectorToolPermissionCatalog((first, second)).list_assignable_targets()
    assert tuple((target.connector_id for target in targets.connectors)) == ('alpha', 'zeta')
    assert tuple(((target.connector_id, target.capability_key) for target in targets.tools)) == (('alpha', 'write'), ('zeta', 'read'))

@pytest.mark.asyncio
async def test_composite_catalog_keeps_merging_duplicate_capabilities_with_matching_labels() -> None:
    first = AssignableCapabilityPermissionTarget("shared", "tool", "read", "Read")
    second = AssignableCapabilityPermissionTarget(
        "shared", "tool", "read", "Read", description="Read the record.", read_only_hint=True,
    )
    catalog = CompositeConnectorToolPermissionCatalog((
        FixedCatalog(AssignablePermissionTargets((), (first,))),
        FixedCatalog(AssignablePermissionTargets((), (second,))),
    ))

    assert (await catalog.list_assignable_targets()).capabilities == (second,)


@pytest.mark.parametrize('identity', ['connector', 'tool'])
@pytest.mark.asyncio
async def test_composite_catalog_rejects_conflicting_duplicate_identities(identity: str) -> None:
    connector_name = 'Different' if identity == 'connector' else 'Shared'
    tool_name = 'Different' if identity == 'tool' else 'Shared tool'
    first: AssignablePermissionCatalog = FixedCatalog(AssignablePermissionTargets(connectors=(AssignableConnectorPermissionTarget('shared', 'Shared'),), capabilities=(AssignableCapabilityPermissionTarget('shared', 'tool', 'read', 'Shared tool'),)))
    second: AssignablePermissionCatalog = FixedCatalog(AssignablePermissionTargets(connectors=(AssignableConnectorPermissionTarget('shared', connector_name),), capabilities=(AssignableCapabilityPermissionTarget('shared', 'tool', 'read', tool_name),)))
    with pytest.raises(ValueError, match=f'Duplicate {identity if identity == "connector" else "capability"}'):
        await CompositeConnectorToolPermissionCatalog((first, second)).list_assignable_targets()
