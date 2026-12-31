---
type: Software Module
title: Managed SDK connectors
description: Exact-revision submission, review, and application, administrator-owned configuration, and managed capability readiness.
---

# Submission

- [service.py](./service.py) — Authorizes and validates an exact revision before creating an inactive handoff.
- [models.py](./models.py) — Submission provenance, receipt contracts and the inactive snapshot.
- [target_inventory.py](./target_inventory.py) — Groups declarations and operation evidence by trusted kind. Target IDs need only be unique within a kind.
- [capabilities.py](./capabilities.py) — Projects ordered manifest declarations, kind-qualified keys, test operation and connector-wide upload restrictions.
- [inventory_registry.py](./inventory_registry.py) — Checks managed inventory coverage against the SDK manifest registrations.
- [http_inventory.py](./http_inventory.py) — Projects HTTP declarations, restores requirements and checks runtime headers and operation evidence.
- [inventory_store.py](./inventory_store.py) — Reads and writes declaration rows for the exact connector revision using the caller's session.
- [store.py](./store.py) — Atomically records the original pin and authored evidence; retries return the immutable receipt without changing evidence.

# Revision inspection

- [revision_review.py](./revision_review.py) — Classifies exact revision pairs for direct application, target review or blocked changes against live configuration and policies.
- [revision_inspection.py](./revision_inspection.py) — Revalidates exact shared or installed revision pairs against source receipts and the validation profile.
- [revision_comparison.py](./revision_comparison.py) — Reports structural contract changes and static blockers without executing handlers or changing saved configuration.

# Revision application

- [revision_additions.py](./revision_additions.py) — Clears stale activation and access for newly introduced capability keys at revision switch.
- [target_revision.py](./target_revision.py) — Plans retention, replacement and removal by target kind and validates the exact replacement set during review and switching.
- [http_revision.py](./http_revision.py) — Checks HTTP declarations, operations and credential compatibility and binds administrator decisions to the reviewed state.
- [target_binding_store.py](./target_binding_store.py) — Applies typed edits to declared targets and records generation changes within the caller's transaction.
- [binding_registry.py](./binding_registry.py) — Registers each inventory store for credential-free setup inspection and transactional deletion.
- [http_binding_store.py](./http_binding_store.py) — Maps binding storage to the existing HTTP tables and publishes provider changes.
- [revision_application.py](./revision_application.py) — Validates an exact compatible revision and the unchanged saved values before asking the store to switch.
- [revision_registry.py](./revision_registry.py) — Combines per-kind evidence in canonical order and validates all replacements before switching bindings.
- [revision_strategy.py](./revision_strategy.py) — Typed evidence, planning and transaction-scoped writes for managed target changes.
- [http_revision_store.py](./http_revision_store.py) — Captures HTTP generations and coordinates retention, replacement and provider notifications.
- [revision_application_store.py](./revision_application_store.py) — Reads coherent revision metadata and switches the pin, catalog, dependencies, and ready generation with one durable discovery change.

# Administration

- [factory.py](./factory.py) — Checks readiness, authentication and any required setup receipt in the publication transaction.
- [administration.py](./administration.py) — Keeps publication, activation, invocation policy and grants independent. Discards diagnostic results when the active revision or settings change.
- [deletion_store.py](./deletion_store.py) — Blocks installed deletion and checks grants before removing an MCP-authored deployment and target overrides without deleting draft history.
- [catalog.py](./catalog.py) — Reads submitted connectors, configuration and active revisions, and validates settings.
- [availability.py](./availability.py) — Records discovery changes in the transaction that changes installed availability.
- [catalog_models.py](./catalog_models.py) — Publication history, source origin, form descriptors and configuration state.
- [catalog_reads.py](./catalog_reads.py) — Plans coherent batch reads of selected managed connectors and their approved inventories.
- [administrative_inventory.py](./administrative_inventory.py) — Computes lifecycle, readiness and eligible actions for REST and administrator MCP.
- [icons.py](./icons.py) — Verifies active source pins in batches and projects approved icon data URLs.
- [capability_descriptions.py](./capability_descriptions.py) — Reads the authored capability description without loading pinned source.
- [catalog_evidence.py](./catalog_evidence.py) — Registers target-specific catalog readers and writers and verifies ownership of every persisted target field.
- [evidence.py](./evidence.py) — Interprets complete stored capability inventories per connector and reads authored capability descriptions.
- [connection_probe.py](./connection_probe.py) — Rechecks administrator authority, active revision and saved binding for an explicit connection test.
- [configuration_evidence.py](./configuration_evidence.py) — Binds the opaque configuration revision to verified ownership, pin, settings, publication, readiness and all binding generations.
- [configuration.py](./configuration.py) — Stages, checks and commits reviewed settings and target changes for workspace saves and human setup.
- [catalog_store.py](./catalog_store.py) — Reads the managed catalog and coherent configuration snapshots with declared targets.
- [target_readiness.py](./target_readiness.py) — Requires every target kind to agree on the active revision and report ready bindings; intersects batch results for discovery.
- [readiness_ports.py](./readiness_ports.py) — Contracts for binding evidence, single and batch readiness readers, configuration checks and preparation.
- [http_authentication.py](./http_authentication.py) — Checks canonical origins, credential types and approved scopes against HTTP requirements.
- [binding_management.py](./binding_management.py) — Reads registered bindings against one pinned inventory and identifies exact, versioned selections.
- [http_binding_management.py](./http_binding_management.py) — Projects HTTP authentication methods without destinations or secrets.
- [binding_deletion.py](./binding_deletion.py) — Rechecks the reviewed snapshot and removes one exact HTTP binding without changing publication.
- [binding_batch.py](./binding_batch.py) — Binds a workspace review to the exact settings and HTTP edits and stages their atomic application.
- [http_authentication_store.py](./http_authentication_store.py) — Encrypts versioned credentials, rebinds compatible credentials during revision switches and records provider changes without secrets.
- [configuration_schema.py](./configuration_schema.py) — Admits the supported noncredential schema subset and projects pinned field descriptors.
- [ports.py](./ports.py) — Persistence contracts and safe failure states for submission and administration.
- [schema.py](./schema.py) — Neutral schemas for immutable submissions, active pins, live catalog, saved configuration, and readiness.

# Runtime boundary

- [exposure.py](./exposure.py) — Shared MCP exposure modes supported by SDK tool administration and execution.
- [pinned_source.py](./pinned_source.py) — Checks shared or selected installed ownership and verifies the stored active source digest.
- [readiness.py](./readiness.py) — Checks proposed or saved configuration offline using the pinned declarations. Proposed checks never write readiness.
- [readiness_store.py](./readiness_store.py) — Tracks configuration writes separately from readiness checks and publishes sanitized discovery changes.
- [runtime_schema.py](./runtime_schema.py) — Applies shared structural limits and the richer local-reference policy for ordinary tool inputs.
- [tool_names.py](./tool_names.py) — Formats readable routes with stable deployment and operation discriminators independent of permission keys.
- [models.py](./models.py) — Keeps live publication and activation separate from the immutable inactive receipt.
- [runtime_projection.py](./runtime_projection.py) — Projects shared and selected installed capabilities in batches; admission rechecks availability, current evidence and the exact pin.
