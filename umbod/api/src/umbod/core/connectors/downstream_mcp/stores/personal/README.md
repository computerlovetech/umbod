---
type: Software Module
title: "Personal downstream MCP persistence"
description: "Owner connections, OAuth state, tool access and runtime credential checks."
---

# Personal stores

- [deletion.py](./deletion.py) — Delete saved configuration and encrypted connections without decrypting credentials.

## Connections

- [store.py](./connections/store.py) — Owner connection mutations and projection maintenance.
- [records.py](./connections/records.py) — Encrypted owner connection decoding and ownership validation.
- [discovery_projection.py](./connections/discovery_projection.py) — Write-time credential validation and secret-free availability states.
- [discovery_schema.py](./connections/discovery_schema.py) — Sanitized owner availability table.
- [authorization_health.py](./connections/authorization_health.py) — Owner-facing authorization health.
- [authorization_health_schema.py](./connections/authorization_health_schema.py) — Authorization rejection table.
- [authorization_rejections.py](./connections/authorization_rejections.py) — Durable authorization rejection and projection invalidation.
- [authorization_rejection_records.py](./connections/authorization_rejection_records.py) — Rejection records, credential fingerprints and matching or clearing helpers.

## OAuth

- [applications.py](./oauth/applications.py) — Encrypted shared registrations, serialized claims and current-policy fencing.
- [application_schema.py](./oauth/application_schema.py) — Neutral registration table keyed by immutable application identity.
- [attempts.py](./oauth/attempts.py) — Durable OAuth attempts and atomic connection installation.
- [schema.py](./oauth/schema.py) — OAuth attempt table.
- [configurations.py](./oauth/configurations.py) — Assigns installation identity on creation and preserves it across policy changes that invalidate owner access.
- [configuration_schema.py](./oauth/configuration_schema.py) — OAuth configuration table.
- [setup.py](./oauth/setup.py) — Consistent snapshots of installation, definition, policy and check receipts, plus recovery leases and stale-result rejection.
- [setup_schema.py](./oauth/setup_schema.py) — Neutral nonsecret setup receipt table.
- [refresh.py](./oauth/refresh.py) — Refresh state transitions, availability projection and atomic events.
- [refresh_records.py](./oauth/refresh_records.py) — Encrypted refresh records and deadline semantics.
- [refresh_schema.py](./oauth/refresh_schema.py) — Refresh claim table.

## Tools

- [access.py](./tools/access.py) — Serialized tool admission, revalidation and private observation writes.
- [administration.py](./tools/administration.py) — Credential-free candidate review and atomic activation of discovered revisions.
- [catalogue.py](./tools/catalogue.py) — Import historical observations once per schema and retain new encrypted contracts from live discovery by endpoint, configuration and namespace.
- [discovery.py](./tools/discovery.py) — One read-only owner snapshot using supplied runtime definitions.
- [policies.py](./tools/policies.py) — Administrator tool contracts.
- [schema.py](./tools/schema.py) — Private observations, administrator catalogue and policy tables.

## Runtime

- [authorizations.py](./runtime/authorizations.py) — Saved OAuth binding, health, projected availability and credential acquisition.
- [credentials.py](./runtime/credentials.py) — Shared admission revalidation before operation-scoped credential acquisition.
- [binding_policy.py](./runtime/binding_policy.py) — Token-free authorization binding, inventory projection and credential strategy contracts.
- [connector_admission.py](./runtime/connector_admission.py) — Shared publication and group access checks before authorization binding.
