from base64 import b64encode
from collections import Counter

import pytest
from datetime import UTC, datetime

from tests.umbod.rest.mcp_permissions.assignable_support import (
    AdminPermissionHttp,
    read_assignable_targets,
)
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.activation import ActivationStatus, CapabilityActivationState, CapabilityRef
from umbod.core.activation.stores.schema import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.capabilities import CapabilityKind
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt,
    DiscoveredServerIcon,
    DiscoveredToolWithoutOutputSchema,
    NoAuthConnectorDefinition,
    OAuthConnectorDefinition,
    ToolCatalogSnapshot,
    ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.stores import (
    CONNECTOR_DEFINITION_TABLE,
    TOOL_CATALOG_TABLE,
    ReplaceToolCatalog,
    SaveConnectorDefinition,
)
from umbod.core.connectors.sdk.managed.capabilities import ManagedCapabilities
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.drafts.schema import DRAFT_TABLE, REVISION_TABLE, SHARED_DRAFT_TABLE
from umbod.core.connectors.sdk.installed.schema import INSTALLATIONS
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.schema import MANAGED_ACTIVE_REVISION_TABLE, MANAGED_CONNECTOR_TABLE, MANAGED_INVENTORY_TABLE
from umbod.core.connectors.sdk.source import make_source
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.system_settings.schema import SYSTEM_SETTINGS_TABLE
from umbod.rest.factories import ConnectorApiDependencyFactories


async def seed_shared_capabilities(
    factories: ConnectorApiDependencyFactories,
    connector_id: str,
    keys: tuple[str, ...],
    statuses: tuple[tuple[CapabilityKind, str, ActivationStatus], ...],
    include_prompts: bool,
) -> None:
    definitions = factories.downstream_mcp_definition_store.create()
    await definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
        connector_id=connector_id,
        display_name=connector_id.title(),
        endpoint_url="https://example.invalid/mcp",
    )))
    catalogs = factories.downstream_mcp_catalog_store.create()
    await catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
        connector_id=connector_id,
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        tools=tuple(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id=connector_id, downstream_name=key),
            title=f"Tool {key}", description=key, input_schema={"type": "object"},
        ) for key in keys),
        prompts=tuple(DiscoveredPrompt(
            name=key, title=f"Prompt {key}", description="",
        ) for key in keys) if include_prompts else (),
        server_icons=(DiscoveredServerIcon(src=f"https://example.invalid/{connector_id}.png"),),
    )))
    publishing = await factories.connector_publishing_store.create()
    await publishing.publish_connector(connector_id)
    activation = await factories.capability_activation_store.create()
    await activation.set_statuses(tuple(CapabilityActivationState(
        ref=CapabilityRef(
            connector_kind="downstream_mcp", connector_id=connector_id,
            capability_kind=kind, capability_key=key,
        ),
        activation_status=status,
    ) for kind, key, status in statuses))


async def seed_personal_definitions(
    factories: ConnectorApiDependencyFactories, connector_ids: tuple[str, ...],
) -> None:
    definitions = factories.downstream_mcp_definition_store.create()
    publishing = await factories.connector_publishing_store.create()
    for connector_id in connector_ids:
        await definitions.save(SaveConnectorDefinition(definition=OAuthConnectorDefinition(
            connector_id=connector_id, display_name=connector_id.title(),
            endpoint_url="https://example.invalid/mcp", authorization_mode="personal",
        )))
        await publishing.publish_connector(connector_id)


async def withdraw_personal_publication(
    factories: ConnectorApiDependencyFactories, connector_id: str,
) -> None:
    publishing = await factories.connector_publishing_store.create()
    await publishing.unpublish_connector(connector_id)


def test_empty_assignable_inventory_does_not_read_publication_or_activation(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, _, counts = admin_permission_http

    targets = read_assignable_targets(client, counts)

    assert targets.model_dump() == {"connectors": [], "capabilities": []}
    assert counts.reads == Counter({
        CONNECTOR_DEFINITION_TABLE.name: 1,
        MANAGED_CONNECTOR_TABLE.name: 1,
    })
    assert counts.sessions == 2


def test_personal_targets_without_capabilities_reuse_icon_and_skip_activation_reads(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, factories, counts = admin_permission_http
    connector_ids = ("personal-000", "personal-001")
    client.portal.call(seed_personal_definitions, factories, connector_ids)
    icon_url = "https://example.invalid/personal.png?version=" + "a" * 2100
    catalogs = factories.downstream_mcp_catalog_store.create()
    client.portal.call(catalogs.replace, ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
        connector_id=connector_ids[0],
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        tools=(),
        server_icons=(DiscoveredServerIcon(src=icon_url),),
    )))

    targets = read_assignable_targets(client, counts)

    personal = [
        {
            "connector_id": connector_id, "display_name": connector_id.title(), "icon_url": icon,
            "direct_only": False, "exposure": {"revision": 0, "default_mode": "direct"},
        }
        for connector_id, icon in zip(connector_ids, (icon_url, ""), strict=True)
    ]
    assert targets.model_dump() == {
        "connectors": personal,
        "capabilities": [],
    }
    assert counts.reads == Counter({
        CONNECTOR_DEFINITION_TABLE.name: 1,
        TOOL_CATALOG_TABLE.name: 2,
        PUBLICATION_STATE_TABLE.name: 1,
        MANAGED_CONNECTOR_TABLE.name: 1,
        SYSTEM_SETTINGS_TABLE.name: 1,
    })
    assert counts.sessions == 5

    client.portal.call(withdraw_personal_publication, factories, connector_ids[0])

    withdrawn_targets = read_assignable_targets(client, counts)

    assert withdrawn_targets.model_dump() == {
        "connectors": personal[1:],
        "capabilities": [],
    }
    assert counts.reads[PUBLICATION_STATE_TABLE.name] == 1
    assert counts.reads[CAPABILITY_ACTIVATION_STATE_TABLE.name] == 0


def test_activation_snapshot_distinguishes_capability_kinds_with_the_same_key(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, factories, counts = admin_permission_http
    client.portal.call(seed_shared_capabilities, factories, "shared", ("a", "b", "c"), (
        ("tool", "a", ActivationStatus.ENABLED),
        ("prompt", "a", ActivationStatus.DISABLED),
        ("tool", "b", ActivationStatus.DISABLED),
        ("prompt", "b", ActivationStatus.ENABLED),
        ("prompt", "c", ActivationStatus.ENABLED),
    ), True)

    targets = read_assignable_targets(client, counts)

    assert targets.model_dump() == {
        "connectors": [{
            "connector_id": "shared", "display_name": "Shared",
            "icon_url": "https://example.invalid/shared.png",
            "direct_only": False, "exposure": {"revision": 0, "default_mode": "direct"},
        }],
        "capabilities": [
            {
                "connector_id": "shared", "capability_kind": kind,
                "capability_key": key, "display_name": title, "description": description,
            }
            for kind, key, title, description in (
                ("prompt", "b", "Prompt b", ""),
                ("prompt", "c", "Prompt c", ""),
                ("tool", "a", "Tool a", "a"),
            )
        ],
    }
    assert counts.reads[PUBLICATION_STATE_TABLE.name] == 1
    assert counts.reads[CAPABILITY_ACTIVATION_STATE_TABLE.name] == 1
    assert counts.sessions == 4


def test_shared_connectors_combine_state_reads_and_preserve_sorted_targets(
    admin_permission_http: AdminPermissionHttp,
) -> None:
    client, _, factories, counts = admin_permission_http
    client.portal.call(seed_shared_capabilities, factories, "zulu", ("read", "write"), (
        ("tool", "read", ActivationStatus.DISABLED),
        ("tool", "write", ActivationStatus.ENABLED),
    ), False)
    client.portal.call(seed_shared_capabilities, factories, "alpha", ("write", "read"), (
        ("tool", "read", ActivationStatus.ENABLED),
        ("tool", "write", ActivationStatus.DISABLED),
    ), False)

    targets = read_assignable_targets(client, counts)

    assert targets.model_dump() == {
        "connectors": [
            {
                "connector_id": name, "display_name": name.title(), "icon_url": f"https://example.invalid/{name}.png",
                "direct_only": False, "exposure": {"revision": 0, "default_mode": "direct"},
            }
            for name in ("alpha", "zulu")
        ],
        "capabilities": [
            {
                "connector_id": connector_id, "capability_kind": "tool",
                "capability_key": key, "display_name": f"Tool {key}", "description": key,
            }
            for connector_id, key in (("alpha", "read"), ("zulu", "write"))
        ],
    }
    assert counts.reads == Counter({
        CONNECTOR_DEFINITION_TABLE.name: 1,
        TOOL_CATALOG_TABLE.name: 2,
        PUBLICATION_STATE_TABLE.name: 1,
        CAPABILITY_ACTIVATION_STATE_TABLE.name: 1,
        MANAGED_CONNECTOR_TABLE.name: 1,
        SYSTEM_SETTINGS_TABLE.name: 1,
    })
    assert counts.sessions == 5


@pytest.mark.parametrize("icon", ["", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><path d="M0 0L1 1"/></svg>'])
def test_sdk_tools_are_assignable_without_reading_publication_or_activation(
    admin_permission_http: AdminPermissionHttp, icon: str,
) -> None:
    client, _, factories, counts = admin_permission_http
    database = factories.persistence_runtime.database
    store = DatabaseManagedConnectorStore(database)
    author = DraftAuthor("https://issuer.example", "submitter")
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    source = make_source("greeting", {"icon.svg": icon} if icon else {})
    revision = client.portal.call(drafts.create, AdministratorDraftAuthor(author), source)
    receipt = client.portal.call(store.submit, SdkConnectorSubmission(
        revision,
        "validation-profile",
        InactiveConnectorSnapshot(
            declared_connector_id="greeting", display_name="Greeting", description="Returns a greeting.",
            capability_description="Greet the caller",
            configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
            capabilities=ManagedCapabilities(
                tools=tuple(tool_capabilities(key, key, {}).tools[0] for key in ("hallo_world", "hello_world")),
                prompts=(), resources=(), connection_test="", connection_test_target="",
            ),
            targets=http_inventory(),
        ),
        submitted_by=author,
    ))
    assert isinstance(receipt, ManagedConnectorReceipt)
    permission_id = sdk_permission_id(receipt.connector_id)

    targets = read_assignable_targets(client, counts)

    assert targets.model_dump() == {
        "connectors": [{
            "connector_id": permission_id, "display_name": "Greeting",
            "direct_only": False, "exposure": {"revision": 0, "default_mode": "direct"},
            "icon_url": "data:image/svg+xml;base64," + b64encode(icon.encode()).decode() if icon else "",
        }],
        "capabilities": [
            {
                "connector_id": permission_id, "capability_kind": "tool",
                "capability_key": key, "display_name": label, "description": key,
            }
            for key, label in (("hallo_world", "Hallo world"), ("hello_world", "Hello world"))
        ],
    }
    assert counts.reads == Counter({
        CONNECTOR_DEFINITION_TABLE.name: 1,
        MANAGED_CONNECTOR_TABLE.name: 1, MANAGED_INVENTORY_TABLE.name: 1,
        DRAFT_TABLE.name: 1, SHARED_DRAFT_TABLE.name: 1, INSTALLATIONS.name: 1,
        MANAGED_ACTIVE_REVISION_TABLE.name: 1, REVISION_TABLE.name: 1,
        SYSTEM_SETTINGS_TABLE.name: 1,
    })
