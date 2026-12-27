import sqlite3

from umbod.infrastructure.persistence.migrations.sdk_connectors import SDK_TABLES
from umbod.infrastructure.persistence.sqlite.baseline import CREATE_CAPABILITY_DESCRIPTION_OVERRIDES


def restore_predecessor_tables(connection: sqlite3.Connection) -> None:
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    for old, new in SDK_TABLES.items():
        if new in tables:
            connection.execute(f'ALTER TABLE "{new}" RENAME TO "{old}"')


RESTORE_UNVERSIONED_SCHEMA = "\n".join(
    f'ALTER TABLE "{new}" RENAME TO "{old}";' for old, new in SDK_TABLES.items()
) + f"""
DROP TABLE connector_capability_description_overrides;
{CREATE_CAPABILITY_DESCRIPTION_OVERRIDES};
ALTER TABLE mcp_group_capability_permissions DROP COLUMN grant_id;
DROP TABLE portable_installed_connectors;
DROP TABLE portable_installed_fence;
DROP TABLE administrator_action_reviews;
DROP TABLE data_migrations;
DROP TABLE downstream_mcp_personal_tool_catalogue;
DROP TABLE skill_source_setups;
DROP TABLE messaging_subscription_grants;
DROP INDEX filesystem_nodes_parent_name_idx;
DROP TABLE __umbod_migrations;
"""
