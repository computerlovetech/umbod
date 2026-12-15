from psycopg import sql

TABLE_DEFINITIONS: tuple[tuple[str, sql.SQL], ...] = (
    (
        "filesystem_nodes",
        sql.SQL(
            '"node_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"parent_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"name" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision" BIGINT NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_6812b19395aa7c362c899e553bf37690" PRIMARY KEY ("node_id")'
        ),
    ),
    (
        "filesystem_ownership",
        sql.SQL(
            '"node_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_37d65e3a1163452a7803ead23d0c2aab" PRIMARY KEY ("node_id")'
        ),
    ),
    (
        "filesystem_grants",
        sql.SQL(
            '"node_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"principal_type" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"principal_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_a0afcc3f9b55c7bbcbe031c843de52f5" PRIMARY KEY ("node_id", "principal_type", "issuer", "principal_id")'
        ),
    ),
    (
        "filesystem_uploads",
        sql.SQL(
            '"upload_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_56bb76a90b1f770f6c68a95ea845158b" PRIMARY KEY ("upload_id")'
        ),
    ),
    (
        "filesystem_homes",
        sql.SQL(
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"user_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_c8c1931741696de981ae6b895fb08dbd" PRIMARY KEY ("issuer", "user_id")'
        ),
    ),
    (
        "filesystem_namespaces",
        sql.SQL(
            '"namespace_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"root_node_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_7f948cf844a7e5ceeaa798b24e186cf1" PRIMARY KEY ("namespace_id")'
        ),
    ),
    (
        "connector_configuration_generations",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"generation" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_29d777b0d277b894ec7cc160e5a7e18c" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "connector_configurations",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"ciphertext" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"updated_at" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_22dd90f88a840867212c75fa09c9a20e" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "connector_publication_states",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"published" BOOLEAN NOT NULL, '
            '"previously_published" BOOLEAN NOT NULL, '
            '"revision" BIGINT NOT NULL, '
            '"updated_at" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_79a4c64c306b319192cb02a51b52d8c4" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "capability_activation_states",
        sql.SQL(
            '"connector_kind" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"capability_kind" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"capability_key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"status" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"updated_at" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_e70f18659178467a30e6daf1f928d4aa" PRIMARY KEY ("connector_kind", "connector_id", "capability_kind", "capability_key")'
        ),
    ),
    (
        "connector_invocation_policies",
        sql.SQL(
            '"connector_kind" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"operation_name" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"mode" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_8f7fa10f665dbe2f87a44e25fef3500c" PRIMARY KEY ("connector_kind", "connector_id", "operation_name")'
        ),
    ),
    (
        "connector_approval_nonces",
        sql.SQL(
            '"nonce" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"expires_at" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_b13745deed1e259c729b92320ba2efa9" PRIMARY KEY ("nonce")'
        ),
    ),
    (
        "mcp_permission_groups",
        sql.SQL(
            '"group_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"label" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"description" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision" BIGINT NOT NULL, '
            '"instance_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_782c1a08f37c624728218f30f4236d8a" PRIMARY KEY ("group_id")'
        ),
    ),
    (
        "mcp_permission_group_instance_reservations",
        sql.SQL(
            '"instance_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_83584b209ea4d2ab3dc9a54aafc90a85" PRIMARY KEY ("instance_id")'
        ),
    ),
    (
        "explicit_group_grants",
        sql.SQL(
            '"group_instance_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"resource_kind" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"resource_key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"action" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_9cd9d234fbb5cef1ac057de9d94cf9ad" PRIMARY KEY ("group_instance_id", "resource_kind", "resource_key", "action")'
        ),
    ),
    (
        "identity_directory_users",
        sql.SQL(
            '"key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_2493ac5de491d9ae9c484f1bd076c359" PRIMARY KEY ("key")'
        ),
    ),
    (
        "identity_directory_groups",
        sql.SQL(
            '"key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"claim" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"payload" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_c19a70a0335c04f4b34230e65ea4807a" PRIMARY KEY ("key")'
        ),
    ),
    (
        "personal_access_tokens",
        sql.SQL(
            '"token_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"metadata" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"digest" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_682f0831a6779fd7f59c9561c2a78cb4" PRIMARY KEY ("token_id")'
        ),
    ),
    (
        "telemetry_install_claims",
        sql.SQL(
            '"digest" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"owner" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"harness" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"logs_endpoint" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"expires_at" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_57da6e88670dcec6cc0e2509170e6b18" PRIMARY KEY ("digest")'
        ),
    ),
    (
        "personal_usage_events",
        sql.SQL(
            '"event_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"owner_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"day" BIGINT NOT NULL, '
            '"otel_json" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_2134cb847e52222a31e52e5f95832b7f" PRIMARY KEY ("event_id")'
        ),
    ),
    (
        "personal_usage_daily",
        sql.SQL(
            '"owner_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"day" BIGINT NOT NULL, '
            '"kind" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"outcome" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"count" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_d53c392b34be3132eb470f6dd4580113" PRIMARY KEY ("owner_id", "day", "kind", "outcome")'
        ),
    ),
    (
        "personal_usage_tool_daily",
        sql.SQL(
            '"owner_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"day" BIGINT NOT NULL, '
            '"tool_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"tool_name" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_name" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"count" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_9ed2d8f2512c40e510004f4aee67d59f" PRIMARY KEY ("owner_id", "day", "tool_id")'
        ),
    ),
    (
        "agent_behaviour_configuration",
        sql.SQL(
            '"singleton" BIGINT NOT NULL, '
            '"configuration" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_82fe6feb82d9260f1f38967012ae8499" PRIMARY KEY ("singleton")'
        ),
    ),
    (
        "agent_behaviour_reports",
        sql.SQL(
            '"report_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"expires_at" BIGINT NOT NULL, '
            '"report" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_e75cdf617ced338431423126d5b0e09c" PRIMARY KEY ("report_id")'
        ),
    ),
    (
        "agent_behaviour_report_index",
        sql.SQL(
            '"report_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"expires_at" BIGINT NOT NULL, '
            '"listing" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_4eb765f60e1dc6b4147fe4683a7b6c6d" PRIMARY KEY ("report_id")'
        ),
    ),
    (
        "agent_behaviour_receipts",
        sql.SQL(
            '"key_hash" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"request_hash" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"report_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"received_at" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"expires_at" BIGINT NOT NULL, '
            '"deleted" BOOLEAN NOT NULL, '
            'CONSTRAINT "__umbod_pk_dd5aecd627729f9472849c3c44b80a3f" PRIMARY KEY ("key_hash")'
        ),
    ),
    (
        "agent_credentials",
        sql.SQL(
            '"agent_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"metadata" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"group_instance_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"digest" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"removed" BOOLEAN NOT NULL, '
            'CONSTRAINT "__umbod_pk_9dd74544b5931570269f8ba225cade31" PRIMARY KEY ("agent_id")'
        ),
    ),
    (
        "portable_connector_drafts",
        sql.SQL(
            '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"head_revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_622b6943561636765905b04024327707" PRIMARY KEY ("draft_id")'
        ),
    ),
    (
        "portable_connector_revisions",
        sql.SQL(
            '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"source" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"source_sha256" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_4e72c76252116dedf7b93dd74cd19ee7" PRIMARY KEY ("draft_id", "revision_id")'
        ),
    ),
    (
        "portable_connector_shared_drafts",
        sql.SQL(
            '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_78aac4f3a8424848904c10373f963267" PRIMARY KEY ("draft_id")'
        ),
    ),
    (
        "portable_connector_revision_actors",
        sql.SQL(
            '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_55b483230ce574bdf21f18beea49c152" PRIMARY KEY ("draft_id", "revision_id")'
        ),
    ),
    (
        "portable_connector_revision_validations",
        sql.SQL(
            '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"status" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"profile_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_25b32b088472baa9a596fef1bf49195c" PRIMARY KEY ("draft_id", "revision_id")'
        ),
    ),
    (
        "portable_configuration_generations",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"generation" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_d0ef40bc8cb674467693d1c177c3f2b3" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "portable_http_binding_generations",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"target_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"generation" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_835c99fcd8e2602228e6dd962dd6f3f2" PRIMARY KEY ("connector_id", "revision_id", "target_id")'
        ),
    ),
    (
        "portable_managed_active_revisions",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"source_sha256" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"profile_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_d9ece6539d6dec02a37d256ee409ea5c" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "portable_managed_configuration_rejections",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"generation" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_4d924c49850d0ec0b7a9cd3c343aec5c" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "portable_managed_connectors",
        sql.SQL(
            '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"source_sha256" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"profile_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"status" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"declared_connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"display_name" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"description" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"configuration_schema_json" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_457bb8e9ae3ec7a791ec8bb8ae21bc79" PRIMARY KEY ("draft_id")'
        ),
    ),
    (
        "portable_managed_submission_actors",
        sql.SQL(
            '"draft_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"issuer" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_12f5d1b9e0d280a437f3a9d971a88fba" PRIMARY KEY ("draft_id")'
        ),
    ),
    (
        "portable_managed_capability_descriptions",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"description" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_3b8bacc4e129178106d6d71d8ba0126f" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "portable_managed_configurations",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"configuration" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_72cacce0d81288f0169ebfb9847a084c" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "portable_managed_http_targets",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"target_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"description" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_40f856f64497d164e4499057cf012da6" PRIMARY KEY ("connector_id", "revision_id", "target_id")'
        ),
    ),
    (
        "portable_managed_http_authentication",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"target_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"origin" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"authentication_type" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"encrypted_bearer_token" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"version" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_ba2363748b88fe64142ded0a28f2f479" PRIMARY KEY ("connector_id", "revision_id", "target_id")'
        ),
    ),
    (
        "portable_managed_readiness",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"generation" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"ready" BOOLEAN NOT NULL, '
            'CONSTRAINT "__umbod_pk_4f6bd09bcf5ac3d4e490f06fce0a077c" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "portable_managed_tool_catalogs",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"tool_keys" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_c905359663c97bacd205fff9eb13e1ed" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "native_connector_setups",
        sql.SQL(
            '"setup_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"idempotency_key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"purge_at" BIGINT NOT NULL, '
            '"record" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_b517310c111afcb39a59bdd567289e2b" PRIMARY KEY ("setup_id")'
        ),
    ),
    (
        "portable_http_setups",
        sql.SQL(
            '"setup_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"idempotency_key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"purge_at" BIGINT NOT NULL, '
            '"record" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_1d4ab3624a8facf43ec81ffa7a3a139d" PRIMARY KEY ("setup_id")'
        ),
    ),
    (
        "downstream_mcp_setups",
        sql.SQL(
            '"setup_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"idempotency_key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"purge_at" BIGINT NOT NULL, '
            '"record" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_5eb2d3b33f68a53b4f57661075de906f" PRIMARY KEY ("setup_id")'
        ),
    ),
    (
        "system_settings",
        sql.SQL(
            '"singleton" BIGINT NOT NULL, '
            '"settings" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_8ec319a948691e4478dba435e5b0aa4e" PRIMARY KEY ("singleton")'
        ),
    ),
    (
        "skill_sources",
        sql.SQL(
            '"id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"configuration_version" BIGINT NOT NULL, '
            '"definition" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_f6ea604ea91a0f00dfeebd05b2665615" PRIMARY KEY ("id")'
        ),
    ),
    (
        "skill_github_app_connections",
        sql.SQL(
            '"id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"definition" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_8ab06b47da4cb271ab8997db8027c013" PRIMARY KEY ("id")'
        ),
    ),
    (
        "skill_pending_snapshots",
        sql.SQL(
            '"source_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"configuration_version" BIGINT NOT NULL, '
            '"publication_version" BIGINT NOT NULL, '
            '"snapshot" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"candidate_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_22c7023eef5791c1d757bcb938367429" PRIMARY KEY ("source_id")'
        ),
    ),
    (
        "skill_published_snapshots",
        sql.SQL(
            '"source_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"configuration_version" BIGINT NOT NULL, '
            '"publication_version" BIGINT NOT NULL, '
            '"snapshot" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_1f1f66c89caa4c3b2ea0562224df6a93" PRIMARY KEY ("source_id")'
        ),
    ),
    (
        "skill_group_grants",
        sql.SQL(
            '"source_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"skill_name" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"group_instance_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_a0dadf4c80eb026b894a3608f1abede8" PRIMARY KEY ("source_id", "skill_name", "group_instance_id")'
        ),
    ),
    (
        "provider_group_mapping_settings",
        sql.SQL(
            '"singleton" BIGINT NOT NULL, '
            '"settings" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_3c8609d923118d5f23968707e3fc845a" PRIMARY KEY ("singleton")'
        ),
    ),
    (
        "mcp_group_connector_permissions",
        sql.SQL(
            '"group_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_235075af919e91562d107b7adb76ab30" PRIMARY KEY ("group_id", "connector_id")'
        ),
    ),
    (
        "mcp_group_capability_permissions",
        sql.SQL(
            '"group_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"capability_kind" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"capability_key" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_5bbc0d1c8c02ce217e196b8bdd712034" PRIMARY KEY ("group_id", "connector_id", "capability_kind", "capability_key")'
        ),
    ),
    (
        "connector_capability_description_overrides",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_kind" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"state" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"description" TEXT COLLATE pg_catalog."C", '
            '"revision" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_a9495c021bf1124bd40d6cf6da9a9e0f" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_connector_definitions",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"public_path" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"capability_description" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_56737dac37e5dfa83f1ef5b82a2c3c85" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_connector_credentials",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_3893e59d8becf0ca29d84c765090d49c" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_connections",
        sql.SQL(
            '"namespace" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_fe6605fd54f0375f9b188352fcf0b8f0" PRIMARY KEY ("namespace", "subject", "connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_discovery",
        sql.SQL(
            '"namespace" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_09abef1dc852e6b747075581c8af4030" PRIMARY KEY ("namespace", "subject", "connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_authorization_rejections",
        sql.SQL(
            '"namespace" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_c9eed4addfb5a373b39bc1cb5fcfee67" PRIMARY KEY ("namespace", "subject", "connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_refresh_claims",
        sql.SQL(
            '"namespace" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_9df9bf6be5fa0c5e209e21d6e4a9c3e3" PRIMARY KEY ("namespace", "subject", "connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_oauth_attempts",
        sql.SQL(
            '"attempt_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"namespace" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_18e0bef05e7056d0060c86161fa828af" PRIMARY KEY ("attempt_id")'
        ),
    ),
    (
        "downstream_mcp_personal_oauth_configurations",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_d26980907ba6817be3a63d1a70c076a1" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_oauth_applications",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"registration_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_180945d3c3f822e59c5b2a44428e5de8" PRIMARY KEY ("registration_id")'
        ),
    ),
    (
        "downstream_mcp_personal_oauth_setup",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_72ca9d8b94c3556a402225c54f398191" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_tool_policies",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_8c2a8717f49887a03e651e1c8adf7621" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_personal_tool_observations",
        sql.SQL(
            '"namespace" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"subject" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_83fcdd3a0828fd832bf9e6a0317a8e62" PRIMARY KEY ("namespace", "subject", "connector_id")'
        ),
    ),
    (
        "downstream_mcp_tool_catalogs",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"snapshot" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_dbeb286ced5a086beffbf8ee3353a7e5" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_connector_health",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_6506d0b464447c58e097263f2981948b" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "downstream_mcp_discovery_generations",
        sql.SQL(
            '"connector_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"revision" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_f1bc57d8a3f235fcd5c3ed2ab6da5bc5" PRIMARY KEY ("connector_id")'
        ),
    ),
    (
        "messaging_events",
        sql.SQL(
            '"sequence" BIGINT NOT NULL, '
            '"event_type" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_ba236af346254a6360938fc0ac755122" PRIMARY KEY ("sequence")'
        ),
    ),
    (
        "messaging_checkpoints",
        sql.SQL(
            '"consumer_id" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"sequence" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_25a53a936955df6b40503b1185f3d12c" PRIMARY KEY ("consumer_id")'
        ),
    ),
    (
        "messaging_routed_occurrences",
        sql.SQL(
            '"position" BIGINT NOT NULL, '
            '"document" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_a6da36df23e06423d3477f5882daa0f8" PRIMARY KEY ("position")'
        ),
    ),
    (
        "messaging_routed_deliveries",
        sql.SQL(
            '"destination_digest" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"position" BIGINT NOT NULL, '
            '"destination" TEXT COLLATE pg_catalog."C" NOT NULL, '
            'CONSTRAINT "__umbod_pk_b99316e047be058472aab1feecfa0cbc" PRIMARY KEY ("destination_digest", "position")'
        ),
    ),
    (
        "messaging_routed_head",
        sql.SQL(
            '"stream" TEXT COLLATE pg_catalog."C" NOT NULL, '
            '"position" BIGINT NOT NULL, '
            'CONSTRAINT "__umbod_pk_f8db876286bd4be7ce56363c8a83d052" PRIMARY KEY ("stream")'
        ),
    ),
)


def create_table(schema: str, name: str, definition: sql.SQL) -> sql.Composed:
    return sql.SQL("CREATE TABLE {} ({})").format(
        sql.Identifier(schema, name), definition
    )
