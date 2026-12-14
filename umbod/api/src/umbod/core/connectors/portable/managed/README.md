---
type: Software Module
title: Managed portable connectors
description: Exact-revision submission, review, and application, administrator-owned configuration, and managed portable tool readiness.
---

# Submission

- [service.py](./service.py) — Authorizes and validates an exact revision before creating an inactive handoff.
- [models.py](./models.py) — Submission provenance and receipt contracts.
- [store.py](./store.py) — Atomically records the original pin and authored evidence; retries return the immutable receipt without changing evidence.

# Revision inspection

- [revision_review.py](./revision_review.py) — Reviews an exact managed revision pair against the saved configuration, live catalog, and invocation policies without writing.
- [revision_inspection.py](./revision_inspection.py) — Revalidates two exact shared draft revisions and binds the report to their source receipts and validation profile.
- [revision_comparison.py](./revision_comparison.py) — Reports structural contract changes and static blockers without executing handlers or changing saved configuration.

# Revision application

- [revision_dependencies.py](./revision_dependencies.py) — Compares HTTP operations and targets and binds administrator decisions to the reviewed state.
- [revision_http_store.py](./revision_http_store.py) — Installs targets and rebinds approved credentials inside the revision switch transaction.
- [revision_application.py](./revision_application.py) — Validates an exact compatible revision and the unchanged saved values before asking the store to switch.
- [revision_application_store.py](./revision_application_store.py) — Reads coherent revision metadata and switches the pin, catalog, dependencies, and ready generation with one durable discovery change.

# Administration

- [factory.py](./factory.py) — Composes portable administration with offline preparation, saved readiness, authentication, and publication checks.
- [activation.py](./activation.py) — Checks activation eligibility and applies tool changes with durable events without editing invocation policies.
- [administration.py](./administration.py) — Keeps publication, activation, invocation policy, and grants independent and reports host-authored runtime diagnostics.
- [deletion_store.py](./deletion_store.py) — Removes the managed aggregate and its shared state atomically when no grants remain, without removing draft history.
- [catalog.py](./catalog.py) — Lists submitted handoffs, reads the active revision ID, and delegates complete configuration replacement.
- [catalog_models.py](./catalog_models.py) — Administrator summaries, form descriptors, and saved or unconfigured state.
- [capability_descriptions.py](./capability_descriptions.py) — Reads the authored capability description without loading pinned source.
- [evidence.py](./evidence.py) — Interprets stored tool inventories per connector and reads authored capability descriptions.
- [catalog_store.py](./catalog_store.py) — Reads inventory and active revision metadata; validates, saves, and returns configuration against the fields in the write transaction.
- [http_authentication.py](./http_authentication.py) — Canonical HTTPS origins, authentication modes, revision-scoped versions, and store contracts.
- [http_authentication.py](./http_authentication.py) — Matches administrator-selected providers and approved scopes to author requirements.
- [http_authentication_store.py](./http_authentication_store.py) — Encrypts versioned credentials, checks compatibility and records provider changes without secrets.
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
