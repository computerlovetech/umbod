---
type: Software Module
title: Managed SDK MCP capabilities
description: Authenticated MCP discovery, route ownership and fresh admission for managed capabilities.
---

# Runtime

- [Provider](./provider.py) — Reconciles cached capabilities for caller-filtered listing, with deferred and Code Mode search limited to eligible tools.
- [Route owners](./route_owners.py) — Selects external providers subject to managed tool, prompt and resource reservations.
- [Read routes](./read_routes.py) — Namespaces public prompts and resources, matches declared templates and reserves routes across providers.
- [Tool routes](./tool_routes.py) — Reserves managed tool names and upload submit routes against external claims.
- [Read adapters](./reads.py) — Renders text prompts and serves fixed and templated text or JSON resources.
- [Uploads](./uploads.py) — Serves the standalone connector-upload App after fresh access checks and binds file submission to the picker ticket.
- [Admission](./admission.py) — Rechecks authority and the actual route against fresh target, granting-group and mandatory Direct rules before dispatch.
- [Route names](./code_names.py) — Derives Code Mode aliases and identifies reserved SDK operation and upload names.
- [Shared reconciliation](../../public_app.py) — Durable events refresh the snapshot on a one-second poll, plus reconciliation time; calls do not trust that snapshot.
- [Authoritative state](../../../core/connectors/sdk/managed/runtime_projection.py) — Coherent bulk discovery and fresh per-call gates for pinned managed capabilities.
- [Permissions](./permissions.py) — Uses Ask-filtered managed grants or cached human grants for SDK discovery, including upload workflows.
- [Execution](./execution.py) — Pinned preparation, version-scoped Ask approval, and final admission before guest execution.
- [Responses](./responses.py) — Declares the result envelope and projects identity metadata, successes and safe typed failures.
- [Target admission](./target_execution.py) — Requires every registered target snapshot to be ready on the admitted pin before building invocation bindings.
- [HTTP access](./http_execution.py) — Supplies the shared authenticated transport with current execution admission checks.
- [Shared approval](../approval.py) — Applies the MCP approval protocol, including denial for modern code-mode Ask calls.
- [Request scope](./request.py) — Authenticated foreground requests on the shared endpoint only.
