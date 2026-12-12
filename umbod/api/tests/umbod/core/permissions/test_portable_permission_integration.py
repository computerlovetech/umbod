from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.connectors.native.models import ConnectorMetadata
from umbod.core.connectors.openapi.management.models import OpenApiConnector
from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, PortableConnectorDrafts
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, PortableConnectorSubmission
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.identity.portable import portable_permission_id
from umbod.core.permissions.domain import (
    AssignableCapabilityPermissionTarget,
    AssignableConnectorPermissionTarget,
    AssignablePermissionTargets,
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.management import GroupPermissionManagementService
from umbod.core.permissions.notifier import NoopPermissionChangeNotifier
from umbod.core.permissions.portable import PortablePermissionCatalog
from umbod.core.permissions.ports import GroupPermissionStore
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.store import ConnectorPublishingStore
from umbod.proxies import Model


@dataclass(frozen=True)
class PortablePermissions:
    catalog: PortablePermissionCatalog
    management: GroupPermissionManagementService
    store: GroupPermissionStore
    publishing: ConnectorPublishingStore
    receipt: ManagedConnectorReceipt
    revision: DraftReceipt

    @property
    def permission_id(self) -> str:
        return portable_permission_id(self.receipt.connector_id)


@pytest_asyncio.fixture
async def portable_permissions() -> AsyncIterator[PortablePermissions]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        author = DraftAuthor("https://issuer.example", "submitter")
        drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
        revision = await drafts.create(AdministratorDraftAuthor(author), "greeting")
        receipt = await DatabaseManagedConnectorStore(database).submit(PortableConnectorSubmission(
            revision=revision,
            profile_id="validation-profile",
            snapshot=InactiveConnectorSnapshot(
                declared_connector_id="greeting", display_name="Greeting", description="Returns a greeting.",
                capability_description="Greet the caller",
                configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
                tools=(PortableToolDescription(operation_name="hallo_world", description="Greet", input_schema={}),),
            ),
            submitted_by=author,
        ))
        assert isinstance(receipt, ManagedConnectorReceipt)
        catalog = PortablePermissionCatalog(DatabaseManagedConnectorCatalogStore(database))
        store = await create_group_permission_store(database)
        management = GroupPermissionManagementService(store, catalog, NoopPermissionChangeNotifier())
        await create_group_management(database).register_group(RegisterGroup(group_id="greetings"))
        yield PortablePermissions(catalog, management, store, await create_connector_publishing_store(database), receipt, revision)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_inactive_submission_is_an_admin_permission_target(portable_permissions: PortablePermissions) -> None:
    permission_id = portable_permissions.permission_id
    assert await portable_permissions.catalog.list_assignable_targets() == AssignablePermissionTargets(
        (AssignableConnectorPermissionTarget(permission_id, "Greeting"),),
        (AssignableCapabilityPermissionTarget(
            permission_id, "tool", "hallo_world", "hallo_world",
            description="Greet", read_only_hint="unknown",
        ),),
    )


@pytest.mark.asyncio
async def test_portable_grants_round_trip_without_publishing(portable_permissions: PortablePermissions) -> None:
    permission_id = portable_permissions.permission_id
    tool = ConnectorCapabilityRef(permission_id, "tool", "hallo_world")
    management = portable_permissions.management

    result = await management.update_group_permissions(UpdateGroupPermissionsRequest(
        group_id="greetings",
        connectors=(ConnectorPermissionUpdate(permission_id, "enabled"),),
        capabilities=(CapabilityPermissionUpdate(tool, "enabled"),),
    ))

    assert result.status == "applied"
    grants = await portable_permissions.store.list_group_permissions("greetings")
    assert (grants.connector_ids, grants.capabilities) == ((permission_id,), (tool,))
    assert not await portable_permissions.publishing.is_published(str(portable_permissions.receipt.connector_id))
    assert not await portable_permissions.publishing.is_published(permission_id)


@pytest.mark.asyncio
async def test_staged_portable_grant_can_be_revoked(portable_permissions: PortablePermissions) -> None:
    tool = ConnectorCapabilityRef(portable_permissions.permission_id, "tool", "hallo_world")
    management = portable_permissions.management
    await management.update_group_permissions(permission_grants("greetings", (), (tool,)))
    assert (await portable_permissions.store.list_group_permissions("greetings")).capabilities == (tool,)

    await management.update_group_permissions(UpdateGroupPermissionsRequest(
        "greetings", (), (CapabilityPermissionUpdate(tool, "disabled"),),
    ))

    assert (await portable_permissions.store.list_group_permissions("greetings")).capabilities == ()


@pytest.mark.parametrize(("capability_kind", "key"), [("tool", "Hallo_world"), ("tool", "draft_only"), ("prompt", "hallo_world")])
@pytest.mark.asyncio
async def test_portable_grant_requires_an_exact_known_tool_key(
    portable_permissions: PortablePermissions, capability_kind: CapabilityKind, key: str,
) -> None:
    tool = ConnectorCapabilityRef(portable_permissions.permission_id, capability_kind, key)
    management = portable_permissions.management

    result = await management.update_group_permissions(UpdateGroupPermissionsRequest(
        "greetings", (), (CapabilityPermissionUpdate(tool, "enabled"),),
    ))

    assert result.status == "rejected"
    assert (await portable_permissions.store.list_group_permissions("greetings")).capabilities == ()


@pytest.mark.asyncio
async def test_draft_identity_and_unqualified_ids_are_not_portable_targets(portable_permissions: PortablePermissions) -> None:
    catalog = portable_permissions.catalog
    assert not await catalog.has_connector(portable_permission_id(portable_permissions.revision.draft_id))
    assert not await catalog.has_connector(str(portable_permissions.receipt.connector_id))
    assert not await catalog.has_connector("greeting")


@pytest.mark.parametrize(("connector_model", "identity_field", "metadata"), [
    (ConnectorMetadata, "id", {
        "display_name": "Greeting", "description": "Greeting", "capability_description": "Greet a user",
        "extension": {"source": "built-in"},
    }),
    (OpenApiConnector, "connector_id", {
        "display_name": "Greeting", "tool_name_prefix": "greeting", "capability_description": "Greet a user",
        "created_at": "time", "updated_at": "time",
    }),
    (NoAuthConnectorDefinition, "connector_id", {
        "display_name": "Greeting", "endpoint_url": "https://greeting.example.invalid/mcp",
    }),
])
def test_other_connector_kinds_cannot_claim_portable_grant_identities(
    connector_model: type[Model], identity_field: str, metadata: dict[str, object],
) -> None:
    assert getattr(connector_model.model_validate({**metadata, identity_field: "portable:legacy"}), identity_field) == "portable:legacy"
    with pytest.raises(ValidationError, match="reserved portable permissions namespace"):
        connector_model.model_validate({**metadata, identity_field: portable_permission_id(uuid4())})
