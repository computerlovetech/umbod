---
type: Software Module
title: Downstream MCP client
description: Low-level outbound MCP sessions shared by connector adapters.
---

# Files

- [__init__.py](./__init__.py) — Client contract and session factories.
- [ports.py](./ports.py) — Outbound MCP session interface.
- [client.py](./client.py) — FastMCP adapter with distinct shared, interactive OAuth, and personal HTTP behavior.
- [proxy.py](./proxy.py) — Bridge between the client interface and the serving layer’s FastMCP proxy components.
- [shared_client.py](./shared_client.py) — Shared runtime client creation from connector credentials.
- [shared_connection.py](./shared_connection.py) — Shared authentication strategies and credential persistence selection.
- [shared_probe.py](./shared_probe.py) — Capability collection, redirect handling, and authorization export.
- [shared_composition.py](./shared_composition.py) — Shared client, probe, and discovery wiring.
- [personal_transport.py](./personal_transport.py) — Operation-scoped personal sessions with injectable SDK and HTTP pool factories, live contract checks, and ordered cleanup.
- [personal_composition.py](./personal_composition.py) — Wires the real SDK client, HTTP pool, and verified network dependencies for personal sessions.
