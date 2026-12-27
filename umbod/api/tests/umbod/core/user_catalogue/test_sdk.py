from uuid import UUID, uuid4

import pytest

from tests.support.sdk_inventory import tool_capabilities
from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.runtime import ConnectorCapabilityPermission, ConnectorGrants
from umbod.core.user_catalogue.sdk import SdkCatalogueSource


def _descriptor(connector_id: UUID, operation: str) -> SdkCapabilityDescriptor:
    tool, = tool_capabilities(operation, operation, {"type": "object"}).entries
    return SdkCapabilityDescriptor(connector_id, "greeter", "Greeter", tool, "Greeting operations", False, uuid4())


@pytest.mark.asyncio
async def test_only_explicitly_granted_tools_are_grouped_even_with_stale_connector_grants() -> None:
    granted, other = uuid4(), uuid4()
    identity = sdk_permission_id(granted)
    descriptors = (_descriptor(granted, "hello"), _descriptor(granted, "new"), _descriptor(other, "hello"))
    grants = ConnectorGrants(
        frozenset({identity, sdk_permission_id(other)}),
        frozenset({ConnectorCapabilityPermission(identity, "tool", "hello")}),
    )
    connector, = await SdkCatalogueSource(descriptors, grants).list_connectors()
    assert connector.connector_id == identity
    assert connector.display_name == "Greeter"
    assert connector.capability_description == "Greeting operations"
    assert tuple((tool.key, tool.name) for tool in connector.capabilities) == (("hello", "Hello"),)
