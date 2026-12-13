---
type: Software Module
title: Connector MCP delivery
description: Connector-kind discovery, invocation and runtime adapters for MCP delivery.
---

# Native tools

- [Discovery](./native/tools/discovery/README.md) — Search and manifests for native and OpenAPI capabilities.
- [Invocation](./native/tools/invocation/README.md) — Argument preparation, execution admission and public failure adaptation.
- [Runtime](./native/tools/runtime/README.md) — Tool exposure, discovery projections and lifecycle reconciliation.
- [Runtime-state HTTP](./native/infrastructure/runtime_state_http.py) — Shared native connector and tool state GET policy with same-origin redirects.
- [Public MCP composition](../public_app.py) — Lifespan-owned HTTPX2 runtime-state client retains environment proxy discovery, independent of messaging.

# OpenAPI

- [OpenAPI adapters](./openapi/README.md) — MCP discovery and execution of generated capabilities.

# Downstream MCP

- [Discovery runtime](./downstream_mcp/runtime/README.md) — Application-owned snapshots and reconciliation contracts.
- [Refresh coordinator](./downstream_mcp/coordinator.py) — Embedded scheduling and MCP notification wiring for shared connector refresh jobs.
- [Periodic discovery diagnostics](./downstream_mcp/discovery_diagnostics.py) — Safe failure stages and reasons for connector listing, sweeps, and unexpected task exits.
- [Periodic discovery scheduling](./downstream_mcp/discovery_scheduling.py) — Untyped publisher failures are counted without replacing sweep outcomes or swallowing cancellation.
- [Shared tool invocation](./downstream_mcp/tool_invocation.py) — FastMCP has no closed exception contract; initial proxy exceptions become sanitized errors after authorization, while cancellation propagates.
- [Periodic persistence boundary](./downstream_mcp/discovery_persistence.py) — Maps recognized database contention and pool timeouts into retryable failures.
- [Capability index](./downstream_mcp/capability_index.py) — Shared prompt and resource ownership and collision filtering.
- [Collision diagnostics](./downstream_mcp/capability_collisions.py) — App-local detection and safe publication of new or changed collision groups.
- [Personal discovery](./downstream_mcp/personal_discovery.py) — Owner-specific discovery composed with the shared runtime.
- [Personal recovery](./downstream_mcp/personal_recovery.py) — Safe connection links and authorization or inventory recovery errors.

# Portable

- [Managed tools](./portable/README.md) — Pinned portable tools exposed through authenticated direct listing, deferred execution and codemode.
