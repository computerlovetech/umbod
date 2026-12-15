from dataclasses import dataclass


CREATE_GROUPS = 'CREATE TABLE IF NOT EXISTS "mcp_permission_groups" ("group_id" TEXT NOT NULL, "label" TEXT NOT NULL, "description" TEXT NOT NULL, "revision" INTEGER NOT NULL, "instance_id" TEXT NOT NULL, PRIMARY KEY ("group_id"))'
CREATE_CAPABILITY_DESCRIPTION_OVERRIDES = """CREATE TABLE IF NOT EXISTS connector_capability_description_overrides (
    connector_id TEXT PRIMARY KEY NOT NULL,
    connector_kind TEXT NOT NULL CHECK (connector_kind IN ('native', 'downstream_mcp', 'portable')),
    state TEXT NOT NULL CHECK (state IN ('system', 'overridden')),
    description TEXT,
    revision INTEGER NOT NULL CHECK (revision > 0),
    CHECK ((state = 'system' AND description IS NULL) OR (state = 'overridden' AND description IS NOT NULL AND length(trim(description)) BETWEEN 1 AND 300))
)"""

V1_TABLES: tuple[str, ...] = (
    'CREATE TABLE IF NOT EXISTS "filesystem_nodes" ("node_id" TEXT NOT NULL, "parent_id" TEXT NOT NULL, "name" TEXT NOT NULL, "revision" INTEGER NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("node_id"))',
    'CREATE TABLE IF NOT EXISTS "filesystem_ownership" ("node_id" TEXT NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("node_id"))',
    'CREATE TABLE IF NOT EXISTS "filesystem_grants" ("node_id" TEXT NOT NULL, "principal_type" TEXT NOT NULL, "issuer" TEXT NOT NULL, "principal_id" TEXT NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("node_id", "principal_type", "issuer", "principal_id"))',
    'CREATE TABLE IF NOT EXISTS "filesystem_uploads" ("upload_id" TEXT NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("upload_id"))',
    'CREATE TABLE IF NOT EXISTS "filesystem_homes" ("issuer" TEXT NOT NULL, "user_id" TEXT NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("issuer", "user_id"))',
    'CREATE TABLE IF NOT EXISTS "filesystem_namespaces" ("namespace_id" TEXT NOT NULL, "root_node_id" TEXT NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("namespace_id"))',
    'CREATE TABLE IF NOT EXISTS "connector_configuration_generations" ("connector_id" TEXT NOT NULL, "generation" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "connector_configurations" ("connector_id" TEXT NOT NULL, "ciphertext" TEXT NOT NULL, "updated_at" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "connector_publication_states" ("connector_id" TEXT NOT NULL, "published" INTEGER NOT NULL, "previously_published" INTEGER NOT NULL, "revision" INTEGER NOT NULL, "updated_at" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "capability_activation_states" ("connector_kind" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "capability_kind" TEXT NOT NULL, "capability_key" TEXT NOT NULL, "status" TEXT NOT NULL, "updated_at" TEXT NOT NULL, PRIMARY KEY ("connector_kind", "connector_id", "capability_kind", "capability_key"))',
    'CREATE TABLE IF NOT EXISTS "connector_invocation_policies" ("connector_kind" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "operation_name" TEXT NOT NULL, "mode" TEXT NOT NULL, "revision" INTEGER NOT NULL, PRIMARY KEY ("connector_kind", "connector_id", "operation_name"))',
    'CREATE TABLE IF NOT EXISTS "connector_approval_nonces" ("nonce" TEXT NOT NULL, "expires_at" INTEGER NOT NULL, PRIMARY KEY ("nonce"))',
    CREATE_GROUPS,
    'CREATE TABLE IF NOT EXISTS "mcp_permission_group_instance_reservations" ("instance_id" TEXT NOT NULL, PRIMARY KEY ("instance_id"))',
    'CREATE TABLE IF NOT EXISTS "explicit_group_grants" ("group_instance_id" TEXT NOT NULL, "resource_kind" TEXT NOT NULL, "resource_key" TEXT NOT NULL, "action" TEXT NOT NULL, PRIMARY KEY ("group_instance_id", "resource_kind", "resource_key", "action"))',
    'CREATE TABLE IF NOT EXISTS "identity_directory_users" ("key" TEXT NOT NULL, "issuer" TEXT NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("key"))',
    'CREATE TABLE IF NOT EXISTS "identity_directory_groups" ("key" TEXT NOT NULL, "issuer" TEXT NOT NULL, "claim" TEXT NOT NULL, "payload" TEXT NOT NULL, PRIMARY KEY ("key"))',
    'CREATE TABLE IF NOT EXISTS "personal_access_tokens" ("token_id" TEXT NOT NULL, "issuer" TEXT NOT NULL, "subject" TEXT NOT NULL, "metadata" TEXT NOT NULL, "digest" TEXT NOT NULL, PRIMARY KEY ("token_id"))',
    'CREATE TABLE IF NOT EXISTS "telemetry_install_claims" ("digest" TEXT NOT NULL, "owner" TEXT NOT NULL, "harness" TEXT NOT NULL, "logs_endpoint" TEXT NOT NULL, "expires_at" TEXT NOT NULL, PRIMARY KEY ("digest"))',
    'CREATE TABLE IF NOT EXISTS "personal_usage_events" ("event_id" TEXT NOT NULL, "owner_id" TEXT NOT NULL, "day" INTEGER NOT NULL, "otel_json" TEXT NOT NULL, PRIMARY KEY ("event_id"))',
    'CREATE TABLE IF NOT EXISTS "personal_usage_daily" ("owner_id" TEXT NOT NULL, "day" INTEGER NOT NULL, "kind" TEXT NOT NULL, "outcome" TEXT NOT NULL, "count" INTEGER NOT NULL, PRIMARY KEY ("owner_id", "day", "kind", "outcome"))',
    'CREATE TABLE IF NOT EXISTS "personal_usage_tool_daily" ("owner_id" TEXT NOT NULL, "day" INTEGER NOT NULL, "tool_id" TEXT NOT NULL, "tool_name" TEXT NOT NULL, "connector_name" TEXT NOT NULL, "count" INTEGER NOT NULL, PRIMARY KEY ("owner_id", "day", "tool_id"))',
    'CREATE TABLE IF NOT EXISTS "agent_behaviour_configuration" ("singleton" INTEGER NOT NULL, "configuration" TEXT NOT NULL, PRIMARY KEY ("singleton"))',
    'CREATE TABLE IF NOT EXISTS "agent_behaviour_reports" ("report_id" TEXT NOT NULL, "expires_at" INTEGER NOT NULL, "report" TEXT NOT NULL, PRIMARY KEY ("report_id"))',
    'CREATE TABLE IF NOT EXISTS "agent_behaviour_report_index" ("report_id" TEXT NOT NULL, "expires_at" INTEGER NOT NULL, "listing" TEXT NOT NULL, PRIMARY KEY ("report_id"))',
    'CREATE TABLE IF NOT EXISTS "agent_behaviour_receipts" ("key_hash" TEXT NOT NULL, "request_hash" TEXT NOT NULL, "report_id" TEXT NOT NULL, "received_at" TEXT NOT NULL, "expires_at" INTEGER NOT NULL, "deleted" INTEGER NOT NULL, PRIMARY KEY ("key_hash"))',
    'CREATE TABLE IF NOT EXISTS "agent_credentials" ("agent_id" TEXT NOT NULL, "metadata" TEXT NOT NULL, "group_instance_id" TEXT NOT NULL, "digest" TEXT NOT NULL, "removed" INTEGER NOT NULL, PRIMARY KEY ("agent_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_connector_drafts" ("draft_id" TEXT NOT NULL, "issuer" TEXT NOT NULL, "subject" TEXT NOT NULL, "head_revision_id" TEXT NOT NULL, PRIMARY KEY ("draft_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_connector_revisions" ("draft_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "source" TEXT NOT NULL, "source_sha256" TEXT NOT NULL, PRIMARY KEY ("draft_id", "revision_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_connector_shared_drafts" ("draft_id" TEXT NOT NULL, PRIMARY KEY ("draft_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_connector_revision_actors" ("draft_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "issuer" TEXT NOT NULL, "subject" TEXT NOT NULL, PRIMARY KEY ("draft_id", "revision_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_connector_revision_validations" ("draft_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "status" TEXT NOT NULL, "profile_id" TEXT NOT NULL, "issuer" TEXT NOT NULL, "subject" TEXT NOT NULL, PRIMARY KEY ("draft_id", "revision_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_configuration_generations" ("connector_id" TEXT NOT NULL, "generation" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_http_binding_generations" ("connector_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "target_id" TEXT NOT NULL, "generation" TEXT NOT NULL, PRIMARY KEY ("connector_id", "revision_id", "target_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_active_revisions" ("connector_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "source_sha256" TEXT NOT NULL, "profile_id" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_configuration_rejections" ("connector_id" TEXT NOT NULL, "generation" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_connectors" ("draft_id" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "source_sha256" TEXT NOT NULL, "profile_id" TEXT NOT NULL, "status" TEXT NOT NULL, "declared_connector_id" TEXT NOT NULL, "display_name" TEXT NOT NULL, "description" TEXT NOT NULL, "configuration_schema_json" TEXT NOT NULL, PRIMARY KEY ("draft_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_submission_actors" ("draft_id" TEXT NOT NULL, "issuer" TEXT NOT NULL, "subject" TEXT NOT NULL, PRIMARY KEY ("draft_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_capability_descriptions" ("connector_id" TEXT NOT NULL, "description" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_configurations" ("connector_id" TEXT NOT NULL, "configuration" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_http_targets" ("connector_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "target_id" TEXT NOT NULL, "description" TEXT NOT NULL, PRIMARY KEY ("connector_id", "revision_id", "target_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_http_authentication" ("connector_id" TEXT NOT NULL, "revision_id" TEXT NOT NULL, "target_id" TEXT NOT NULL, "origin" TEXT NOT NULL, "authentication_type" TEXT NOT NULL, "encrypted_bearer_token" TEXT NOT NULL, "version" TEXT NOT NULL, PRIMARY KEY ("connector_id", "revision_id", "target_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_readiness" ("connector_id" TEXT NOT NULL, "generation" TEXT NOT NULL, "ready" INTEGER NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_managed_tool_catalogs" ("connector_id" TEXT NOT NULL, "tool_keys" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "native_connector_setups" ("setup_id" TEXT NOT NULL, "idempotency_key" TEXT NOT NULL, "purge_at" INTEGER NOT NULL, "record" TEXT NOT NULL, PRIMARY KEY ("setup_id"))',
    'CREATE TABLE IF NOT EXISTS "portable_http_setups" ("setup_id" TEXT NOT NULL, "idempotency_key" TEXT NOT NULL, "purge_at" INTEGER NOT NULL, "record" TEXT NOT NULL, PRIMARY KEY ("setup_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_setups" ("setup_id" TEXT NOT NULL, "idempotency_key" TEXT NOT NULL, "purge_at" INTEGER NOT NULL, "record" TEXT NOT NULL, PRIMARY KEY ("setup_id"))',
    'CREATE TABLE IF NOT EXISTS "system_settings" ("singleton" INTEGER NOT NULL, "settings" TEXT NOT NULL, PRIMARY KEY ("singleton"))',
    'CREATE TABLE IF NOT EXISTS "skill_sources" ("id" TEXT NOT NULL, "configuration_version" INTEGER NOT NULL, "definition" TEXT NOT NULL, PRIMARY KEY ("id"))',
    'CREATE TABLE IF NOT EXISTS "skill_github_app_connections" ("id" TEXT NOT NULL, "definition" TEXT NOT NULL, PRIMARY KEY ("id"))',
    'CREATE TABLE IF NOT EXISTS "skill_pending_snapshots" ("source_id" TEXT NOT NULL, "configuration_version" INTEGER NOT NULL, "publication_version" INTEGER NOT NULL, "snapshot" TEXT NOT NULL, "candidate_id" TEXT NOT NULL, PRIMARY KEY ("source_id"))',
    'CREATE TABLE IF NOT EXISTS "skill_published_snapshots" ("source_id" TEXT NOT NULL, "configuration_version" INTEGER NOT NULL, "publication_version" INTEGER NOT NULL, "snapshot" TEXT NOT NULL, PRIMARY KEY ("source_id"))',
    'CREATE TABLE IF NOT EXISTS "skill_group_grants" ("source_id" TEXT NOT NULL, "skill_name" TEXT NOT NULL, "group_instance_id" TEXT NOT NULL, PRIMARY KEY ("source_id", "skill_name", "group_instance_id"))',
    'CREATE TABLE IF NOT EXISTS "provider_group_mapping_settings" ("singleton" INTEGER NOT NULL, "settings" TEXT NOT NULL, PRIMARY KEY ("singleton"))',
    'CREATE TABLE IF NOT EXISTS "mcp_group_connector_permissions" ("group_id" TEXT NOT NULL, "connector_id" TEXT NOT NULL, PRIMARY KEY ("group_id", "connector_id"))',
    'CREATE TABLE IF NOT EXISTS "mcp_group_capability_permissions" ("group_id" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "capability_kind" TEXT NOT NULL, "capability_key" TEXT NOT NULL, PRIMARY KEY ("group_id", "connector_id", "capability_kind", "capability_key"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_connector_definitions" ("connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, "public_path" TEXT NOT NULL, "capability_description" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_connector_credentials" ("connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_connections" ("namespace" TEXT NOT NULL, "subject" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("namespace", "subject", "connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_discovery" ("namespace" TEXT NOT NULL, "subject" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("namespace", "subject", "connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_authorization_rejections" ("namespace" TEXT NOT NULL, "subject" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("namespace", "subject", "connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_refresh_claims" ("namespace" TEXT NOT NULL, "subject" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("namespace", "subject", "connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_oauth_attempts" ("attempt_id" TEXT NOT NULL, "namespace" TEXT NOT NULL, "subject" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("attempt_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_oauth_configurations" ("connector_id" TEXT NOT NULL, "revision" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_oauth_applications" ("connector_id" TEXT NOT NULL, "registration_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("registration_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_oauth_setup" ("connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_tool_policies" ("connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_personal_tool_observations" ("namespace" TEXT NOT NULL, "subject" TEXT NOT NULL, "connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("namespace", "subject", "connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_tool_catalogs" ("connector_id" TEXT NOT NULL, "snapshot" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_connector_health" ("connector_id" TEXT NOT NULL, "document" TEXT NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "downstream_mcp_discovery_generations" ("connector_id" TEXT NOT NULL, "revision" INTEGER NOT NULL, PRIMARY KEY ("connector_id"))',
    'CREATE TABLE IF NOT EXISTS "messaging_events" ("sequence" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "event_type" TEXT NOT NULL, "document" TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS "messaging_routed_occurrences" ("position" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, "document" TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS "messaging_routed_deliveries" ("destination_digest" TEXT NOT NULL, "position" INTEGER NOT NULL, "destination" TEXT NOT NULL, PRIMARY KEY ("destination_digest", "position"))',
    'CREATE TABLE IF NOT EXISTS "messaging_routed_head" ("stream" TEXT NOT NULL, "position" INTEGER NOT NULL, PRIMARY KEY ("stream"))',
    CREATE_CAPABILITY_DESCRIPTION_OVERRIDES,
    "CREATE TABLE IF NOT EXISTS messaging_checkpoints (consumer_id TEXT PRIMARY KEY, sequence INTEGER NOT NULL CHECK(sequence >= 0))",
)


@dataclass(frozen=True)
class BaselineIndex:
    name: str
    table: str
    columns: tuple[str, ...]
    unique: bool

    @property
    def statement(self) -> str:
        kind = "UNIQUE INDEX" if self.unique else "INDEX"
        return f"CREATE {kind} IF NOT EXISTS {self.name} ON {self.table}({', '.join(self.columns)})"


V1_INDEXES: tuple[BaselineIndex, ...] = (
    BaselineIndex("filesystem_namespaces_root_uq", "filesystem_namespaces", ("root_node_id",), True),
    BaselineIndex("personal_usage_events_day_idx", "personal_usage_events", ("day",), False),
    BaselineIndex("personal_usage_events_owner_day_idx", "personal_usage_events", ("owner_id", "day",), False),
    BaselineIndex("personal_usage_daily_day_idx", "personal_usage_daily", ("day",), False),
    BaselineIndex("personal_usage_tool_daily_day_idx", "personal_usage_tool_daily", ("day",), False),
    BaselineIndex("downstream_mcp_connector_definitions_public_path_uq", "downstream_mcp_connector_definitions", ("public_path",), True),
    BaselineIndex("messaging_events_type_sequence_idx", "messaging_events", ("event_type", "sequence",), False),
    BaselineIndex("mcp_permission_groups_instance_id_uq", "mcp_permission_groups", ("instance_id",), True),
    BaselineIndex("explicit_group_grants_resource_idx", "explicit_group_grants", ("resource_kind", "resource_key",), False),
)
