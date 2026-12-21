RESTORE_UNVERSIONED_SCHEMA = """
DROP TABLE administrator_action_reviews;
DROP TABLE data_migrations;
DROP TABLE downstream_mcp_personal_tool_catalogue;
DROP TABLE skill_source_setups;
DROP TABLE messaging_subscription_grants;
DROP INDEX filesystem_nodes_parent_name_idx;
DROP TABLE __umbod_migrations;
"""
