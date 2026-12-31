from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.permissions.ports import AssignablePermissionCatalog
from .targets import shared_catalog
from umbod.core.agent_tokens import (
    AgentCredentialService,
    CreateAgent,
    PublicMcpAgentIdentity,
    create_agent_credential_service,
)
from umbod.core.credential_expiry import NeverExpires
from umbod.core.groups.models import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import Database


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def admin() -> AdministratorPrincipal:
    return AdministratorPrincipal(memberships=("admins",))


@pytest.fixture
def credentials(database: Database) -> AgentCredentialService:
    return create_agent_credential_service(database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)


@pytest.fixture
def service(database: Database, catalog: AssignablePermissionCatalog) -> ConnectorGrantManagementService:
    return ConnectorGrantManagementService(database, AdministratorAccess("admins"), catalog, registry=DEFAULT_TARGET_REGISTRY)


@pytest_asyncio.fixture
async def catalog(database: Database) -> AssignablePermissionCatalog:
    return await shared_catalog(database)


@pytest_asyncio.fixture
async def identity(
    database: Database, credentials: AgentCredentialService, admin: AdministratorPrincipal
) -> PublicMcpAgentIdentity:
    groups = create_group_management(database)
    lookup = DatabaseGroupInstanceLookup(database)
    memberships = []
    for group_id in ("engineering", "support"):
        await groups.register_group(RegisterGroup(group_id=group_id))
        group = await lookup.find_group_instance(group_id)
        assert group is not None
        memberships.append(group)
    issued = await credentials.create(
        admin,
        CreateAgent(
            display_name="Builder",
            memberships=tuple(memberships),
            expires_at=NeverExpires.NEVER,
        ),
    )
    return await credentials.verify_for_public_mcp(issued.token)
