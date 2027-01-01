---
type: Software Module
title: "Server composition"
description: "How REST, telemetry and MCP applications share a process or use separate listeners."
---

# Files

- [api.py](./api.py) — Hosts REST with configured identities, an optional workspace, a separate private collector, shared analytics and development reload.
- [mcp.py](./mcp.py) — Runs public and administrator MCP on shared or separate listeners with shared persistence and recipient registry.
- [administrator.py](./administrator.py) — Configures shared and separate administrator tools, authenticated draft authors and HTTP lifespan.
