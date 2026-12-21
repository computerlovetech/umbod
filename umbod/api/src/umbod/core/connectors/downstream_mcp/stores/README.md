---
type: Software Module
title: "Downstream MCP persistence"
description: "Neutral encrypted stores, atomic lifecycle mutations and credential-free personal discovery snapshots."
---

# Files

- [personal_deletion.py](./personal_deletion.py) — Bind deletion to saved personal configuration and encrypted connections without decrypting credentials.
- [factory.py](./factory.py) — Application-scoped store bundle composition.
- [ports.py](./ports.py) — Shared connector persistence contracts.
- [schema.py](./schema.py) — Definition, credential, connection and catalogue tables.
- [definitions.py](./definitions.py) — Connector definition persistence.
- [credentials.py](./credentials.py) — Encrypted shared credentials.
- [catalogs.py](./catalogs.py) — Shared tool catalogue persistence.
- [health.py](./health.py) — Shared connector health.
- [discovery_generation.py](./discovery_generation.py) — Aggregate discovery revision tracking.
- [personal_connections.py](./personal_connections.py) — Owner connection mutations and projection maintenance.
- [personal_connection_records.py](./personal_connection_records.py) — Encrypted owner connection decoding and ownership validation.
- [personal_discovery_schema.py](./personal_discovery_schema.py) — Sanitized owner availability table.
- [personal_discovery_projection.py](./personal_discovery_projection.py) — Write-time credential validation and secret-free availability states.
- [personal_tool_discovery.py](./personal_tool_discovery.py) — One read-only owner snapshot using supplied runtime definitions.
- [personal_tool_access.py](./personal_tool_access.py) — Serialized tool admission, revalidation and private observation writes.
- [personal_connector_admission.py](./personal_connector_admission.py) — Shared publication and group access checks before authorization binding.
- [personal_binding_policy.py](./personal_binding_policy.py) — Token-free authorization binding, inventory projection and credential strategy contracts.
- [personal_runtime_credentials.py](./personal_runtime_credentials.py) — Shared admission revalidation before operation-scoped credential acquisition.
- [personal_tool_catalogue.py](./personal_tool_catalogue.py) — Import historical observations once per schema and retain new encrypted contracts from live discovery by endpoint, configuration and namespace.
- [personal_tool_administration.py](./personal_tool_administration.py) — Credential-free candidate review and atomic activation of discovered revisions.
- [personal_tool_policies.py](./personal_tool_policies.py) — Administrator tool contracts.
- [personal_tools_schema.py](./personal_tools_schema.py) — Private observations, administrator catalogue and policy tables.
- [personal_runtime_authorizations.py](./personal_runtime_authorizations.py) — Saved OAuth binding, health, projected availability and credential acquisition.
- [personal_oauth_applications.py](./personal_oauth_applications.py) — Encrypted shared registrations, serialized claims and current-policy fencing.
- [personal_oauth_application_schema.py](./personal_oauth_application_schema.py) — Neutral registration table keyed by immutable application identity.
- [personal_oauth_attempts.py](./personal_oauth_attempts.py) — Durable OAuth attempts and atomic connection installation.
- [personal_oauth_setup.py](./personal_oauth_setup.py) — Consistent snapshots of installation, definition, policy and check receipts, plus recovery leases and stale-result rejection.
- [personal_oauth_setup_schema.py](./personal_oauth_setup_schema.py) — Neutral nonsecret setup receipt table.
- [personal_oauth_schema.py](./personal_oauth_schema.py) — OAuth attempt table.
- [personal_oauth_configurations.py](./personal_oauth_configurations.py) — Assigns installation identity on creation and preserves it across policy changes that invalidate owner access.
- [personal_oauth_configuration_schema.py](./personal_oauth_configuration_schema.py) — OAuth configuration table.
- [personal_refresh.py](./personal_refresh.py) — Refresh state transitions, availability projection and atomic events.
- [personal_refresh_records.py](./personal_refresh_records.py) — Encrypted refresh records and deadline semantics.
- [personal_refresh_schema.py](./personal_refresh_schema.py) — Refresh claim table.
- [personal_authorization_rejections.py](./personal_authorization_rejections.py) — Durable authorization rejection and projection invalidation.
- [personal_authorization_rejection_records.py](./personal_authorization_rejection_records.py) — Rejection records, credential fingerprints and matching or clearing helpers.
- [personal_authorization_health.py](./personal_authorization_health.py) — Owner-facing authorization health.
- [personal_authorization_health_schema.py](./personal_authorization_health_schema.py) — Authorization rejection table.
- [queries.py](./queries.py) — Neutral query helpers.
- [reads.py](./reads.py) — Shared persisted definition and catalogue reads.
