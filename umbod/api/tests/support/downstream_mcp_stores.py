from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores, create_downstream_mcp_stores
from umbod.core.persistence import Database


async def create_downstream_mcp_stores_for_test(credential_secret: str, database: Database) -> DownstreamMcpStores:
    return await create_downstream_mcp_stores(
        AuthenticatedTextCipher(credential_secret), database,
        oauth_application_encryption_available=bool(credential_secret.strip()),
    )
