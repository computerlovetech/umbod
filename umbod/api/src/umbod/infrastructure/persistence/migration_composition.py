from umbod.config import PersistenceConfig
from umbod.infrastructure.persistence.migrations.operations import DatabaseMigrations
from umbod.infrastructure.persistence.postgresql.config import (
    PostgreSQLConnectorStoreConfig,
)
from umbod.infrastructure.persistence.settings import SQLiteConnectorStoreConfig


def create_database_migrations(config: PersistenceConfig) -> DatabaseMigrations:
    if isinstance(config, SQLiteConnectorStoreConfig) and config.is_durable:
        from umbod.infrastructure.persistence.sqlite.migration_commands import (
            SQLiteMigrations,
        )

        return SQLiteMigrations(config.sqlite_path)
    if isinstance(config, PostgreSQLConnectorStoreConfig):
        from umbod.infrastructure.persistence.postgresql.migration_commands import (
            PostgreSQLMigrations,
        )

        return PostgreSQLMigrations(config)
    raise ValueError("Database migrations require persistent storage")
