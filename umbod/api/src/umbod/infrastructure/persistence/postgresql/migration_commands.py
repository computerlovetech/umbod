from psycopg import Error

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations import (
    MigrationStatus,
    Revision,
    migration_status,
)
from umbod.infrastructure.persistence.postgresql.config import (
    PostgreSQLConnectorStoreConfig,
)
from umbod.infrastructure.persistence.postgresql.factories import (
    create_postgresql_pool,
    open_postgresql_database,
)
from umbod.infrastructure.persistence.postgresql.migrations import (
    PostgreSQLMigrationHistory,
)
from umbod.infrastructure.persistence.postgresql.schema_preparation import (
    POSTGRESQL_REVISIONS,
    migrate_postgresql_schema,
)


class PostgreSQLMigrations:
    def __init__(self, config: PostgreSQLConnectorStoreConfig) -> None:
        self._config = config

    async def status(self) -> MigrationStatus:
        schema = self._config.schema
        try:
            async with create_postgresql_pool(
                self._config.dsn.get_secret_value()
            ) as pool:
                await pool.wait(timeout=5.0)
                async with pool.connection() as connection, connection.transaction():
                    await connection.execute(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                    )
                    cursor = await connection.execute(
                        "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s",
                        (schema,),
                    )
                    if not await cursor.fetchone():
                        raise PersistenceStartupError(
                            "PostgreSQL schema does not exist"
                        )
                    return await migration_status(
                        PostgreSQLMigrationHistory(connection, schema),
                        POSTGRESQL_REVISIONS,
                    )
        except Error:
            raise PersistenceStartupError(
                "Cannot read PostgreSQL migration history"
            ) from None

    async def apply(self) -> tuple[Revision, ...]:
        schema = self._config.schema
        try:
            async with open_postgresql_database(
                self._config.dsn.get_secret_value(), schema=schema
            ) as database:
                return await migrate_postgresql_schema(database, schema)
        except Error:
            raise PersistenceStartupError(
                "Cannot migrate PostgreSQL database"
            ) from None
