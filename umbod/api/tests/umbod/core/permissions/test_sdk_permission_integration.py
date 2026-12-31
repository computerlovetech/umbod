from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.group_grants import AgentGrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database, DeleteQuery, Equals, TransactionMode
from umbod.core.connectors.sdk.managed.schema import MANAGED_INVENTORY_TABLE, MANAGED_INVENTORY_CONNECTOR_ID
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.groups import GroupInstance
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.domain import (
    AssignableCapabilityPermissionTarget,
    AssignableConnectorPermissionTarget,
    AssignablePermissionTargets,
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    GroupPermissionSet,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionUpdate,
)
from umbod.core.permissions.factories import create_existing_group_permission_patcher, create_group_permission_store
from umbod.core.permissions.management import ConnectorGrantManagementService, InvalidGrant
from umbod.core.permissions.notifier import NoopPermissionChangeNotifier
from umbod.core.permissions.sdk import SdkPermissionCatalog
from umbod.core.permissions.ports import ExistingGroupPermissionPatcher, GroupPermissionStore
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.store import ConnectorPublishingStore


@dataclass(frozen=True)
class SdkPermissions:
    database: Database
    catalog: SdkPermissionCatalog
    group: GroupInstance
    patcher: ExistingGroupPermissionPatcher
    store: GroupPermissionStore
    publishing: ConnectorPublishingStore
    receipt: ManagedConnectorReceipt
    revision: DraftReceipt

    @property
    def permission_id(self) -> str:
        return sdk_permission_id(self.receipt.connector_id)


@pytest_asyncio.fixture
async def sdk_permissions() -> AsyncIterator[SdkPermissions]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        author = DraftAuthor("https://issuer.example", "submitter")
        drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        revision = await drafts.create(AdministratorDraftAuthor(author), "greeting")
        receipt = await DatabaseManagedConnectorStore(database).submit(SdkConnectorSubmission(
            revision=revision,
            profile_id="validation-profile",
            snapshot=InactiveConnectorSnapshot(
                declared_connector_id="greeting", display_name="Greeting", description="Returns a greeting.",
                capability_description="Greet the caller",
                configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
                capabilities=tool_capabilities("hallo_world", "Greet", {}),
                targets=http_inventory(),
            ),
            submitted_by=author,
        ))
        assert isinstance(receipt, ManagedConnectorReceipt)
        catalog = SdkPermissionCatalog(DatabaseManagedConnectorCatalogStore(database))
        group = await register_group_instance(database, "greetings")
        patcher = create_existing_group_permission_patcher(database, catalog, NoopPermissionChangeNotifier())
        yield SdkPermissions(
            database, catalog, group, patcher, await create_group_permission_store(database),
            await create_connector_publishing_store(database), receipt, revision,
        )
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_inactive_submission_is_an_admin_permission_target(sdk_permissions: SdkPermissions) -> None:
    permission_id = sdk_permissions.permission_id
    assert await sdk_permissions.catalog.list_assignable_targets() == AssignablePermissionTargets(
        (AssignableConnectorPermissionTarget(permission_id, "Greeting"),),
        (AssignableCapabilityPermissionTarget(
            permission_id, "tool", "hallo_world", "Hallo world",
            description="Greet", read_only_hint="unknown",
        ),),
    )


@pytest.mark.asyncio
async def test_sdk_grants_round_trip_without_publishing(sdk_permissions: SdkPermissions) -> None:
    permission_id = sdk_permissions.permission_id
    tool = ConnectorCapabilityRef(permission_id, "tool", "hallo_world")
    patch = ConnectorPermissionPatch((), (CapabilityPermissionUpdate(tool, "enabled"),))
    assert await sdk_permissions.patcher.patch_existing_group(sdk_permissions.group, patch) == "applied"
    grants = await sdk_permissions.store.list_group_permissions("greetings")
    assert (grants.connector_ids, grants.capabilities) == ((), (tool,))
    assert not await sdk_permissions.publishing.is_published(str(sdk_permissions.receipt.connector_id))
    assert not await sdk_permissions.publishing.is_published(permission_id)


@pytest.mark.asyncio
async def test_managed_wildcard_rejects_mixed_batch(sdk_permissions: SdkPermissions) -> None:
    identity = sdk_permissions.permission_id
    tool = ConnectorCapabilityRef(identity, "tool", "hallo_world")
    patch = ConnectorPermissionPatch(
        (ConnectorPermissionUpdate(identity, "enabled"),), (CapabilityPermissionUpdate(tool, "enabled"),),
    )

    result = await sdk_permissions.patcher.patch_existing_group(sdk_permissions.group, patch)

    assert result == ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND
    assert await sdk_permissions.store.list_group_permissions("greetings") == GroupPermissionSet("greetings", (), ())


@pytest.mark.asyncio
async def test_stale_inventory_cannot_grant_a_retained_key(sdk_permissions: SdkPermissions) -> None:
    store = sdk_permissions.store
    identity = sdk_permissions.permission_id
    tool = ConnectorCapabilityRef(identity, "tool", "hallo_world")
    patch = ConnectorPermissionPatch((), (CapabilityPermissionUpdate(tool, "enabled"),))
    current = await store.grant_targets(patch)
    assert set(current.managed_revisions) == {identity}
    stale = replace(current, managed_revisions={identity: "0" * 64})
    result = await store.write_existing_group_permissions(sdk_permissions.group, patch, stale)
    assert result == ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
    assert (await store.list_group_permissions("greetings")).capabilities == ()


@pytest.mark.asyncio
async def test_agent_save_cannot_commit_after_sdk_inventory_changes(sdk_permissions: SdkPermissions) -> None:
    database = sdk_permissions.database
    principal = AdministratorPrincipal(memberships=("admins",))
    access = AdministratorAccess("admins")
    agent = await create_agent_credential_service(database, access, registry=DEFAULT_TARGET_REGISTRY).create(
        principal, CreateAgent(display_name="Bot", memberships=(), expires_at=NeverExpires.NEVER)
    )
    target = AgentGrantTarget(kind="agent", agent_id=agent.metadata.agent_id)
    tool = ConnectorCapabilityRef(sdk_permissions.permission_id, "tool", "hallo_world")
    service = ConnectorGrantManagementService(database, access, sdk_permissions.catalog, registry=DEFAULT_TARGET_REGISTRY)
    initial = await service.replace(principal, target, 0, (tool,))
    assert initial.direct == (tool,)
    cleared = await service.replace(principal, target, 1, ())

    class ChangingInventory(SdkPermissionCatalog):
        async def list_assignable_targets(self) -> AssignablePermissionTargets:
            targets = await super().list_assignable_targets()
            async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                await session.delete(
                    MANAGED_INVENTORY_TABLE,
                    DeleteQuery(Equals(MANAGED_INVENTORY_CONNECTOR_ID, str(sdk_permissions.receipt.connector_id))),
                )
            return targets

    racing = ConnectorGrantManagementService(
        database, access, ChangingInventory(DatabaseManagedConnectorCatalogStore(database)),
        registry=DEFAULT_TARGET_REGISTRY,
    )
    with pytest.raises(InvalidGrant, match="inventory changed"):
        await racing.replace(principal, target, 2, (tool,))
    assert await service.read(principal, target) == cleared


@pytest.mark.asyncio
async def test_staged_sdk_grant_can_be_revoked(sdk_permissions: SdkPermissions) -> None:
    tool = ConnectorCapabilityRef(sdk_permissions.permission_id, "tool", "hallo_world")
    patcher = sdk_permissions.patcher
    grant = ConnectorPermissionPatch((), (CapabilityPermissionUpdate(tool, "enabled"),))
    revoke = ConnectorPermissionPatch((), (CapabilityPermissionUpdate(tool, "disabled"),))
    assert await patcher.patch_existing_group(sdk_permissions.group, grant) == "applied"
    assert (await sdk_permissions.store.list_group_permissions("greetings")).capabilities == (tool,)

    assert await patcher.patch_existing_group(sdk_permissions.group, revoke) == "applied"

    assert (await sdk_permissions.store.list_group_permissions("greetings")).capabilities == ()


@pytest.mark.parametrize(("capability_kind", "key"), [("tool", "Hallo_world"), ("tool", "draft_only"), ("prompt", "hallo_world")])
@pytest.mark.asyncio
async def test_sdk_grant_requires_an_exact_known_tool_key(
    sdk_permissions: SdkPermissions, capability_kind: CapabilityKind, key: str,
) -> None:
    tool = ConnectorCapabilityRef(sdk_permissions.permission_id, capability_kind, key)
    patch = ConnectorPermissionPatch((), (CapabilityPermissionUpdate(tool, "enabled"),))

    result = await sdk_permissions.patcher.patch_existing_group(sdk_permissions.group, patch)

    assert result == ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND
    assert (await sdk_permissions.store.list_group_permissions("greetings")).capabilities == ()


@pytest.mark.asyncio
async def test_draft_identity_and_unqualified_ids_are_not_sdk_targets(sdk_permissions: SdkPermissions) -> None:
    catalog = sdk_permissions.catalog
    assert not await catalog.has_connector(sdk_permission_id(sdk_permissions.revision.draft_id))
    assert not await catalog.has_connector(str(sdk_permissions.receipt.connector_id))
    assert not await catalog.has_connector("greeting")


def test_downstream_cannot_claim_sdk_grant_identities() -> None:
    metadata = {"display_name": "Greeting", "endpoint_url": "https://greeting.example.invalid/mcp"}
    definition = NoAuthConnectorDefinition.model_validate({**metadata, "connector_id": "sdk:legacy"})
    assert definition.connector_id == "sdk:legacy"
    with pytest.raises(ValidationError, match="reserved SDK permissions namespace"):
        NoAuthConnectorDefinition.model_validate({**metadata, "connector_id": sdk_permission_id(uuid4())})
