CREATE TABLE __umbod_integer_key_history (
    table_name text NOT NULL,
    field_name text NOT NULL,
    highest bigint NOT NULL,
    CONSTRAINT __umbod_integer_key_history_highest_check CHECK ((highest >= 0))
);
CREATE TABLE __umbod_migrations (
    version integer NOT NULL,
    name text NOT NULL,
    applied_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT __umbod_migrations_version_check CHECK ((version > 0))
);
CREATE TABLE agent_behaviour_configuration (
    singleton bigint NOT NULL,
    configuration text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE agent_behaviour_receipts (
    key_hash text NOT NULL COLLATE pg_catalog."C",
    request_hash text NOT NULL COLLATE pg_catalog."C",
    report_id text NOT NULL COLLATE pg_catalog."C",
    received_at text NOT NULL COLLATE pg_catalog."C",
    expires_at bigint NOT NULL,
    deleted boolean NOT NULL
);
CREATE TABLE agent_behaviour_report_index (
    report_id text NOT NULL COLLATE pg_catalog."C",
    expires_at bigint NOT NULL,
    listing text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE agent_behaviour_reports (
    report_id text NOT NULL COLLATE pg_catalog."C",
    expires_at bigint NOT NULL,
    report text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE agent_credentials (
    agent_id text NOT NULL COLLATE pg_catalog."C",
    metadata text NOT NULL COLLATE pg_catalog."C",
    group_instance_id text NOT NULL COLLATE pg_catalog."C",
    digest text NOT NULL COLLATE pg_catalog."C",
    removed boolean NOT NULL
);
CREATE TABLE capability_activation_states (
    connector_kind text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    capability_kind text NOT NULL COLLATE pg_catalog."C",
    capability_key text NOT NULL COLLATE pg_catalog."C",
    status text NOT NULL COLLATE pg_catalog."C",
    updated_at text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE connector_approval_nonces (
    nonce text NOT NULL COLLATE pg_catalog."C",
    expires_at bigint NOT NULL
);
CREATE TABLE connector_capability_description_overrides (
    connector_id text CONSTRAINT connector_capability_description_override_connector_id_not_null NOT NULL COLLATE pg_catalog."C",
    connector_kind text CONSTRAINT connector_capability_description_overri_connector_kind_not_null NOT NULL COLLATE pg_catalog."C",
    state text NOT NULL COLLATE pg_catalog."C",
    description text COLLATE pg_catalog."C",
    revision bigint NOT NULL,
    CONSTRAINT __umbod_description_kind CHECK ((connector_kind = ANY (ARRAY['native'::text, 'downstream_mcp'::text, 'portable'::text]))),
    CONSTRAINT __umbod_description_revision CHECK ((revision > 0)),
    CONSTRAINT __umbod_description_state CHECK ((((state = 'system'::text) AND (description IS NULL)) OR ((state = 'overridden'::text) AND (description IS NOT NULL) AND ((length(TRIM(BOTH FROM description)) >= 1) AND (length(TRIM(BOTH FROM description)) <= 300)))))
);
CREATE TABLE connector_configuration_generations (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    generation text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE connector_configurations (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    ciphertext text NOT NULL COLLATE pg_catalog."C",
    updated_at text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE connector_invocation_policies (
    connector_kind text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    operation_name text NOT NULL COLLATE pg_catalog."C",
    mode text NOT NULL COLLATE pg_catalog."C",
    revision bigint NOT NULL
);
CREATE TABLE connector_publication_states (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    published boolean NOT NULL,
    previously_published boolean NOT NULL,
    revision bigint NOT NULL,
    updated_at text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_connector_credentials (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_connector_definitions (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C",
    public_path text NOT NULL COLLATE pg_catalog."C",
    capability_description text CONSTRAINT downstream_mcp_connector_defini_capability_description_not_null NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_connector_health (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_discovery_generations (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    revision bigint NOT NULL
);
CREATE TABLE downstream_mcp_personal_authorization_rejections (
    namespace text CONSTRAINT downstream_mcp_personal_authorization_reject_namespace_not_null NOT NULL COLLATE pg_catalog."C",
    subject text CONSTRAINT downstream_mcp_personal_authorization_rejectio_subject_not_null NOT NULL COLLATE pg_catalog."C",
    connector_id text CONSTRAINT downstream_mcp_personal_authorization_rej_connector_id_not_null NOT NULL COLLATE pg_catalog."C",
    document text CONSTRAINT downstream_mcp_personal_authorization_rejecti_document_not_null NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_connections (
    namespace text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_discovery (
    namespace text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_oauth_applications (
    connector_id text CONSTRAINT downstream_mcp_personal_oauth_application_connector_id_not_null NOT NULL COLLATE pg_catalog."C",
    registration_id text CONSTRAINT downstream_mcp_personal_oauth_applicat_registration_id_not_null NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_oauth_attempts (
    attempt_id text NOT NULL COLLATE pg_catalog."C",
    namespace text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_oauth_configurations (
    connector_id text CONSTRAINT downstream_mcp_personal_oauth_configurati_connector_id_not_null NOT NULL COLLATE pg_catalog."C",
    revision text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_oauth_setup (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_refresh_claims (
    namespace text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_tool_observations (
    namespace text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_personal_tool_policies (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_setups (
    setup_id text NOT NULL COLLATE pg_catalog."C",
    idempotency_key text NOT NULL COLLATE pg_catalog."C",
    purge_at bigint NOT NULL,
    record text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE downstream_mcp_tool_catalogs (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    snapshot text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE explicit_group_grants (
    group_instance_id text NOT NULL COLLATE pg_catalog."C",
    resource_kind text NOT NULL COLLATE pg_catalog."C",
    resource_key text NOT NULL COLLATE pg_catalog."C",
    action text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE filesystem_grants (
    node_id text NOT NULL COLLATE pg_catalog."C",
    principal_type text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    principal_id text NOT NULL COLLATE pg_catalog."C",
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE filesystem_homes (
    issuer text NOT NULL COLLATE pg_catalog."C",
    user_id text NOT NULL COLLATE pg_catalog."C",
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE filesystem_namespaces (
    namespace_id text NOT NULL COLLATE pg_catalog."C",
    root_node_id text NOT NULL COLLATE pg_catalog."C",
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE filesystem_nodes (
    node_id text NOT NULL COLLATE pg_catalog."C",
    parent_id text NOT NULL COLLATE pg_catalog."C",
    name text NOT NULL COLLATE pg_catalog."C",
    revision bigint NOT NULL,
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE filesystem_ownership (
    node_id text NOT NULL COLLATE pg_catalog."C",
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE filesystem_uploads (
    upload_id text NOT NULL COLLATE pg_catalog."C",
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE identity_directory_groups (
    key text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    claim text NOT NULL COLLATE pg_catalog."C",
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE identity_directory_users (
    key text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    payload text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE mcp_group_capability_permissions (
    group_id text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    capability_kind text NOT NULL COLLATE pg_catalog."C",
    capability_key text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE mcp_group_connector_permissions (
    group_id text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE mcp_permission_group_instance_reservations (
    instance_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE mcp_permission_groups (
    group_id text NOT NULL COLLATE pg_catalog."C",
    label text NOT NULL COLLATE pg_catalog."C",
    description text NOT NULL COLLATE pg_catalog."C",
    revision bigint NOT NULL,
    instance_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE messaging_checkpoints (
    consumer_id text NOT NULL COLLATE pg_catalog."C",
    sequence bigint NOT NULL,
    CONSTRAINT __umbod_checkpoint_sequence CHECK ((sequence >= 0))
);
CREATE TABLE messaging_events (
    sequence bigint NOT NULL,
    event_type text NOT NULL COLLATE pg_catalog."C",
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE messaging_routed_deliveries (
    destination_digest text NOT NULL COLLATE pg_catalog."C",
    "position" bigint NOT NULL,
    destination text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE messaging_routed_head (
    stream text NOT NULL COLLATE pg_catalog."C",
    "position" bigint NOT NULL
);
CREATE TABLE messaging_routed_occurrences (
    "position" bigint NOT NULL,
    document text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE native_connector_setups (
    setup_id text NOT NULL COLLATE pg_catalog."C",
    idempotency_key text NOT NULL COLLATE pg_catalog."C",
    purge_at bigint NOT NULL,
    record text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE personal_access_tokens (
    token_id text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C",
    metadata text NOT NULL COLLATE pg_catalog."C",
    digest text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE personal_usage_daily (
    owner_id text NOT NULL COLLATE pg_catalog."C",
    day bigint NOT NULL,
    kind text NOT NULL COLLATE pg_catalog."C",
    outcome text NOT NULL COLLATE pg_catalog."C",
    count bigint NOT NULL
);
CREATE TABLE personal_usage_events (
    event_id text NOT NULL COLLATE pg_catalog."C",
    owner_id text NOT NULL COLLATE pg_catalog."C",
    day bigint NOT NULL,
    otel_json text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE personal_usage_tool_daily (
    owner_id text NOT NULL COLLATE pg_catalog."C",
    day bigint NOT NULL,
    tool_id text NOT NULL COLLATE pg_catalog."C",
    tool_name text NOT NULL COLLATE pg_catalog."C",
    connector_name text NOT NULL COLLATE pg_catalog."C",
    count bigint NOT NULL
);
CREATE TABLE portable_configuration_generations (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    generation text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_connector_drafts (
    draft_id text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C",
    head_revision_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_connector_revision_actors (
    draft_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_connector_revision_validations (
    draft_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    status text NOT NULL COLLATE pg_catalog."C",
    profile_id text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_connector_revisions (
    draft_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    source text NOT NULL COLLATE pg_catalog."C",
    source_sha256 text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_connector_shared_drafts (
    draft_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_http_binding_generations (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    target_id text NOT NULL COLLATE pg_catalog."C",
    generation text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_http_setups (
    setup_id text NOT NULL COLLATE pg_catalog."C",
    idempotency_key text NOT NULL COLLATE pg_catalog."C",
    purge_at bigint NOT NULL,
    record text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_active_revisions (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    source_sha256 text NOT NULL COLLATE pg_catalog."C",
    profile_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_capability_descriptions (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    description text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_configuration_rejections (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    generation text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_configurations (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    configuration text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_connectors (
    draft_id text NOT NULL COLLATE pg_catalog."C",
    connector_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    source_sha256 text NOT NULL COLLATE pg_catalog."C",
    profile_id text NOT NULL COLLATE pg_catalog."C",
    status text NOT NULL COLLATE pg_catalog."C",
    declared_connector_id text NOT NULL COLLATE pg_catalog."C",
    display_name text NOT NULL COLLATE pg_catalog."C",
    description text NOT NULL COLLATE pg_catalog."C",
    configuration_schema_json text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_http_authentication (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    target_id text NOT NULL COLLATE pg_catalog."C",
    origin text NOT NULL COLLATE pg_catalog."C",
    authentication_type text CONSTRAINT portable_managed_http_authenticati_authentication_type_not_null NOT NULL COLLATE pg_catalog."C",
    encrypted_bearer_token text CONSTRAINT portable_managed_http_authentic_encrypted_bearer_token_not_null NOT NULL COLLATE pg_catalog."C",
    version text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_http_targets (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    revision_id text NOT NULL COLLATE pg_catalog."C",
    target_id text NOT NULL COLLATE pg_catalog."C",
    description text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_readiness (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    generation text NOT NULL COLLATE pg_catalog."C",
    ready boolean NOT NULL
);
CREATE TABLE portable_managed_submission_actors (
    draft_id text NOT NULL COLLATE pg_catalog."C",
    issuer text NOT NULL COLLATE pg_catalog."C",
    subject text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE portable_managed_tool_catalogs (
    connector_id text NOT NULL COLLATE pg_catalog."C",
    tool_keys text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE provider_group_mapping_settings (
    singleton bigint NOT NULL,
    settings text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE skill_github_app_connections (
    id text NOT NULL COLLATE pg_catalog."C",
    definition text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE skill_group_grants (
    source_id text NOT NULL COLLATE pg_catalog."C",
    skill_name text NOT NULL COLLATE pg_catalog."C",
    group_instance_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE skill_pending_snapshots (
    source_id text NOT NULL COLLATE pg_catalog."C",
    configuration_version bigint NOT NULL,
    publication_version bigint NOT NULL,
    snapshot text NOT NULL COLLATE pg_catalog."C",
    candidate_id text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE skill_published_snapshots (
    source_id text NOT NULL COLLATE pg_catalog."C",
    configuration_version bigint NOT NULL,
    publication_version bigint NOT NULL,
    snapshot text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE skill_sources (
    id text NOT NULL COLLATE pg_catalog."C",
    configuration_version bigint NOT NULL,
    definition text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE system_settings (
    singleton bigint NOT NULL,
    settings text NOT NULL COLLATE pg_catalog."C"
);
CREATE TABLE telemetry_install_claims (
    digest text NOT NULL COLLATE pg_catalog."C",
    owner text NOT NULL COLLATE pg_catalog."C",
    harness text NOT NULL COLLATE pg_catalog."C",
    logs_endpoint text NOT NULL COLLATE pg_catalog."C",
    expires_at text NOT NULL COLLATE pg_catalog."C"
);
INSERT INTO __umbod_integer_key_history VALUES ('messaging_events', 'sequence', 0);
INSERT INTO __umbod_integer_key_history VALUES ('messaging_routed_occurrences', 'position', 0);
INSERT INTO __umbod_migrations VALUES (1, 'postgresql_application_baseline', '2026-12-15 09:44:53.815765+00');
ALTER TABLE ONLY __umbod_integer_key_history
    ADD CONSTRAINT __umbod_integer_key_history_pkey PRIMARY KEY (table_name);
ALTER TABLE ONLY __umbod_migrations
    ADD CONSTRAINT __umbod_migrations_name_key UNIQUE (name);
ALTER TABLE ONLY __umbod_migrations
    ADD CONSTRAINT __umbod_migrations_pkey PRIMARY KEY (version);
ALTER TABLE ONLY downstream_mcp_personal_discovery
    ADD CONSTRAINT __umbod_pk_09abef1dc852e6b747075581c8af4030 PRIMARY KEY (namespace, subject, connector_id);
ALTER TABLE ONLY portable_managed_submission_actors
    ADD CONSTRAINT __umbod_pk_12f5d1b9e0d280a437f3a9d971a88fba PRIMARY KEY (draft_id);
ALTER TABLE ONLY downstream_mcp_personal_oauth_applications
    ADD CONSTRAINT __umbod_pk_180945d3c3f822e59c5b2a44428e5de8 PRIMARY KEY (registration_id);
ALTER TABLE ONLY downstream_mcp_personal_oauth_attempts
    ADD CONSTRAINT __umbod_pk_18e0bef05e7056d0060c86161fa828af PRIMARY KEY (attempt_id);
ALTER TABLE ONLY portable_http_setups
    ADD CONSTRAINT __umbod_pk_1d4ab3624a8facf43ec81ffa7a3a139d PRIMARY KEY (setup_id);
ALTER TABLE ONLY skill_published_snapshots
    ADD CONSTRAINT __umbod_pk_1f1f66c89caa4c3b2ea0562224df6a93 PRIMARY KEY (source_id);
ALTER TABLE ONLY personal_usage_events
    ADD CONSTRAINT __umbod_pk_2134cb847e52222a31e52e5f95832b7f PRIMARY KEY (event_id);
ALTER TABLE ONLY skill_pending_snapshots
    ADD CONSTRAINT __umbod_pk_22c7023eef5791c1d757bcb938367429 PRIMARY KEY (source_id);
ALTER TABLE ONLY connector_configurations
    ADD CONSTRAINT __umbod_pk_22dd90f88a840867212c75fa09c9a20e PRIMARY KEY (connector_id);
ALTER TABLE ONLY mcp_group_connector_permissions
    ADD CONSTRAINT __umbod_pk_235075af919e91562d107b7adb76ab30 PRIMARY KEY (group_id, connector_id);
ALTER TABLE ONLY identity_directory_users
    ADD CONSTRAINT __umbod_pk_2493ac5de491d9ae9c484f1bd076c359 PRIMARY KEY (key);
ALTER TABLE ONLY messaging_checkpoints
    ADD CONSTRAINT __umbod_pk_25a53a936955df6b40503b1185f3d12c PRIMARY KEY (consumer_id);
ALTER TABLE ONLY portable_connector_revision_validations
    ADD CONSTRAINT __umbod_pk_25b32b088472baa9a596fef1bf49195c PRIMARY KEY (draft_id, revision_id);
ALTER TABLE ONLY connector_configuration_generations
    ADD CONSTRAINT __umbod_pk_29d777b0d277b894ec7cc160e5a7e18c PRIMARY KEY (connector_id);
ALTER TABLE ONLY filesystem_ownership
    ADD CONSTRAINT __umbod_pk_37d65e3a1163452a7803ead23d0c2aab PRIMARY KEY (node_id);
ALTER TABLE ONLY downstream_mcp_connector_credentials
    ADD CONSTRAINT __umbod_pk_3893e59d8becf0ca29d84c765090d49c PRIMARY KEY (connector_id);
ALTER TABLE ONLY portable_managed_capability_descriptions
    ADD CONSTRAINT __umbod_pk_3b8bacc4e129178106d6d71d8ba0126f PRIMARY KEY (connector_id);
ALTER TABLE ONLY provider_group_mapping_settings
    ADD CONSTRAINT __umbod_pk_3c8609d923118d5f23968707e3fc845a PRIMARY KEY (singleton);
ALTER TABLE ONLY portable_managed_http_targets
    ADD CONSTRAINT __umbod_pk_40f856f64497d164e4499057cf012da6 PRIMARY KEY (connector_id, revision_id, target_id);
ALTER TABLE ONLY portable_managed_connectors
    ADD CONSTRAINT __umbod_pk_457bb8e9ae3ec7a791ec8bb8ae21bc79 PRIMARY KEY (draft_id);
ALTER TABLE ONLY portable_managed_configuration_rejections
    ADD CONSTRAINT __umbod_pk_4d924c49850d0ec0b7a9cd3c343aec5c PRIMARY KEY (connector_id);
ALTER TABLE ONLY portable_connector_revisions
    ADD CONSTRAINT __umbod_pk_4e72c76252116dedf7b93dd74cd19ee7 PRIMARY KEY (draft_id, revision_id);
ALTER TABLE ONLY agent_behaviour_report_index
    ADD CONSTRAINT __umbod_pk_4eb765f60e1dc6b4147fe4683a7b6c6d PRIMARY KEY (report_id);
ALTER TABLE ONLY portable_managed_readiness
    ADD CONSTRAINT __umbod_pk_4f6bd09bcf5ac3d4e490f06fce0a077c PRIMARY KEY (connector_id);
ALTER TABLE ONLY portable_connector_revision_actors
    ADD CONSTRAINT __umbod_pk_55b483230ce574bdf21f18beea49c152 PRIMARY KEY (draft_id, revision_id);
ALTER TABLE ONLY downstream_mcp_connector_definitions
    ADD CONSTRAINT __umbod_pk_56737dac37e5dfa83f1ef5b82a2c3c85 PRIMARY KEY (connector_id);
ALTER TABLE ONLY filesystem_uploads
    ADD CONSTRAINT __umbod_pk_56bb76a90b1f770f6c68a95ea845158b PRIMARY KEY (upload_id);
ALTER TABLE ONLY telemetry_install_claims
    ADD CONSTRAINT __umbod_pk_57da6e88670dcec6cc0e2509170e6b18 PRIMARY KEY (digest);
ALTER TABLE ONLY mcp_group_capability_permissions
    ADD CONSTRAINT __umbod_pk_5bbc0d1c8c02ce217e196b8bdd712034 PRIMARY KEY (group_id, connector_id, capability_kind, capability_key);
ALTER TABLE ONLY downstream_mcp_setups
    ADD CONSTRAINT __umbod_pk_5eb2d3b33f68a53b4f57661075de906f PRIMARY KEY (setup_id);
ALTER TABLE ONLY portable_connector_drafts
    ADD CONSTRAINT __umbod_pk_622b6943561636765905b04024327707 PRIMARY KEY (draft_id);
ALTER TABLE ONLY downstream_mcp_connector_health
    ADD CONSTRAINT __umbod_pk_6506d0b464447c58e097263f2981948b PRIMARY KEY (connector_id);
ALTER TABLE ONLY filesystem_nodes
    ADD CONSTRAINT __umbod_pk_6812b19395aa7c362c899e553bf37690 PRIMARY KEY (node_id);
ALTER TABLE ONLY personal_access_tokens
    ADD CONSTRAINT __umbod_pk_682f0831a6779fd7f59c9561c2a78cb4 PRIMARY KEY (token_id);
ALTER TABLE ONLY downstream_mcp_personal_oauth_setup
    ADD CONSTRAINT __umbod_pk_72ca9d8b94c3556a402225c54f398191 PRIMARY KEY (connector_id);
ALTER TABLE ONLY portable_managed_configurations
    ADD CONSTRAINT __umbod_pk_72cacce0d81288f0169ebfb9847a084c PRIMARY KEY (connector_id);
ALTER TABLE ONLY mcp_permission_groups
    ADD CONSTRAINT __umbod_pk_782c1a08f37c624728218f30f4236d8a PRIMARY KEY (group_id);
ALTER TABLE ONLY portable_connector_shared_drafts
    ADD CONSTRAINT __umbod_pk_78aac4f3a8424848904c10373f963267 PRIMARY KEY (draft_id);
ALTER TABLE ONLY connector_publication_states
    ADD CONSTRAINT __umbod_pk_79a4c64c306b319192cb02a51b52d8c4 PRIMARY KEY (connector_id);
ALTER TABLE ONLY filesystem_namespaces
    ADD CONSTRAINT __umbod_pk_7f948cf844a7e5ceeaa798b24e186cf1 PRIMARY KEY (namespace_id);
ALTER TABLE ONLY agent_behaviour_configuration
    ADD CONSTRAINT __umbod_pk_82fe6feb82d9260f1f38967012ae8499 PRIMARY KEY (singleton);
ALTER TABLE ONLY mcp_permission_group_instance_reservations
    ADD CONSTRAINT __umbod_pk_83584b209ea4d2ab3dc9a54aafc90a85 PRIMARY KEY (instance_id);
ALTER TABLE ONLY portable_http_binding_generations
    ADD CONSTRAINT __umbod_pk_835c99fcd8e2602228e6dd962dd6f3f2 PRIMARY KEY (connector_id, revision_id, target_id);
ALTER TABLE ONLY downstream_mcp_personal_tool_observations
    ADD CONSTRAINT __umbod_pk_83fcdd3a0828fd832bf9e6a0317a8e62 PRIMARY KEY (namespace, subject, connector_id);
ALTER TABLE ONLY skill_github_app_connections
    ADD CONSTRAINT __umbod_pk_8ab06b47da4cb271ab8997db8027c013 PRIMARY KEY (id);
ALTER TABLE ONLY downstream_mcp_personal_tool_policies
    ADD CONSTRAINT __umbod_pk_8c2a8717f49887a03e651e1c8adf7621 PRIMARY KEY (connector_id);
ALTER TABLE ONLY system_settings
    ADD CONSTRAINT __umbod_pk_8ec319a948691e4478dba435e5b0aa4e PRIMARY KEY (singleton);
ALTER TABLE ONLY connector_invocation_policies
    ADD CONSTRAINT __umbod_pk_8f7fa10f665dbe2f87a44e25fef3500c PRIMARY KEY (connector_kind, connector_id, operation_name);
ALTER TABLE ONLY explicit_group_grants
    ADD CONSTRAINT __umbod_pk_9cd9d234fbb5cef1ac057de9d94cf9ad PRIMARY KEY (group_instance_id, resource_kind, resource_key, action);
ALTER TABLE ONLY agent_credentials
    ADD CONSTRAINT __umbod_pk_9dd74544b5931570269f8ba225cade31 PRIMARY KEY (agent_id);
ALTER TABLE ONLY downstream_mcp_personal_refresh_claims
    ADD CONSTRAINT __umbod_pk_9df9bf6be5fa0c5e209e21d6e4a9c3e3 PRIMARY KEY (namespace, subject, connector_id);
ALTER TABLE ONLY personal_usage_tool_daily
    ADD CONSTRAINT __umbod_pk_9ed2d8f2512c40e510004f4aee67d59f PRIMARY KEY (owner_id, day, tool_id);
ALTER TABLE ONLY filesystem_grants
    ADD CONSTRAINT __umbod_pk_a0afcc3f9b55c7bbcbe031c843de52f5 PRIMARY KEY (node_id, principal_type, issuer, principal_id);
ALTER TABLE ONLY skill_group_grants
    ADD CONSTRAINT __umbod_pk_a0dadf4c80eb026b894a3608f1abede8 PRIMARY KEY (source_id, skill_name, group_instance_id);
ALTER TABLE ONLY messaging_routed_occurrences
    ADD CONSTRAINT __umbod_pk_a6da36df23e06423d3477f5882daa0f8 PRIMARY KEY ("position");
ALTER TABLE ONLY connector_capability_description_overrides
    ADD CONSTRAINT __umbod_pk_a9495c021bf1124bd40d6cf6da9a9e0f PRIMARY KEY (connector_id);
ALTER TABLE ONLY connector_approval_nonces
    ADD CONSTRAINT __umbod_pk_b13745deed1e259c729b92320ba2efa9 PRIMARY KEY (nonce);
ALTER TABLE ONLY native_connector_setups
    ADD CONSTRAINT __umbod_pk_b517310c111afcb39a59bdd567289e2b PRIMARY KEY (setup_id);
ALTER TABLE ONLY messaging_routed_deliveries
    ADD CONSTRAINT __umbod_pk_b99316e047be058472aab1feecfa0cbc PRIMARY KEY (destination_digest, "position");
ALTER TABLE ONLY portable_managed_http_authentication
    ADD CONSTRAINT __umbod_pk_ba2363748b88fe64142ded0a28f2f479 PRIMARY KEY (connector_id, revision_id, target_id);
ALTER TABLE ONLY messaging_events
    ADD CONSTRAINT __umbod_pk_ba236af346254a6360938fc0ac755122 PRIMARY KEY (sequence);
ALTER TABLE ONLY identity_directory_groups
    ADD CONSTRAINT __umbod_pk_c19a70a0335c04f4b34230e65ea4807a PRIMARY KEY (key);
ALTER TABLE ONLY filesystem_homes
    ADD CONSTRAINT __umbod_pk_c8c1931741696de981ae6b895fb08dbd PRIMARY KEY (issuer, user_id);
ALTER TABLE ONLY portable_managed_tool_catalogs
    ADD CONSTRAINT __umbod_pk_c905359663c97bacd205fff9eb13e1ed PRIMARY KEY (connector_id);
ALTER TABLE ONLY downstream_mcp_personal_authorization_rejections
    ADD CONSTRAINT __umbod_pk_c9eed4addfb5a373b39bc1cb5fcfee67 PRIMARY KEY (namespace, subject, connector_id);
ALTER TABLE ONLY portable_configuration_generations
    ADD CONSTRAINT __umbod_pk_d0ef40bc8cb674467693d1c177c3f2b3 PRIMARY KEY (connector_id);
ALTER TABLE ONLY downstream_mcp_personal_oauth_configurations
    ADD CONSTRAINT __umbod_pk_d26980907ba6817be3a63d1a70c076a1 PRIMARY KEY (connector_id);
ALTER TABLE ONLY personal_usage_daily
    ADD CONSTRAINT __umbod_pk_d53c392b34be3132eb470f6dd4580113 PRIMARY KEY (owner_id, day, kind, outcome);
ALTER TABLE ONLY portable_managed_active_revisions
    ADD CONSTRAINT __umbod_pk_d9ece6539d6dec02a37d256ee409ea5c PRIMARY KEY (connector_id);
ALTER TABLE ONLY downstream_mcp_tool_catalogs
    ADD CONSTRAINT __umbod_pk_dbeb286ced5a086beffbf8ee3353a7e5 PRIMARY KEY (connector_id);
ALTER TABLE ONLY agent_behaviour_receipts
    ADD CONSTRAINT __umbod_pk_dd5aecd627729f9472849c3c44b80a3f PRIMARY KEY (key_hash);
ALTER TABLE ONLY capability_activation_states
    ADD CONSTRAINT __umbod_pk_e70f18659178467a30e6daf1f928d4aa PRIMARY KEY (connector_kind, connector_id, capability_kind, capability_key);
ALTER TABLE ONLY agent_behaviour_reports
    ADD CONSTRAINT __umbod_pk_e75cdf617ced338431423126d5b0e09c PRIMARY KEY (report_id);
ALTER TABLE ONLY downstream_mcp_discovery_generations
    ADD CONSTRAINT __umbod_pk_f1bc57d8a3f235fcd5c3ed2ab6da5bc5 PRIMARY KEY (connector_id);
ALTER TABLE ONLY skill_sources
    ADD CONSTRAINT __umbod_pk_f6ea604ea91a0f00dfeebd05b2665615 PRIMARY KEY (id);
ALTER TABLE ONLY messaging_routed_head
    ADD CONSTRAINT __umbod_pk_f8db876286bd4be7ce56363c8a83d052 PRIMARY KEY (stream);
ALTER TABLE ONLY downstream_mcp_personal_connections
    ADD CONSTRAINT __umbod_pk_fe6605fd54f0375f9b188352fcf0b8f0 PRIMARY KEY (namespace, subject, connector_id);
CREATE UNIQUE INDEX __umbod_downstream_public_path ON downstream_mcp_connector_definitions USING btree (public_path);
CREATE INDEX __umbod_event_type_sequence ON messaging_events USING btree (event_type, sequence);
CREATE INDEX __umbod_explicit_group_grant_resource ON explicit_group_grants USING btree (resource_kind, resource_key);
CREATE UNIQUE INDEX __umbod_filesystem_namespace_root ON filesystem_namespaces USING btree (root_node_id);
CREATE UNIQUE INDEX __umbod_permission_group_instance ON mcp_permission_groups USING btree (instance_id);
CREATE INDEX __umbod_usage_daily_day ON personal_usage_daily USING btree (day);
CREATE INDEX __umbod_usage_day ON personal_usage_events USING btree (day);
CREATE INDEX __umbod_usage_owner_day ON personal_usage_events USING btree (owner_id, day);
CREATE INDEX __umbod_usage_tool_daily_day ON personal_usage_tool_daily USING btree (day);
INSERT INTO filesystem_nodes (node_id, parent_id, name, revision, payload) VALUES ('a', 'root', 'Résumé', 7, '{"value":"one"}'), ('b', 'other', 'Résumé', 2, '{"value":"two"}');
INSERT INTO messaging_checkpoints (consumer_id, sequence) VALUES ('worker', 42);
