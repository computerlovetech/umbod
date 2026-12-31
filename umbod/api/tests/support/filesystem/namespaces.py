from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.authorization import VerifiedIdentityResolver
from umbod.core.filesystem.browsing import NodeSummary, summary
from umbod.core.filesystem.models import NodeId
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SaveSharedNamespace
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.filesystem.namespaces.models import NamespaceLevel
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import Database
from umbod.infrastructure import create_filesystem_homes, create_filesystem_namespace_management, create_namespace_driver


async def namespace_access(database: Database, group_id: str, access: NamespaceLevel) -> NamespaceAccessChange:
    group = await DatabaseGroupInstanceLookup(database).find_group_instance(group_id)
    assert group is not None
    return NamespaceAccessChange(**group.model_dump(), access=access)


async def personal_directory(database: Database, caller: CallerSnapshot) -> NodeSummary:
    return await create_filesystem_homes(database=database, resolver=VerifiedIdentityResolver()).get_or_provision(caller)


async def shared_directory(database: Database) -> NodeSummary:
    team = await register_group_instance(database, "team")
    view = await create_filesystem_namespace_management(database=database, issuer="issuer").create(
        CreateSharedNamespace(name="Shared", access_changes=[NamespaceAccessChange(**team.model_dump(), access="read_write")]),
    )
    return summary(await create_namespace_driver(database=database).get_node(view.root_node_id))


async def set_shared_access(database: Database, node_id: NodeId, writable: bool, discoverable: bool) -> None:
    management = create_filesystem_namespace_management(database=database, issuer="issuer")
    view = next(view for view in await management.list() if view.root_node_id == node_id)
    access = ("read_write" if writable else "read") if discoverable else "none"
    change = await namespace_access(database, "team", access)
    await management.save(view.id, SaveSharedNamespace(name=view.name, access_changes=[change], expected_revision=view.revision))
