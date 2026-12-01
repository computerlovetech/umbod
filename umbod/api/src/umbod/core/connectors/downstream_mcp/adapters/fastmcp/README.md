---
type: Software Module
title: "Shared downstream discovery and OAuth"
description: "Discovery orchestration and connector-wide authorization storage."
---

# Files

- [__init__.py](./__init__.py) — Module boundary.
- [discovery.py](./discovery.py) — Discovery probe orchestration.
- [oauth.py](./oauth.py) — SDK OAuth provider policy and serialized authorization flows.
- [Outbound MCP client](../../../../../infrastructure/mcp_client/README.md) — Shared and interactive OAuth session construction.
- [oauth_storage.py](./oauth_storage.py) — SDK authorization document and shared storage contract.
- [oauth_storage_adapters.py](./oauth_storage_adapters.py) — Detached document storage and persisted compare-and-swap authorization storage.
