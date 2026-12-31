import asyncio
from datetime import UTC, datetime
from typing import cast

import pytest
import pytest_asyncio

from tests.support.connector_permissions import patch_group_permissions
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.support.sdk_revision_application import (
    BASELINE_SOURCE, RevisionApplyScenario, RevisionTestRuntime, mixed_revision, prepare_apply_scenario,
)
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.administrator.access import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import AgentCredentialService, PublicMcpAgentIdentity, UpdateAgent
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredToolWithoutOutputSchema, OAuthConnectorDefinition, ToolCatalogSnapshot, ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.stores import ReplaceToolCatalog, SaveConnectorDefinition
from umbod.core.group_grants.models import GrantTarget, GroupGrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetNotFound, TargetPolicy
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef, ConnectorPermissionPatch, GroupExposureUpdate
from umbod.core.permissions.factories import create_existing_group_permission_patcher
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.permissions.notifier import NoopPermissionChangeNotifier
from umbod.core.permissions.ports import AssignablePermissionCatalog
from umbod.core.permissions.target_exposure import (
    ExposureGroup, ExposureOperation, ExposureOverride, ExposureProvider, InvalidTargetExposure,
    TargetExposureConflict, TargetExposureManagementService, TargetExposureSnapshot,
)
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.tool_exposure import ExposureDefaults, ExposureMode

from .service_target import ServiceAdapter, service_registry
from .targets import PROMPT, SHARED, TOOL, target_for

pytestmark = pytest.mark.asyncio
_KEY = "connector:shared"
_CHOICE = ExposureOverride(_KEY, "deferred")
_ACCESS = AdministratorAccess("admins")


@pytest.fixture
def exposure(database: Database) -> TargetExposureManagementService:
    return TargetExposureManagementService(database, _ACCESS, ExposureDefaults(), registry=DEFAULT_TARGET_REGISTRY)


@pytest_asyncio.fixture
async def granted(
    service: ConnectorGrantManagementService, admin: AdministratorPrincipal, identity: PublicMcpAgentIdentity,
) -> GrantTarget:
    target = target_for(identity)
    await service.replace(admin, target, 0, (TOOL, PROMPT))
    return target


async def test_exact_group_votes_and_direct_grants_are_operation_specific(
    database: Database, catalog: AssignablePermissionCatalog, service: ConnectorGrantManagementService,
    admin: AdministratorPrincipal, identity: PublicMcpAgentIdentity,
) -> None:
    target = target_for(identity)
    refs = tuple(ConnectorCapabilityRef("shared", "tool", key) for key in ("x", "y", "z"))
    stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", database)
    await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
        connector_id="shared", discovered_at=datetime.now(UTC),
        tools=tuple(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="shared", downstream_name=ref.capability_key),
            title="Read", description="Read", input_schema={"type": "object"},
        ) for ref in refs),
    )))
    activation = await create_capability_activation_store(database)
    for ref in refs:
        await activation.set_status(
            CapabilityRef("downstream_mcp", "shared", "tool", ref.capability_key), ActivationStatus.ENABLED,
        )
    grants = await service.replace(admin, target, 0, refs[1:])
    first, second = sorted(grants.memberships, key=lambda group: group.group_id)
    for group, tools in ((first, refs[:2]), (second, refs[1:2])):
        updates = tuple(CapabilityPermissionUpdate(ref, "enabled") for ref in tools)
        await patch_group_permissions(database, group, ConnectorPermissionPatch((), updates))
    patcher = create_existing_group_permission_patcher(database, catalog, NoopPermissionChangeNotifier())
    await patcher.patch_existing_group(first, ConnectorPermissionPatch(
        (), (), (GroupExposureUpdate("shared", 0, "deferred"),),
    ))
    exposure = TargetExposureManagementService(database, _ACCESS, ExposureDefaults("code_mode"), registry=DEFAULT_TARGET_REGISTRY)
    initial = await exposure.read(admin, target)
    a = ExposureGroup(first.group_id, first.instance_id, "deferred", False)
    b = ExposureGroup(second.group_id, second.instance_id, "code_mode", True)
    assert initial.providers[0].operations[1] == ExposureOperation("y", True, (a, b), "deferred", "groups")
    await patcher.patch_existing_group(second, ConnectorPermissionPatch(
        (), (), (GroupExposureUpdate("shared", 1, "direct"),),
    ))
    with pytest.raises(TargetExposureConflict):
        await exposure.replace(admin, target, expected_etag=initial.etag, enabled=True, overrides=())
    current = await exposure.read(admin, target)
    direct = ExposureGroup(second.group_id, second.instance_id, "direct", False)
    assert current.providers[0].operations == (
        ExposureOperation("x", False, (a,), "deferred", "groups"),
        ExposureOperation("y", True, (a, direct), "direct", "groups"),
        ExposureOperation("z", True, (), "code_mode", "default"),
    )


async def test_staged_choice_and_mandatory_direct_are_distinct_from_direct_default(
    database: Database, exposure: TargetExposureManagementService, granted: GrantTarget,
    admin: AdministratorPrincipal,
) -> None:
    original = await exposure.read(admin, granted)
    assert original.requires_opt_in and not original.enabled
    assert not original.providers[0].direct_only
    staged = await exposure.replace(admin, granted, expected_etag=original.etag, enabled=False, overrides=(_CHOICE,))
    assert staged.overrides == (_CHOICE,)
    assert staged.providers[0].operations == (ExposureOperation("read", True, (), "direct", "default"),)
    active = await exposure.replace(admin, granted, expected_etag=staged.etag, enabled=True, overrides=(_CHOICE,))
    assert active.providers[0].operations == (ExposureOperation("read", True, (), "deferred", "target"),)
    restricted = TargetExposureManagementService(database, _ACCESS, ExposureDefaults("code_mode", frozenset({"shared"})), registry=DEFAULT_TARGET_REGISTRY)
    enforced = await restricted.read(admin, granted)
    assert enforced.providers == (ExposureProvider(
        _KEY, "Shared", True, True, "code_mode", (ExposureOperation("read", True, (), "direct", "enforced_direct"),),
    ),)
    assert await restricted.replace(
        admin, granted, expected_etag=enforced.etag, enabled=True, overrides=enforced.overrides,
    ) == enforced
    with pytest.raises(InvalidTargetExposure, match="Direct tools required"):
        await restricted.replace(
            admin, granted, expected_etag=enforced.etag, enabled=True, overrides=(ExposureOverride(_KEY, "code_mode"),),
        )
    cleared = await restricted.replace(admin, granted, expected_etag=enforced.etag, enabled=True, overrides=())
    assert cleared.overrides == ()


@pytest.mark.parametrize("reason", ["personal", "unpublished", "disabled", "revoked"])
async def test_suspended_choice_is_redacted_and_reset_only(
    database: Database, exposure: TargetExposureManagementService, granted: GrantTarget, admin: AdministratorPrincipal,
    service: ConnectorGrantManagementService, reason: str,
) -> None:
    initial = await exposure.read(admin, granted)
    saved = await exposure.replace(admin, granted, expected_etag=initial.etag, enabled=True, overrides=(_CHOICE,))
    if reason == "personal":
        stores = await create_downstream_mcp_stores_for_test("permissions-test-secret", database)
        await stores.definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
            connector_id="shared", display_name="Private", endpoint_url=SHARED.endpoint_url, authorization_mode="personal",
        )))
    elif reason == "unpublished":
        await (await create_connector_publishing_store(database)).unpublish_connector("shared")
    elif reason == "disabled":
        await (await create_capability_activation_store(database)).set_status(
            CapabilityRef("downstream_mcp", "shared", "tool", "read"), ActivationStatus.DISABLED,
        )
    else:
        await service.replace(admin, granted, 1, (PROMPT,))
    with pytest.raises(TargetExposureConflict):
        await exposure.replace(admin, granted, expected_etag=saved.etag, enabled=False, overrides=())
    suspended = await exposure.read(admin, granted)
    assert suspended.providers == (ExposureProvider(_KEY, _KEY, False, False, "direct", ()),)
    assert await exposure.replace(
        admin, granted, expected_etag=suspended.etag, enabled=True, overrides=(_CHOICE,),
    ) == suspended
    with pytest.raises(InvalidTargetExposure, match="Unavailable provider"):
        await exposure.replace(
            admin, granted, expected_etag=suspended.etag, enabled=False, overrides=(ExposureOverride(_KEY, "direct"),),
        )
    cleared = await exposure.replace(admin, granted, expected_etag=suspended.etag, enabled=True, overrides=())
    assert cleared.enabled and not cleared.providers and not cleared.overrides


@pytest.mark.parametrize("invalid", [
    _CHOICE,
    ExposureOverride("internal:filesystem", "direct"),
    ExposureOverride("connector:*", "direct"),
    ExposureOverride("connector:sdk:invalid", "direct"),
    ExposureOverride("connector:missing", "direct"),
    ExposureOverride(_KEY, cast(ExposureMode, "inherit")),
])
async def test_invalid_replacement_does_not_change_gate_or_settings(
    exposure: TargetExposureManagementService, granted: GrantTarget, admin: AdministratorPrincipal, invalid: ExposureOverride,
) -> None:
    initial = await exposure.read(admin, granted)
    with pytest.raises(InvalidTargetExposure):
        await exposure.replace(admin, granted, expected_etag=initial.etag, enabled=True, overrides=(_CHOICE, invalid))
    assert await exposure.read(admin, granted) == initial


async def test_administrator_required_before_lookup_or_replacement(
    exposure: TargetExposureManagementService, granted: GrantTarget, admin: AdministratorPrincipal,
) -> None:
    other = AdministratorPrincipal(memberships=("support",))
    initial = await exposure.read(admin, granted)
    with pytest.raises(AdministratorAccessDenied):
        await exposure.read(other, granted)
    with pytest.raises(AdministratorAccessDenied):
        await exposure.replace(other, granted, expected_etag=initial.etag, enabled=True, overrides=(_CHOICE,))
    assert await exposure.read(admin, granted) == initial


async def test_concurrent_replacements_only_commit_one_choice(
    exposure: TargetExposureManagementService, granted: GrantTarget, admin: AdministratorPrincipal,
) -> None:
    initial = await exposure.read(admin, granted)
    outcomes = await asyncio.gather(*(
        exposure.replace(admin, granted, expected_etag=initial.etag, enabled=True, overrides=(item,))
        for item in (_CHOICE, ExposureOverride(_KEY, "code_mode"))
    ), return_exceptions=True)
    assert sum(isinstance(item, TargetExposureConflict) for item in outcomes) == 1
    winner, = (item for item in outcomes if isinstance(item, TargetExposureSnapshot))
    assert await exposure.read(admin, granted) == winner


async def test_same_visible_routes_do_not_mask_stale_membership_or_revision(
    exposure: TargetExposureManagementService, granted: GrantTarget, admin: AdministratorPrincipal,
    service: ConnectorGrantManagementService, credentials: AgentCredentialService,
) -> None:
    before = await exposure.read(admin, granted)
    await service.replace(admin, granted, 1, (TOOL, PROMPT))
    changed = await exposure.read(admin, granted)
    await credentials.update(admin, UpdateAgent(
        agent_id=granted.target_id, display_name="Builder", memberships=(), expected_revision=1,
    ))
    current = await exposure.read(admin, granted)
    assert before.providers == changed.providers == current.providers
    assert len({before.etag, changed.etag, current.etag}) == 3
    with pytest.raises(TargetExposureConflict):
        await exposure.replace(admin, granted, expected_etag=changed.etag, enabled=True, overrides=(_CHOICE, _CHOICE))
    assert await exposure.read(admin, granted) == current


async def test_registered_kind_with_colliding_id_has_independent_gate_choices_and_cleanup(
    database: Database, catalog: AssignablePermissionCatalog, admin: AdministratorPrincipal,
    granted: GrantTarget, exposure: TargetExposureManagementService,
) -> None:
    adapter = ServiceAdapter()
    adapter.policy = TargetPolicy(
        administration="replacement", domains=frozenset({"connectors", "tool_exposure"}), opt_in=frozenset({"tool_exposure"}),
    )
    registry = service_registry(adapter)
    target = await adapter.create(database, granted.target_id, ())
    with pytest.raises(GrantTargetNotFound):
        await exposure.read(admin, target)
    service = ConnectorGrantManagementService(database, _ACCESS, catalog, registry=registry)
    await service.replace(admin, target, 0, (TOOL,))
    managed = TargetExposureManagementService(database, _ACCESS, ExposureDefaults(), registry=registry)
    other = await managed.read(admin, target)
    agent = await managed.read(admin, granted)
    saved, isolated = await asyncio.gather(
        managed.replace(admin, target, expected_etag=other.etag, enabled=True, overrides=(_CHOICE,)),
        managed.replace(admin, granted, expected_etag=agent.etag, enabled=False, overrides=(ExposureOverride(_KEY, "code_mode"),)),
    )
    assert saved.providers[0].operations[0].mode == "deferred"
    assert await managed.read(admin, target) == saved
    await adapter.remove(database, target, registry)
    await adapter.create(database, granted.target_id, ())
    recreated = await managed.read(admin, target)
    assert not recreated.enabled and not recreated.overrides
    assert await exposure.read(admin, granted) == isolated
    group = (await service.read(admin, granted)).memberships[0]
    with pytest.raises(GrantTargetNotFound):
        await managed.read(admin, GroupGrantTarget(kind="group", instance_id=group.instance_id))


async def test_only_active_pinned_sdk_tools_are_editable(
    database: Database, service: ConnectorGrantManagementService, admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity, exposure: TargetExposureManagementService,
) -> None:
    scenario = RevisionApplyScenario(database, RevisionTestRuntime())
    receipt, _, _ = await prepare_apply_scenario(scenario)
    permission_id = sdk_permission_id(receipt.connector_id)
    target = target_for(identity)
    await service.replace(admin, target, 0, tuple(
        ConnectorCapabilityRef(permission_id, "tool", key) for key in ("greet", "disabled")
    ))
    initial = await exposure.read(admin, target)
    provider, = initial.providers
    assert provider.provider_key == f"connector:{permission_id}"
    assert provider.operations == (ExposureOperation("greet", True, (), "direct", "default"),)
    saved = await exposure.replace(
        admin, target, expected_etag=initial.etag, enabled=True,
        overrides=(ExposureOverride(provider.provider_key, "code_mode"),),
    )
    assert saved.providers[0].operations[0].mode == "code_mode"
    await (await create_connector_publishing_store(database)).unpublish_connector(permission_id)
    assert not (await exposure.read(admin, target)).providers[0].available
    await (await create_connector_publishing_store(database)).publish_connector(permission_id)
    restored = await exposure.read(admin, target)
    assert restored.providers == saved.providers
    assert restored.etag != saved.etag


async def test_upload_on_a_different_sdk_tool_mandates_direct_for_the_provider(
    database: Database, service: ConnectorGrantManagementService, admin: AdministratorPrincipal,
    identity: PublicMcpAgentIdentity,
) -> None:
    runtime = RevisionTestRuntime()
    runtime.manifests[BASELINE_SOURCE] = mixed_revision(runtime.manifests[BASELINE_SOURCE])
    receipt, _, _ = await prepare_apply_scenario(RevisionApplyScenario(database, runtime))
    permission_id = sdk_permission_id(receipt.connector_id)
    target = target_for(identity)
    await service.replace(admin, target, 0, (ConnectorCapabilityRef(permission_id, "tool", "greet"),))
    exposure = TargetExposureManagementService(database, _ACCESS, ExposureDefaults("deferred"), registry=DEFAULT_TARGET_REGISTRY)
    current = await exposure.read(admin, target)
    provider, = current.providers
    assert provider.default_mode == "deferred" and provider.direct_only
    assert provider.operations == (ExposureOperation("greet", True, (), "direct", "enforced_direct"),)
    with pytest.raises(InvalidTargetExposure, match="Direct tools required"):
        await exposure.replace(
            admin, target, expected_etag=current.etag, enabled=True,
            overrides=(ExposureOverride(provider.provider_key, "code_mode"),),
        )
