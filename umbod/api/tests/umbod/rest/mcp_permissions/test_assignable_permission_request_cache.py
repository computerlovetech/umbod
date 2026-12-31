from collections import Counter

import pytest

from tests.support.connector_grant_http import connector_grants_path, group_instance_id, patch_connector_grants
from tests.support.explicit_group_grants import register_group_instance
from tests.umbod.rest.mcp_permissions.assignable_support import (
    AdminPermissionHttp,
    assert_shared_targets,
    read_assignable_targets,
)
from tests.umbod.rest.user_catalogue.test_catalogue_query_budget import seed_shared_tools
from umbod.core.activation import ActivationStatus, CapabilityActivationState, CapabilityRef
from umbod.core.activation.stores.schema import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_DEFINITION_TABLE, TOOL_CATALOG_TABLE
from umbod.core.connectors.sdk.managed.schema import MANAGED_CONNECTOR_TABLE
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.schema import GROUP_TABLE
from umbod.core.permissions import AssignablePermissionCatalog
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE, CONNECTOR_PERMISSION_TABLE
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.system_settings.schema import SYSTEM_SETTINGS_TABLE
from umbod.rest.factories import ConnectorApiDependencyFactories


@pytest.fixture
def readers(admin_permission_http: AdminPermissionHttp) -> GroupInstance:
    client, _, factories, _ = admin_permission_http
    return client.portal.call(register_group_instance, factories.persistence_runtime.database, "readers")


@pytest.mark.parametrize("tool_count", [1, 40, 100])
def test_assignable_targets_read_and_session_budgets_do_not_grow_with_shared_tool_count(
    admin_permission_http: AdminPermissionHttp, readers: GroupInstance, tool_count: int,
) -> None:
    client, _, factories, counts = admin_permission_http
    client.portal.call(seed_shared_tools, factories, readers, tool_count)

    targets = read_assignable_targets(client, counts)

    assert_shared_targets(targets, {f"read_{index}" for index in range(tool_count)})
    assert counts.reads == Counter({
        CONNECTOR_DEFINITION_TABLE.name: 1,
        TOOL_CATALOG_TABLE.name: 1,
        PUBLICATION_STATE_TABLE.name: 1,
        CAPABILITY_ACTIVATION_STATE_TABLE.name: 1,
        MANAGED_CONNECTOR_TABLE.name: 1,
        SYSTEM_SETTINGS_TABLE.name: 1,
    })
    assert counts.sessions == 4


async def set_shared_publication(
    factories: ConnectorApiDependencyFactories, published: bool,
) -> None:
    store = await factories.connector_publishing_store.create()
    if published:
        await store.publish_connector("shared")
    else:
        await store.unpublish_connector("shared")


async def disable_shared_tool(factories: ConnectorApiDependencyFactories) -> None:
    store = await factories.capability_activation_store.create()
    await store.set_statuses((CapabilityActivationState(
        ref=CapabilityRef(
            connector_kind="downstream_mcp", connector_id="shared",
            capability_kind="tool", capability_key="read_0",
        ),
        activation_status=ActivationStatus.DISABLED,
    ),))


def test_assignable_targets_observe_publication_withdrawal_and_restoration_next_request(
    admin_permission_http: AdminPermissionHttp, readers: GroupInstance,
) -> None:
    client, _, factories, counts = admin_permission_http
    client.portal.call(seed_shared_tools, factories, readers, 2)
    assert_shared_targets(read_assignable_targets(client, counts), {"read_0", "read_1"})

    client.portal.call(set_shared_publication, factories, False)
    assert_shared_targets(read_assignable_targets(client, counts), set())

    client.portal.call(set_shared_publication, factories, True)
    assert_shared_targets(read_assignable_targets(client, counts), {"read_0", "read_1"})


def test_assignable_targets_observe_disabled_activation_next_request(
    admin_permission_http: AdminPermissionHttp, readers: GroupInstance,
) -> None:
    client, _, factories, counts = admin_permission_http
    client.portal.call(seed_shared_tools, factories, readers, 2)
    assert_shared_targets(read_assignable_targets(client, counts), {"read_0", "read_1"})

    client.portal.call(disable_shared_tool, factories)

    assert_shared_targets(read_assignable_targets(client, counts), {"read_1"})


def test_assignable_targets_observe_replaced_catalogue_next_request(
    admin_permission_http: AdminPermissionHttp, readers: GroupInstance,
) -> None:
    client, _, factories, counts = admin_permission_http
    client.portal.call(seed_shared_tools, factories, readers, 2)
    assert_shared_targets(read_assignable_targets(client, counts), {"read_0", "read_1"})

    client.portal.call(seed_shared_tools, factories, readers, 1)
    assert_shared_targets(read_assignable_targets(client, counts), {"read_0"})

    client.portal.call(seed_shared_tools, factories, readers, 3)
    assert_shared_targets(
        read_assignable_targets(client, counts), {"read_0", "read_1", "read_2"},
    )


def test_permission_mutation_does_not_use_assignable_targets_cached_provider(
    admin_permission_http: AdminPermissionHttp, readers: GroupInstance,
) -> None:
    from umbod.rest.mcp_permissions.assignable_reads import (
        get_assignable_read_state,
        get_prepared_assignable_catalogs,
    )
    from umbod.rest.mcp_permissions.dependencies import get_assignable_permission_catalog

    client, app, factories, counts = admin_permission_http
    client.portal.call(seed_shared_tools, factories, readers, 2)
    assert_shared_targets(read_assignable_targets(client, counts), {"read_0", "read_1"})

    def reject_cached_catalog() -> AssignablePermissionCatalog:
        raise AssertionError("Permission mutations must not use the assignable GET catalog")

    def reject_prepared_reads() -> None:
        raise AssertionError("Group detail and mutations must not prepare assignable reads")

    app.dependency_overrides[get_assignable_permission_catalog] = reject_cached_catalog
    app.dependency_overrides[get_prepared_assignable_catalogs] = reject_prepared_reads
    app.dependency_overrides[get_assignable_read_state] = reject_prepared_reads
    patch_connector_grants(client, "readers", {
        "connectors": [],
        "capabilities": [{
            "connector_id": "shared", "capability_kind": "tool",
            "capability_key": "read_0", "permission_status": "disabled",
        }],
    })

    instance = group_instance_id(client, "readers")
    counts.reset()
    group = client.get(connector_grants_path(instance))
    assert group.status_code == 200, group.text
    assert counts.reads == Counter({
        GROUP_TABLE.name: 1,
        CONNECTOR_PERMISSION_TABLE.name: 1,
        CAPABILITY_PERMISSION_TABLE.name: 1,
    })
    assert counts.sessions == 1
    assert not counts.writes
    assert counts.schema_calls == 0
    assert group.json() == {
        "target": {"kind": "group", "target_id": instance}, "group_id": "readers",
        "connectors": [], "direct": [{
            "connector_id": "shared", "capability_kind": "tool", "capability_key": "read_1",
        }],
    }
