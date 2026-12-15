---
type: Software Module
title: Connector MCP delivery
description: Connector-kind discovery, invocation and runtime adapters for MCP delivery.
---

# Native tools

- [Discovery](./native/tools/discovery/README.md) — Search and manifests for accessible connector capabilities.
- [Invocation](./native/tools/invocation/README.md) — Argument preparation, execution admission and public failure adaptation.
- [Runtime](./native/tools/runtime/README.md) — Tool exposure, discovery projections and lifecycle reconciliation.
- [Native availability](./native/availability.py) — Separates discovery from execution checks for tools, prompts and resources.
- [Connector runtime state](./native/runtime_state.py) — Reads local configuration and publication state and reconciles the tool registry.
- [Public MCP composition](../public_app.py) — Wires native connector state and tool reconciliation into the MCP lifespan.

# Downstream MCP

- [Discovery runtime](./downstream_mcp/runtime/README.md) — Application-owned snapshots and reconciliation contracts.
- [Refresh coordinator](./downstream_mcp/coordinator.py) — Embedded scheduling and MCP notification wiring for shared connector refresh jobs.
- [Periodic discovery diagnostics](./downstream_mcp/discovery_diagnostics.py) — Safe failure stages and reasons for connector listing, sweeps, and unexpected task exits.
- [Periodic discovery scheduling](./downstream_mcp/discovery_scheduling.py) — Untyped publisher failures are counted without replacing sweep outcomes or swallowing cancellation.
- [Shared tool invocation](./downstream_mcp/tool_invocation.py) — FastMCP has no closed exception contract; initial proxy exceptions become sanitized errors after authorization, while cancellation propagates.
- [Periodic persistence boundary](./downstream_mcp/discovery_persistence.py) — Maps recognized database contention and pool timeouts into retryable failures.
- [Shared provider](./downstream_mcp/provider.py) — Lists projected capabilities and checks current persisted access before creating downstream clients.
- [Capability index](./downstream_mcp/capability_index.py) — Shared prompt and resource ownership and collision filtering.
- [Collision diagnostics](./downstream_mcp/capability_collisions.py) — App-local detection and safe publication of new or changed collision groups.
- [Personal discovery](./downstream_mcp/personal_discovery.py) — Owner-specific discovery composed with the shared runtime.
- [Personal execution](./downstream_mcp/personal_runtime.py) — Rechecks mapped groups before owner-specific admission and credential retrieval.
- [Personal recovery](./downstream_mcp/personal_recovery.py) — Safe connection links and authorization or inventory recovery errors.

# Portable

- [Managed tools](./portable/README.md) — Pinned portable tools exposed through authenticated direct listing, deferred execution and codemode.
