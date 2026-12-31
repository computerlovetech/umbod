from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent, create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SharedNamespaceView
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.models import GrantTarget
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import Database


ACCESS = AdministratorAccess("admins")
ADMIN = AdministratorPrincipal(memberships=("admins",))
ISSUER = "https://issuer.example"


async def issue_target(database: Database, *memberships: GroupInstance) -> GrantTarget:
    issued = await create_agent_credential_service(database, ACCESS, registry=DEFAULT_TARGET_REGISTRY).create(
        ADMIN, CreateAgent(display_name="Bot", memberships=memberships, expires_at=NeverExpires.NEVER),
    )
    return GrantTarget(kind="agent", target_id=issued.metadata.agent_id)


async def shared_namespace(database: Database, name: str, *groups: NamespaceAccessChange) -> SharedNamespaceView:
    view = await DatabaseNamespaceRegistry(database).create(
        CreateSharedNamespace(name=name, description="Team files", access_changes=list(groups)), ISSUER,
    )
    assert isinstance(view, SharedNamespaceView)
    return view
