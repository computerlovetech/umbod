from umbod.core.agent_tokens import AgentCredentialService, create_agent_credential_service
from umbod.rest.dependencies import AdministratorAccessDependency, ReadyDatabaseDependency
from umbod.rest.mcp_permissions.dependencies import TargetRegistryDependency


def get_agent_token_service(
    database: ReadyDatabaseDependency,
    access: AdministratorAccessDependency,
    registry: TargetRegistryDependency,
) -> AgentCredentialService:
    return create_agent_credential_service(database, access, registry=registry)
