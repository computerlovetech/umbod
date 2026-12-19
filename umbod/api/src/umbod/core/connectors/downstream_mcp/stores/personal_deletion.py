from hashlib import sha256

from umbod.core.persistence import AllFields, Equals, Query, ReadSession, Unordered

from .personal_oauth_application_schema import PERSONAL_OAUTH_APPLICATION_CONNECTOR_ID, PERSONAL_OAUTH_APPLICATION_TABLE
from .personal_oauth_configuration_schema import PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID, PERSONAL_OAUTH_CONFIGURATION_TABLE
from .personal_oauth_setup_schema import PERSONAL_OAUTH_SETUP_CONNECTOR_ID, PERSONAL_OAUTH_SETUP_TABLE
from .personal_tools_schema import PERSONAL_TOOL_POLICY_CONNECTOR_ID, PERSONAL_TOOL_POLICY_TABLE
from .schema import PERSONAL_CONNECTION_CONNECTOR_ID, PERSONAL_CONNECTION_TABLE


async def personal_deletion_revision(session: ReadSession, connector_id: str) -> str:
    snapshot = sha256()
    for table, field in (
        (PERSONAL_OAUTH_CONFIGURATION_TABLE, PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID),
        (PERSONAL_OAUTH_APPLICATION_TABLE, PERSONAL_OAUTH_APPLICATION_CONNECTOR_ID),
        (PERSONAL_OAUTH_SETUP_TABLE, PERSONAL_OAUTH_SETUP_CONNECTOR_ID),
        (PERSONAL_TOOL_POLICY_TABLE, PERSONAL_TOOL_POLICY_CONNECTOR_ID),
        (PERSONAL_CONNECTION_TABLE, PERSONAL_CONNECTION_CONNECTOR_ID),
    ):
        rows = await session.find_many(table, Query(Equals(field, connector_id), AllFields(), Unordered()))
        snapshot.update(table.name.encode())
        for digest in sorted(sha256(row.model_dump_json().encode()).digest() for row in rows):
            snapshot.update(digest)
    return snapshot.hexdigest()
