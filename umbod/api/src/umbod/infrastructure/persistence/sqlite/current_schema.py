from aiosqlite import Connection

from umbod.core.administrator.action_reviews.schema import ACTION_REVIEWS
from umbod.core.connectors.sdk.installed.schema import FENCE, INSTALLATIONS
from umbod.core.agent_tokens.schema import AGENT_CREDENTIAL_TABLE
from umbod.core.filesystem.stores.schema import BOUNDARY_TABLE
from umbod.core.messaging.stores.subscription_grants import SUBSCRIPTION_GRANT_TABLE
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.key_value.webhook_records import WEBHOOK_TABLE
from umbod.infrastructure.persistence.schema_preparation import (
    APPLICATION_PERSISTENCE_TABLES,
    validate_application_columns,
)
from umbod.infrastructure.persistence.sqlite.baseline import BaselineIndex
from umbod.infrastructure.persistence.sqlite.schema_validation import (
    validate_non_reusing_key_schema,
)
from umbod.infrastructure.persistence.sqlite.sdk_connectors import validate_description_constraint


async def check_primary_key(
    connection: Connection, table_name: str, expected: tuple[str, ...]
) -> None:
    async with connection.execute(
        "SELECT name FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk",
        (table_name,),
    ) as cursor:
        columns = tuple(row[0] for row in await cursor.fetchall())
    if columns != expected:
        raise PersistenceStartupError(
            f"SQLite {table_name} has an incompatible primary key"
        )


async def validate_current_schema(
    connection: Connection, indexes: tuple[BaselineIndex, ...]
) -> None:
    for table in APPLICATION_PERSISTENCE_TABLES:
        await validate_non_reusing_key_schema(connection, table)
    async with connection.execute(
        "SELECT t.name, c.name FROM sqlite_schema t JOIN pragma_table_info(t.name) c WHERE t.type = 'table'"
    ) as cursor:
        validate_application_columns(
            {(table, column) for table, column in await cursor.fetchall()}
        )
    await validate_description_constraint(connection)
    await validate_indexes(connection, indexes)
    for table in (SUBSCRIPTION_GRANT_TABLE, WEBHOOK_TABLE, BOUNDARY_TABLE, ACTION_REVIEWS, FENCE, INSTALLATIONS, AGENT_CREDENTIAL_TABLE):
        await check_primary_key(
            connection, table.name, tuple(field.name for field in table.key_codec.fields)
        )


async def validate_indexes(connection: Connection, indexes: tuple[BaselineIndex, ...]) -> None:
    for index in indexes:
        async with connection.execute(
            "SELECT c.name, c.desc, c.coll FROM pragma_index_list(?) AS i "
            'JOIN pragma_index_xinfo(i.name) AS c WHERE i.name = ? AND i."unique" = ? '
            "AND NOT i.partial AND c.key ORDER BY c.seqno",
            (index.table, index.name, index.unique),
        ) as cursor:
            columns = tuple(tuple(row) for row in await cursor.fetchall())
        if columns != tuple((name, 0, "BINARY") for name in index.columns):
            raise PersistenceStartupError(
                "SQLite application index is missing or incompatible"
            )
