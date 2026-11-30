---
type: Software Module
title: Managed portable connectors
description: Exact-revision submission and application, administrator-owned configuration, and managed portable tool readiness.
---

# Submission

- [service.py](./service.py) — Authorizes and validates an exact revision before creating an inactive handoff.
- [models.py](./models.py) — Submission provenance and receipt contracts.
- [store.py](./store.py) — Records the original submission and returns its immutable receipt even after the active pin changes.

# Revision inspection

- [revision_inspection.py](./revision_inspection.py) — Revalidates two exact shared draft revisions and binds the report to their source receipts and validation profile.
- [revision_comparison.py](./revision_comparison.py) — Reports structural contract changes and static blockers without executing handlers or changing saved configuration.

# Revision application

- [revision_application.py](./revision_application.py) — Validates an exact compatible revision and the unchanged saved values before asking the store to switch.
- [revision_application_store.py](./revision_application_store.py) — Switches the pin, authored catalog, and ready generation with one durable discovery change.

# Administration

- [administration.py](./administration.py) — Keeps publication, activation, invocation policy, and grants independent and reports host-authored runtime diagnostics.
- [catalog.py](./catalog.py) — Lists submitted handoffs, reads the active revision ID, and delegates complete configuration replacement.
- [catalog_models.py](./catalog_models.py) — Administrator summaries, form descriptors, and saved or unconfigured state.
- [capability_descriptions.py](./capability_descriptions.py) — Reads an authored capability description or a legacy fallback without loading pinned source.
- [catalog_store.py](./catalog_store.py) — Reads inventory and active revision metadata; validates, saves, and returns configuration against the fields in the write transaction.
- [configuration_schema.py](./configuration_schema.py) — Admits the supported noncredential schema subset and projects pinned field descriptors.
- [ports.py](./ports.py) — Persistence contracts and safe failure states for submission and administration.
- [schema.py](./schema.py) — Neutral schemas for immutable submissions, active pins, live catalog, saved configuration, and readiness.

# Runtime boundary

- [exposure.py](./exposure.py) — Shared MCP exposure modes supported by portable tool administration and execution.
- [pinned_source.py](./pinned_source.py) — Verifies the effective revision and can read its source and live inventory in one snapshot.
- [readiness.py](./readiness.py) — Checks proposed or saved configuration offline using the pinned declarations. Proposed checks never write readiness.
- [readiness_store.py](./readiness_store.py) — Fences readiness and saved-check rejection to the current configuration and publishes sanitized discovery changes.
- [runtime_schema.py](./runtime_schema.py) — Limits managed runtime validation to bounded structural schemas; excludes regex, references, and schema composition.
- [tool_names.py](./tool_names.py) — Maps supported keys to a dotted public name scoped by managed UUID, without changing the grant key.
- [models.py](./models.py) — Keeps live publication and activation separate from the immutable inactive receipt.
- [runtime_projection.py](./runtime_projection.py) — Projects eligible pinned tools and resolves connector descriptions during discovery reconciliation, not admission.
