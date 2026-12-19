---
type: Software Module
title: Managed portable MCP tools
description: Authenticated direct, deferred and codemode MCP discovery and admission for managed portable tools.
---

# Runtime

- [Provider](./provider.py) — Caller-filtered direct listing and deferred or codemode search use cached `portable.<managed UUID hex>.<operation>` names.
- [Code bindings](./code_names.py) — Search returns `code_function_name`; pass an `arguments` dictionary. Calls retain the public tool name and verified HTTP caller.
- [Shared reconciliation](../../public_app.py) — Durable events refresh the snapshot on a one-second poll, plus reconciliation time; calls do not trust that snapshot.
- [Authoritative state](../../../core/connectors/portable/managed/runtime_projection.py) — Coherent bulk discovery and fresh per-call gates for pinned managed tools.
- [Permissions](./permissions.py) — Cached group grants for portable tool discovery.
- [Execution](./execution.py) — Pinned preparation, version-scoped Ask approval, and final admission before guest execution.
- [Responses](./responses.py) — Host-owned messages for explicit SDK failures. Ordinary JSON remains a successful payload.
- [Target admission](./target_execution.py) — Requires every registered target snapshot to be ready on the admitted pin before building invocation bindings.
- [HTTP access](./http_execution.py) — Rechecks admission before token exchange and API requests, and injects only compatible credentials.
- [Shared approval](../native/approval.py) — Applies the MCP approval protocol, including denial for modern code-mode Ask calls.
- [Request scope](./request.py) — Authenticated foreground requests on the shared endpoint only.
