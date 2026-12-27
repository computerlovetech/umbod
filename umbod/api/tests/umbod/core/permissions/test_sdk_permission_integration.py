from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.domain import (
    AssignableCapabilityPermissionTarget,
    AssignableConnectorPermissionTarget,
    AssignablePermissionTargets,
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    GroupPermissionSet,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.management import GroupPermissionManagementService
from umbod.core.permissions.notifier import NoopPermissionChangeNotifier
from umbod.core.permissions.sdk import SdkPermissionCatalog
from umbod.core.permissions.ports import GroupPermissionStore
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.store import ConnectorPublishingStore


@dataclass(frozen=True)
class SdkPermissions:
    catalog: SdkPermissionCatalog
    management: GroupPermissionManagementService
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
        store = await create_group_permission_store(database)
        management = GroupPermissionManagementService(store, catalog, NoopPermissionChangeNotifier())
        await create_group_management(database).register_group(RegisterGroup(group_id="greetings"))
        yield SdkPermissions(catalog, management, store, await create_connector_publishing_store(database), receipt, revision)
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
    management = sdk_permissions.management

    result = await management.update_group_permissions(UpdateGroupPermissionsRequest(
        group_id="greetings",
        connectors=(),
        capabilities=(CapabilityPermissionUpdate(tool, "enabled"),),
    ))

    assert result.status == "applied"
    grants = await sdk_permissions.store.list_group_permissions("greetings")
    assert (grants.connector_ids, grants.capabilities) == ((), (tool,))
    assert not await sdk_permissions.publishing.is_published(str(sdk_permissions.receipt.connector_id))
    assert not await sdk_permissions.publishing.is_published(permission_id)


@pytest.mark.asyncio
async def test_managed_wildcard_rejects_mixed_creation_before_group_registration(
    sdk_permissions: SdkPermissions,
) -> None:
    identity = sdk_permissions.permission_id
    request = permission_grants("new", (identity,), (ConnectorCapabilityRef(identity, "tool", "hallo_world"),))
    store = sdk_permissions.store

    result = await sdk_permissions.management.update_group_permissions(request)

    assert result.status == "rejected"
    with pytest.raises(ManagedConnectorNotFound):
        await store.update_group_permissions(request)
    assert await store.list_group_permissions("new") == GroupPermissionSet("new", (), ())
    assert "new" not in {group.group_id for group in await store.list_group_identifiers()}


@pytest.mark.asyncio
async def test_stale_inventory_cannot_grant_a_retained_key(sdk_permissions: SdkPermissions) -> None:
    store = sdk_permissions.store
    identity = sdk_permissions.permission_id
    request = permission_grants("greetings", (), (ConnectorCapabilityRef(identity, "tool", "hallo_world"),))
    current = await store.grant_targets(ConnectorPermissionPatch(request.connectors, request.capabilities))
    assert set(current.managed_revisions) == {identity}
    stale = replace(current, managed_revisions={identity: "0" * 64})
    assert not await store.write_validated_group_permissions(request, stale)
    assert (await store.list_group_permissions("greetings")).capabilities == ()


@pytest.mark.asyncio
async def test_staged_sdk_grant_can_be_revoked(sdk_permissions: SdkPermissions) -> None:
    tool = ConnectorCapabilityRef(sdk_permissions.permission_id, "tool", "hallo_world")
    management = sdk_permissions.management
    await management.update_group_permissions(permission_grants("greetings", (), (tool,)))
    assert (await sdk_permissions.store.list_group_permissions("greetings")).capabilities == (tool,)

    await management.update_group_permissions(UpdateGroupPermissionsRequest(
        "greetings", (), (CapabilityPermissionUpdate(tool, "disabled"),),
    ))

    assert (await sdk_permissions.store.list_group_permissions("greetings")).capabilities == ()


@pytest.mark.parametrize(("capability_kind", "key"), [("tool", "Hallo_world"), ("tool", "draft_only"), ("prompt", "hallo_world")])
@pytest.mark.asyncio
async def test_sdk_grant_requires_an_exact_known_tool_key(
    sdk_permissions: SdkPermissions, capability_kind: CapabilityKind, key: str,
) -> None:
    tool = ConnectorCapabilityRef(sdk_permissions.permission_id, capability_kind, key)
    management = sdk_permissions.management

    result = await management.update_group_permissions(UpdateGroupPermissionsRequest(
        "greetings", (), (CapabilityPermissionUpdate(tool, "enabled"),),
    ))

    assert result.status == "rejected"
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
