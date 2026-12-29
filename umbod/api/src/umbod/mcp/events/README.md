---
type: Software Module
title: MCP Events
description: FastMCP event readers for polling and signed webhook delivery of filesystem changes and addressed communications.
---

# Files

- [__init__.py](./__init__.py) — Exports the public extension and both provider adapters.
- [public.py](./public.py) — Guards all Events methods, selects the historical catalogue for the original adapter and filters listings by caller.
- [original_catalogue.py](./original_catalogue.py) — Renders historical discovery schemas from Core event declarations with polling and webhook delivery.
- [readers.py](./readers.py) — Derives FastMCP schemas from core declarations, binds authorized readers and translates pages and errors.
- [subscriber.py](./subscriber.py) — Binds verified scope to the subscriber and validates principal and token expiry for background reads.
- [filesystem.py](./filesystem.py) — Binds filesystem event declarations to the current caller and filesystem visibility.
- [routed.py](./routed.py) — Resolves verified callers for inbox, channel and shared feed declarations.

# Related modules

- [Server compatibility](../../infrastructure/mcp/server/compatibility/README.md) — Per-server method versions and protocol adapters.

- [Public app](../public_app.py) — Injects core journal readers and encrypted webhook storage into the FastMCP extension.
- [Filesystem events](../../core/filesystem/events/README.md) — Filesystem authorization and change visibility.
- [Messaging](../../core/messaging/README.md) — Shared replay, cursor binding and routed delivery policy.
