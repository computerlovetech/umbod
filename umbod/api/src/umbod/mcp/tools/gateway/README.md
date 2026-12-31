---
type: Software Module
title: MCP tool exposure runtime
description: Server-scoped discovery and execution across registered tool providers.
---

# Runtime

- [composition.py](./composition.py) — Installs routing, direct visibility and gateway tools.
- [ports.py](./ports.py) — Provider contracts for namespace claims, discovery and execution.
- [runtime.py](./runtime.py) — Pins the filesystem provider for managed calls, checks name collisions and dispatches through the authorized route.
- [authorization.py](./authorization.py) — Connector scopes, including exact managed caller tool allowlists for gateway discovery and execution.
- [dependencies.py](./dependencies.py) — Resolves gateway candidates against message-scoped discovery grants, excluding Ask tools for managed callers.

# Discovery and execution

- [discovery.py](./discovery.py) — Registers search and filters managed callers’ gateways by authorized candidates in the current connector scope.
- [manifest.py](./manifest.py) — Capability manifests and description budgets.
- [search.py](./search.py) — Ranks candidates and exposes matching input, output and callable names for eligible executors.
- [deferred.py](./deferred.py) — Deferred execution entrypoint.
- [codemode.py](./codemode.py) — Code execution entrypoint and invocation scope.
- [sandbox.py](./sandbox.py) — Executes sandboxed Python and tracks nested calls that may be unresolved on timeout.

# Architecture

- [ADR-008](../../../../../../project/architecture-records/ADR-008-event-synchronized-tool-runtime.md) — Event-synchronized discovery and execution authority.
