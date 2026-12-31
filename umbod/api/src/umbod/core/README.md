---
type: Software Module
title: Core
description: Shared application workflows, domain contracts and feature-local adapters behind REST and MCP.
---

# Files

- [__init__.py](./__init__.py) — Shared core exports; cross-kind composition belongs in delivery wiring.
- [access_logging](./access_logging/README.md) — Server-independent HTTP access log transformation, ports, and adapters.
- [activity](./activity/README.md) — Personal and administrator operation reports, conversations, usage and collection health.
- [activation](./activation/README.md) — Capability enablement.
- [admin_overview](./admin_overview/README.md) — Administration summary contracts.
- [administrator](./administrator/README.md) — Shared administrator discovery, inspection, and changes.
- [agent_behaviour](./agent_behaviour/README.md) — Behaviour patterns, diagnostic playbooks and durable agent self-reports.
- [agent_tokens](./agent_tokens/README.md) — Named MCP identities, credentials, and exact group memberships.
- [caching](./caching/README.md) — Request-local result reuse.
- [callers](./callers/README.md) — Transport-neutral caller facts.
- [capabilities](./capabilities/README.md) — Capability identity and catalogues.
- [cleanup](./cleanup/README.md) — Explicit one-shot jobs, sequential time bounds and safe failure continuation.
- [configuration](./configuration/) — Encrypted connector configuration.
- [connectors](./connectors/README.md) — Managed SDK and downstream MCP connectors.
- [tool_exposure.py](./tool_exposure.py) — Built-in identities, revisioned group policies and route precedence for enforced, target, group and deployment modes.
- [credential_expiry.py](./credential_expiry.py) — UTC clock and shared finite and never-expiring credential lifetimes.
- [diagnostics](./diagnostics/README.md) — Safe failure-event snapshots and signal publication contracts.
- [filesystem](./filesystem/README.md) — Namespaces, content and access policy.
- [group_grants](./group_grants/README.md) — Typed recipient registration, exact grant sources and shared storage, separate from domain authorization.
- [groups](./groups/README.md) — Group catalogue.
- [harness_plugins](./harness_plugins/README.md) — Instance-bound installer rendering, harness packages, and deterministic ZIP delivery contracts.
- [icons](./icons/README.md) — Favicon discovery.
- [identity](./identity/) — Connector identity and permission registrations for agents and observed upstream users.
- [identity_directory](./identity_directory/README.md) — Observed identities and membership values.
- [invocation](./invocation/README.md) — Invocation policy, approval, and transport-neutral failure assessment.
- [key_value](./key_value/README.md) — Key-value storage contracts.
- [mcp_registry](./mcp_registry/README.md) — Provider-independent remote MCP server lookup.
- [messaging](./messaging/README.md) — Transactional runtime and routed event streams.
- [network](./network/) — Shared network validation.
- [permissions](./permissions/README.md) — Connector grants, recipient policies and runtime evidence.
- [personal_access_tokens](./personal_access_tokens/README.md) — Owner-scoped bearer-token issuance, validation and revocation.
- [persistence](./persistence/README.md) — Database ports and read plans.
- [publishing](./publishing/README.md) — Connector publication.
- [responses](./responses/README.md) — Immutable tool outcome metadata, recovery guidance, and transport-neutral construction.
- [signals](./signals/README.md) — Application-local signals.
- [skills](./skills/README.md) — Transport-independent Agent Skills and storage contracts.
- [system_settings](./system_settings/README.md) — Instance-wide settings and approval policy.
- [telemetry](./telemetry/README.md) — Telemetry exports, sink ports and analytical read contracts.
- [usage](./usage/README.md) — Owner-scoped personal completion counts and canonical OTEL persistence.
- [user_catalogue](./user_catalogue/README.md) — Caller-visible connector catalogue.

# Related links

- [ADR-001](../../../../project/architecture-records/ADR-001-backend-neutral-persistence.md) — Persistence boundary decisions.
- [ADR-009](../../../../project/architecture-records/ADR-009-deferred-read-planning.md) — Read planning and authority boundaries.
