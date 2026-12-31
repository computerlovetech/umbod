import sqlite3

from umbod.infrastructure.persistence.migrations.sdk_connectors import SDK_TABLES
from umbod.infrastructure.persistence.sqlite.baseline import CREATE_CAPABILITY_DESCRIPTION_OVERRIDES, V1_TABLES


def restore_predecessor_tables(connection: sqlite3.Connection) -> None:
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    for old, new in SDK_TABLES.items():
        if new in tables:
            connection.execute(f'ALTER TABLE "{new}" RENAME TO "{old}"')


_SKILL_GRANTS = next(ddl for ddl in V1_TABLES if '"skill_group_grants"' in ddl)


RESTORE_UNVERSIONED_SCHEMA = "\n".join(
    f'ALTER TABLE "{new}" RENAME TO "{old}";' for old, new in SDK_TABLES.items()
) + f"""
{_SKILL_GRANTS};
INSERT INTO skill_group_grants (source_id, skill_name, group_instance_id)
SELECT json_extract(resource_key, '$.source_id'), json_extract(resource_key, '$.name'), target_id
FROM explicit_grants WHERE target_kind = 'group' AND resource_kind = 'skill' AND action = 'use';
DROP TABLE explicit_grants;
DROP TABLE mcp_capability_grants;
DROP TABLE mcp_capability_grant_revisions;
ALTER TABLE agent_credentials ADD COLUMN group_instance_id TEXT NOT NULL DEFAULT '';
UPDATE agent_credentials SET
    group_instance_id = json_extract(metadata, '$.memberships[0].instance_id'),
    metadata = json_set(json_remove(metadata, '$.memberships', '$.revision'),
                        '$.group_id', json_extract(metadata, '$.memberships[0].group_id'));
DROP TABLE connector_capability_description_overrides;
{CREATE_CAPABILITY_DESCRIPTION_OVERRIDES};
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
