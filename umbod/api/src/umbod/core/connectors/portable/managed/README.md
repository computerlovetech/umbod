---
type: Software Module
title: Managed portable connectors
description: Exact-revision submission, review, and application, administrator-owned configuration, and managed portable tool readiness.
---

# Submission

- [service.py](./service.py) — Authorizes and validates an exact revision before creating an inactive handoff.
- [models.py](./models.py) — Submission provenance, receipt contracts and the inactive snapshot.
- [target_inventory.py](./target_inventory.py) — Groups declarations and operation evidence by trusted kind. Target IDs need only be unique within a kind.
- [inventory_registry.py](./inventory_registry.py) — Checks managed inventory coverage against the SDK manifest registrations.
- [http_inventory.py](./http_inventory.py) — Projects HTTP declarations, restores requirements and checks runtime headers and operation evidence.
- [inventory_store.py](./inventory_store.py) — Reads and writes declaration rows for the exact connector revision using the caller's session.
- [store.py](./store.py) — Atomically records the original pin and authored evidence; retries return the immutable receipt without changing evidence.

# Revision inspection

- [revision_review.py](./revision_review.py) — Classifies exact revision pairs for direct application, target review or blocked changes against live configuration and policies.
- [revision_inspection.py](./revision_inspection.py) — Revalidates two exact shared draft revisions and binds the report to their source receipts and validation profile.
- [revision_comparison.py](./revision_comparison.py) — Reports structural contract changes and static blockers without executing handlers or changing saved configuration.

# Revision application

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
- [deletion_store.py](./deletion_store.py) — Checks all grants and removes managed and shared state in the review transaction, preserving draft history.
- [catalog.py](./catalog.py) — Reads submitted connectors, configuration and active revisions, and validates settings.
- [catalog_models.py](./catalog_models.py) — Administrator summaries, form descriptors, and saved or unconfigured state.
- [capability_descriptions.py](./capability_descriptions.py) — Reads the authored capability description without loading pinned source.
- [catalog_evidence.py](./catalog_evidence.py) — Registers target-specific catalog readers and writers and verifies ownership of every persisted target field.
- [evidence.py](./evidence.py) — Interprets stored tool inventories per connector and reads authored capability descriptions.
- [configuration.py](./configuration.py) — Validates pinned settings before saving; binding-only edits skip the runtime check.
- [catalog_store.py](./catalog_store.py) — Compares settings and binding versions and commits checked settings, readiness and target edits together.
- [target_readiness.py](./target_readiness.py) — Requires every target kind to agree on the active revision and report ready bindings; intersects batch results for discovery.
- [readiness_ports.py](./readiness_ports.py) — Contracts for binding evidence, single and batch readiness readers, configuration checks and preparation.
- [http_authentication.py](./http_authentication.py) — Checks canonical origins, credential types and approved scopes against HTTP requirements.
- [binding_management.py](./binding_management.py) — Reads registered bindings against one pinned inventory and identifies exact, versioned selections.
- [http_binding_management.py](./http_binding_management.py) — Projects HTTP authentication methods without destinations or secrets.
- [binding_deletion.py](./binding_deletion.py) — Rechecks the pinned HTTP declaration, version and generation before removing a reviewed binding in the caller's transaction.
- [binding_batch.py](./binding_batch.py) — Binds a workspace review to the exact settings and HTTP edits and stages their atomic application.
- [http_authentication_store.py](./http_authentication_store.py) — Encrypts versioned credentials, rebinds compatible credentials during revision switches and records provider changes without secrets.
- [configuration_schema.py](./configuration_schema.py) — Admits the supported noncredential schema subset and projects pinned field descriptors.
- [ports.py](./ports.py) — Persistence contracts and safe failure states for submission and administration.
- [schema.py](./schema.py) — Neutral schemas for immutable submissions, active pins, live catalog, saved configuration, and readiness.

# Runtime boundary

- [exposure.py](./exposure.py) — Shared MCP exposure modes supported by portable tool administration and execution.
- [pinned_source.py](./pinned_source.py) — Requires a shared draft for the effective revision and verifies its source digest before returning source.
- [readiness.py](./readiness.py) — Checks proposed or saved configuration offline using the pinned declarations. Proposed checks never write readiness.
- [readiness_store.py](./readiness_store.py) — Tracks configuration writes separately from readiness checks and publishes sanitized discovery changes.
- [runtime_schema.py](./runtime_schema.py) — Limits managed runtime validation to bounded structural schemas; excludes regex, references, and schema composition.
- [tool_names.py](./tool_names.py) — Maps supported keys to a dotted public name scoped by managed UUID, without changing the grant key.
- [models.py](./models.py) — Keeps live publication and activation separate from the immutable inactive receipt.
- [runtime_projection.py](./runtime_projection.py) — Projects supported shared connectors in batches; admission rechecks current evidence and the exact pin.
