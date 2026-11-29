---
type: Software Module
title: Managed portable connectors
description: Exact-revision submissions, administrator-owned configuration, and managed portable tool readiness.
---

# Submission

- [service.py](./service.py) — Authorizes and validates an exact revision before creating an inactive handoff.
- [models.py](./models.py) — Submission provenance and receipt contracts.
- [store.py](./store.py) — Atomically saves the handoff, pinned tool inventory, and authored capability description.

# Administration

- [administration.py](./administration.py) — Keeps publication, activation, invocation policy, and grants independent and reports host-authored runtime diagnostics.
- [catalog.py](./catalog.py) — Lists submitted handoffs and validates complete replacements against their pinned fields.
- [catalog_models.py](./catalog_models.py) — Administrator summaries, form descriptors, and saved or unconfigured state.
- [capability_descriptions.py](./capability_descriptions.py) — Reads an authored capability description or a legacy fallback without loading pinned source.
- [catalog_store.py](./catalog_store.py) — Reads connector inventory, pinned tool declarations, and permission targets; saves configuration without exposing submission provenance.
- [configuration_schema.py](./configuration_schema.py) — Admits the supported noncredential schema subset and projects pinned field descriptors.
- [ports.py](./ports.py) — Persistence contracts and safe failure states for submission and administration.
- [schema.py](./schema.py) — Neutral schemas and projections for immutable submissions, saved configuration, and readiness generations.

# Runtime boundary

- [exposure.py](./exposure.py) — Shared MCP exposure modes supported by portable tool administration and execution.
- [pinned_source.py](./pinned_source.py) — Resolves only the submitted revision and verifies its source digest. Not an administrator or author API.
- [readiness.py](./readiness.py) — Checks proposed or saved configuration offline using the pinned declarations. Proposed checks never write readiness.
- [readiness_store.py](./readiness_store.py) — Fences readiness and saved-check rejection to the current configuration and publishes sanitized discovery changes.
- [runtime_schema.py](./runtime_schema.py) — Limits managed runtime validation to bounded structural schemas; excludes regex, references, and schema composition.
- [tool_names.py](./tool_names.py) — Maps supported keys to a dotted public name scoped by managed UUID, without changing the grant key.
- [models.py](./models.py) — Keeps live publication and activation separate from the immutable inactive receipt.
- [runtime_projection.py](./runtime_projection.py) — Projects eligible pinned tools and resolves connector descriptions during discovery reconciliation, not admission.
