---
type: Software Module
title: "Personal MCP transport"
description: "Owner-bound MCP transport with bounded protocol and network integration."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [Outbound MCP client](../../../../../infrastructure/mcp_client/README.md) — Personal session orchestration and live contract checks.
- [http.py](./http.py) — HTTP client and pool bridge.
- [inmemory.py](./inmemory.py) — Scripted transport adapter.
- [network.py](./network.py) — Destination policy, DNS pinning, and TLS enforcement.
- [operation.py](./operation.py) — Operation protocol guard without implicit tool or remote schema lookups.
- [redaction.py](./redaction.py) — Token-reflection rejection.
- [wire_models.py](./wire_models.py) — Strict protocol results.
- [wire_parsing.py](./wire_parsing.py) — Bounded JSON and SSE parsing with wire-level protocol enforcement.
